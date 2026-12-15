"""NSPanel Core — the display engine integration (P505).

The compile-and-send flow, the per-panel TFT serving, the state
mirroring (the HA entities -> the dash statements), and the touch
routing (the panel presses -> the entity services).

The wire contract (the panels' own protocol, unchanged):
  {"command": "dash", "payload": "page <name>" | "<obj>.<attr>=<value>"}
  {"command": "dash_map", "pages": [7, 8, ...]}
  {"command": "tft_update"}  -> the panel pulls ITS tft over HTTP
  the touch: nspanel/<hostname>/touch {"page":N,"component":N,"event":0}
"""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
import logging
import os
import shutil
import tempfile

from homeassistant.core import callback
from homeassistant.helpers.event import async_track_state_change_event

from . import display
from ..const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# the widgets that carry the on/off state as .val
_TOGGLE_WIDGETS = ("light", "switch", "fan")  # P609b: the fan toggles


def _cmd_topic(panel) -> str:
    """The panel subscribes to nspanel/<hostname VERBATIM>/command — the
    display name NEVER goes in the topic (the spaces/handling differ); the
    hostname, else the MAC (the safe wire identity)."""
    hostname = panel.hostname or panel.mac
    return f"nspanel/{hostname}/command"


class DisplayService:
    """The compile-and-send, the mirroring, the touch routing."""

    # P555: one compile at a time — concurrent Sends spawn parallel
    # nxwright subprocesses (a memory-pressure DoS from the ws)
    _COMPILE_SEM = asyncio.Semaphore(1)

    def __init__(self, hass, app_obj) -> None:
        self.hass = hass
        self.app = app_obj
        self.maps: dict[str, dict] = {}
        self.page_ids: dict[str, list[int]] = {}
        self.delivered: dict[str, dict] = {}
        self.capabilities: dict[str, dict] = {}  # P550: mac -> {global tile idx: cap}
        self.panel_page: dict[str, int] = {}  # P555: mac -> the last touch's page id
        # P571 PHASE 3: the open popup per panel + the countdown timers
        self.open_popup: dict[str, dict] = {}
        self._countdown_tasks: dict[str, object] = {}
        self._unsub_state = None
        # P570: the DELIVERY PERSISTS — the in-memory delivery died at every
        # restart (an update, a HA restart): the panels' touches, the control
        # pages and the mirroring were dead until the user remembered Send
        from homeassistant.helpers.storage import Store
        from ..const import DOMAIN
        self._delivery_store = Store(self.hass, 1, DOMAIN + "_delivery")

    # -- P550: the entity capabilities ------------------------------------

    def _detect_capabilities(self, design: dict) -> dict:
        """What a card's entity can DO beyond on/off — read from HA at Send:
        the light's colour modes/brightness, the climate's hvac modes and
        the temperature range, the cover's position, the fan's speed."""
        caps: dict[int, dict] = {}
        pages = design.get("pages") or []
        if not pages:
            return caps
        for gi, tile in enumerate(pages[0].get("tiles", [])):
            eid = str(tile.get("entity_id") or "")
            if not eid or "." not in eid:
                continue
            dom = eid.split(".")[0]
            st = self.hass.states.get(eid)
            attrs = st.attributes if st else {}
            name = (attrs.get("friendly_name") or eid.split(".", 1)[1])
            if dom == "light":
                modes = list(attrs.get("supported_color_modes") or [])
                has_rgb = any(m in ("rgb", "rgbw", "rgbww", "xy", "hs") for m in modes)
                has_ct = "color_temp" in modes
                dim = any(m in ("brightness", "rgb", "rgbw", "rgbww", "xy", "hs",
                                "color_temp") for m in modes)
                if has_rgb or has_ct or dim:
                    caps[gi] = {"kind": "light", "rgb": has_rgb, "ct": has_ct,
                                "dim": dim, "name": name}
            elif dom == "climate":
                caps[gi] = {"kind": "climate", "name": name,
                            "modes": list(attrs.get("hvac_modes") or []),
                            "min": float(attrs.get("min_temp") or 7),
                            "max": float(attrs.get("max_temp") or 35),
                            "step": float(attrs.get("target_temperature_step") or 0.5)}
            elif dom == "cover":
                feats = int(attrs.get("supported_features") or 0)
                caps[gi] = {"kind": "cover", "name": name,
                            "position": bool(feats & 4)}
            elif dom == "fan":
                caps[gi] = {"kind": "fan", "name": name}
        return caps

    # -- the compile + the send ------------------------------------------

    async def async_send_to_panel(self, mac: str) -> dict:
        """The Studio's Send: the design -> the generation -> the compile ->
        the per-panel TFT -> the tft_update command. The explicit action."""
        panel = self.app.config.panel_by_mac(mac)
        if panel is None:
            return {"ok": False, "error": "no such panel"}
        design = self.app.designs.get(mac)
        if not design or not design.get("pages"):
            return {"ok": False, "error": "no design saved for this panel"}

        kit = display.kit_dir(self.hass)
        if not os.path.isdir(kit):
            return {"ok": False, "error": "the panel engine is not installed "
                                          "(update it from the Updates page)"}
        # P582: the compile toolchain must exist in the runtime engine — a
        # partial install (the manifest says current, the files are gone)
        # produced only "Unknown error"; name the missing part
        eng = display.engine_dir(self.hass)
        for need in ("nxwright/__main__.py", "nxwright_firmware/firmware"):
            if not os.path.exists(os.path.join(eng, need)):
                return {"ok": False, "error": (
                    f"the engine is incomplete: {need} is missing — "
                    "Updates → The panel engine → Update (it re-installs "
                    "and repairs)")}

        # the photos: the design pages' photo names -> the uploaded files
        # (P522: the screensaver's background photo rides the same gallery)
        photos_dir = os.path.join(self.hass.config.path(""),
                                  "nspanel_core_photos")
        photos = {}
        for page in design.get("pages", []):
            photo = str(page.get("photo", "") or "")
            if photo:
                src = os.path.join(photos_dir, photo + ".jpg")
                if os.path.isfile(src):
                    photos[photo] = src
        ss_bg = design.get("ss_bg")
        ss_photo = str(ss_bg.get("photo", "") or "") if isinstance(ss_bg, dict) else ""
        if ss_photo and ss_photo not in photos:
            src = os.path.join(photos_dir, ss_photo + ".jpg")
            if os.path.isfile(src):
                photos[ss_photo] = src

        # P590: the Send's stages flow to the Studio — the live preview
        # shows the compile, then the panel's real transfer progress
        self.app.emit({"kind": "send_stage", "mac": mac, "stage": "compile"})
        async with self._COMPILE_SEM:
            page_names = await self._generate_and_compile(design, photos, kit, panel, mac)
        self.app.emit({"kind": "send_stage", "mac": mac, "stage": "push"})

        # the map: the delivered design + the component addressing
        self.maps[mac] = display.build_component_map(
            os.path.join(tempfile.gettempdir(), "nspgen"),
            page_names) if False else self._build_map_from_design(
                design, page_names, capabilities=self.capabilities.get(mac))
        # the swipe walk = the dash WINDOWS only (the control pages are
        # reached by the press, not the swipe)
        self.page_ids[mac] = [m["page_id"] for m in self.maps[mac].values()
                              if "controls" not in m]
        self.delivered[mac] = design
        # P570: the delivery persists — the restart restores it
        import json as _j

        async def _persist_delivery():
            await self._delivery_store.async_save({"deliveries": {
                m: {"design": dsn, "maps": mps, "page_ids": pids, "capabilities": cps}
                for m, (dsn, mps, pids, cps) in {
                    # P572b: v IS the design (delivered[mac] = design) —
                    # v.get("design") wrote null and every boot restore
                    # after a restart left the presses dead
                    k: (v, self.maps.get(k), self.page_ids.get(k),
                        self.capabilities.get(k))
                    for k, v in self.delivered.items()
                }.items()
            }})
        self.hass.async_create_task(_persist_delivery())

        # the touch routing against the DELIVERED design
        self._start_state_listener()

        # the dash page map + the tft_update: the panel pulls ITS tft
        import json as _json
        await self._publish_cmd(
            panel, _json.dumps({"command": "dash_map",
                                "pages": self.page_ids[mac]}))
        await self._publish_cmd(panel, _json.dumps({"command": "tft_update"}))
        # P609: the VALUE flush — the tiles' value comps start "—" on the
        # freshly flashed display; push the entities' CURRENT states right
        # after (the Studio shows them immediately, the panel must too)
        for design_pg in (design.get("pages") or []):
            for tile in (design_pg.get("tiles") or []):
                eid = tile.get("entity_id")
                if not eid:
                    continue
                st = self.hass.states.get(eid)
                if st is None:
                    continue
                for stmt in self._item_statement(tile, st):
                    self.hass.async_create_task(self._publish_cmd(
                        panel, _json.dumps({"command": "dash", "payload": stmt})))
        # P595: THE POPUP COMPONENTS HIDE AFTER THE FLASH — the compile
        # bakes them VISIBLE (the Nextion's vis is runtime-only), so the
        # panel's dash showed the popup's controls open until a card press.
        # The vis=0 for every popup comp of every window, right after the
        # tft lands: the dash shows the cards; the press reveals the popup.
        m = self.maps.get(mac) or {}
        for window in m.values():
            for pop in (window.get("popups") or {}).values():
                for nm in pop.get("names", []):
                    await self._publish_cmd(panel, _json.dumps(
                        {"command": "dash", "payload": f"vis {nm},0"}))
        _LOGGER.info("The dashboard sent to %s: %s pages, the tft_update "
                     "published", panel.name, len(page_names))
        return {"ok": True, "pages": len(page_names)}


    async def _generate_and_compile(self, design, photos, kit, panel, mac) -> list[str]:
        """P555: the generate + the compile under the semaphore."""
        with tempfile.TemporaryDirectory(prefix="nspgen") as tmp:
            project = os.path.join(tmp, "project")
            # P605: the panel's show flags ride the design — the compile
            # bakes ONLY what the Studio shows (the runtime flags hid the
            # comps; the compiled defaults showed whenever the payload
            # lagged — the user's panel)
            design = dict(design)
            design["ss_shows"] = {
                "outside_temp": bool(panel.ss_outside_temp and panel.show_weather),
                "room_temp": bool(panel.ss_room_temp),
                "forecast": bool(panel.ss_forecast and panel.show_weather),
                "wind": bool(panel.ss_wind and panel.show_weather),
                "rain": bool(panel.ss_rain and panel.show_weather),
                "sunrise_sunset": bool(panel.ss_sunrise_sunset and panel.show_weather),
            }
            # P522b: the compiled screensaver page carries the SAME clock/
            # date fonts the runtime payload asserts (the hug matches the
            # size the panel actually shows)
            # P524: the design's FREE sizes drive the compiled fonts (the
            # panel's preset fields remain the fallback for old designs)
            free = display.ss_sizes(design) if design.get("ss_sizes") else None
            clock_px = (free or {}).get("clock", display.SS_PX.get(panel.clock_size, 48))
            date_px = (free or {}).get("date", display.SS_PX.get(panel.date_size, 24))
            ss_style = {
                "clock_font": display.ss_font_name(
                    clock_px, bool(panel.clock_bold)),
                "date_font": display.ss_font_name(
                    date_px, bool(panel.date_bold)),
                "outside_override": panel.outside_override,
                "room_override": panel.room_override,
            }
            # P550: what the cards' entities can DO — baked into the
            # control pages and kept for the touch routing
            caps = self._detect_capabilities(design)
            self.capabilities[mac] = caps
            page_names = display.generate_project(
                design, photos, kit, project, ss_style=ss_style,
                engine_dir=display.engine_dir(self.hass),
                capabilities=caps)
            out_tft = os.path.join(display.dashboards_dir(self.hass),
                                   f"{mac}.tft")
            await self.hass.async_add_executor_job(
                display.compile_project, self.hass, project, out_tft)
            return page_names


    def _build_map_from_design(self, design: dict, page_names: list[str],
                               capabilities: dict | None = None) -> dict:
        """The map from the GENERATOR's contract: the window w -> the page id
        (the kit pages + w), the tile i -> the component index (the
        generator's layout: the bg is 0, then the tile components in
        order: the button + the label pair per non-toggle tile).
        P549: the windows — the carry-aware chunking the generator ran.
        P550: the CONTROL pages follow (the ids after the windows), each
        with the touch map (the component index -> the action) and the
        value object names."""
        # the same chunking the generator ran (display.window_chunks)
        tiles0 = design.get("pages", [{}])[0].get("tiles", []) if design.get("pages") else []
        windows = display.window_chunks(tiles0)
        the_map = {}
        for wi, name in enumerate(page_names[:len(windows)]):
            chunk = windows[wi]
            comps = 1  # the bg
            tile_components = {}
            for ti, (gi, tile) in enumerate(chunk):
                kind = str(tile.get("entity_id", "")).split(".")[0] or "unbound"
                if kind in ("light", "switch"):
                    # P609: the button + the label + the value comps
                    tile_components[f"b{ti + 1}"] = comps
                    comps += 3
                else:
                    # P608/P609: the card picture + the hotspot (the touch)
                    # + the label + the value — the order the generator
                    # emits; b23's map missed the card comp (the touches
                    # were off by one on the climate/sensor tiles)
                    tile_components[f"b{ti + 1}"] = comps + 1
                    comps += 4
            comps += 1  # the back hotspot
            the_map[name] = {"page_id": 7 + wi, "components": [],
                             "tile_components": tile_components,
                             "_next_comp": comps}
        # P571 PHASE 3: the POPUPS (Rule 1) — they live ON the dash
        # windows now: each window's map carries its popup sets with the
        # component indices continuing after the back hotspot (the same
        # bake order — popup_specs is the bake's own code, so no drift)
        for spec in display.popup_specs(design, capabilities):
            name = page_names[spec["window"]] if spec["window"] < len(page_names) else None
            if not name or name not in the_map:
                continue
            start = the_map[name].get("_next_comp", 0)
            the_map[name]["popups"] = the_map[name].get("popups") or {}
            the_map[name]["popups"][spec["pre"]] = {
                "comp_start": start,
                "controls": {str(start + li): a
                             for li, a in spec["controls"].items()},
                "values": spec["values"],
                "names": spec["names"],
                "gi": spec["gi"],
                "entity_id": spec["entity_id"],
                "capabilities": dict(spec["cap"]),
            }
            the_map[name]["_next_comp"] = start + spec["n_comps"]
        for m in the_map.values():
            m.pop("_next_comp", None)
        return the_map

    async def _publish_cmd(self, panel, payload: str) -> None:
        from .mqtt import async_send_raw
        await async_send_raw(self.hass, _cmd_topic(panel), payload)

    # -- the state mirroring: the HA entities -> the dash statements ------

    def _start_state_listener(self) -> None:
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        entities = set()
        for d in self.delivered.values():
            for page in d.get("pages", []):
                for tile in page.get("tiles", []):
                    if tile.get("kind") != "scene":
                        entities.add(tile.get("entity_id"))
        entities.discard(None)
        entities.discard("")  # P542: the unbound cards subscribe to nothing
        if not entities:
            return

        @callback
        def _on_state(event):
            entity_id = event.data["entity_id"]
            new_state = event.data.get("new_state")
            if new_state is None:
                return
            for mac, design in self.delivered.items():
                panel = self.app.config.panel_by_mac(mac)
                if panel is None or not panel.online:
                    continue
                # P555: the statements address the CURRENT page's objects —
                # b1/t2 mean the tile on a dash window and the POWER/state
                # on a control page. Gate everything on the page the panel
                # last touched, or the writes corrupt whichever page is up.
                cur_page = self.panel_page.get(mac)
                page_ids = {m.get("page_id"): n for n, m in
                            (self.maps.get(mac) or {}).items()}
                cur_name = page_ids.get(cur_page)
                for pg in design.get("pages", []):
                    for ti, tile in enumerate(pg.get("tiles", [])):
                        if tile.get("entity_id") != entity_id:
                            continue
                        if cur_name is None or not cur_name.startswith("dash_"):
                            continue
                        for stmt in self._item_statement(tile, new_state):
                            self.hass.async_create_task(
                                self._publish_cmd(panel, json.dumps(
                                    {"command": "dash", "payload": stmt})))
                # P571 PHASE 3: the POPUP's live values — while a popup
                # is open and its entity changed, the values refresh in
                # place (the open check gates the writes: nothing lands
                # while the popup is closed — the objects are invisible)
                info = self.open_popup.get(mac)
                if info and info["entity_id"] == entity_id \
                        and (page_ids.get(cur_page)) == info["window"]:
                    for stmt in display.popup_value_statements(
                            info["gi"], info["cap"], new_state):
                        self.hass.async_create_task(
                            self._publish_cmd(panel, json.dumps(
                                {"command": "dash", "payload": stmt})))

        from homeassistant.helpers.event import async_track_state_change_event
        self._unsub_state = async_track_state_change_event(
            self.hass, list(entities), _on_state)

    def _item_statement(self, tile: dict, state) -> list[str]:
        """The HA state -> the dash statements for the tile. P555: the
        object is the tile's WINDOW-LOCAL b{n} — the dash windows carry
        b1..b4 each (the components are numbered per window), so the
        global tile index wrote objects that do not exist on the panel
        (the cards 5+ never mirrored).
        P609: the VALUE line is its own comp (v{n}) — the label (t{n})
        stays; the Studio shows BOTH. The toggles get the ON/OFF text
        beside the button state."""
        i = None
        for design in self.delivered.values():
            for pg in design.get("pages", []):
                for chunk in display.window_chunks(pg.get("tiles", []) or []):
                    for li, (gi, tl) in enumerate(chunk):
                        if tl is tile:
                            i = li + 1
                            break
                if i is not None:
                    break
            if i is not None:
                break
        if i is None:
            return []
        obj = f"b{i}"
        vobj = f"v{i}"
        kind = tile.get("kind")
        st = (state.state or "").lower()
        lit = False
        stmts = []
        if kind in _TOGGLE_WIDGETS:
            if st in ("on", "off"):
                lit = st == "on"
                stmts = [f"{obj}.val={1 if st == 'on' else 0}",
                         f'{vobj}.txt="{"ON" if st == "on" else "OFF"}"']
            else:
                stmts = []
        elif kind == "cover":
            if st in ("open", "closed"):
                lit = st == "open"
                stmts = [f'{vobj}.txt="{"OPEN" if st == "open" else "CLOSED"}"']
            else:
                stmts = []
        elif kind == "climate":
            temp = state.attributes.get("current_temperature")
            stmts = ([f'{vobj}.txt="{display._dash_text(f"{float(temp):.1f}")}"']
                     if temp is not None else [])
        elif kind == "sensor":
            value = str(state.state)
            if value in ("unknown", "unavailable", "none"):
                stmts = []
            else:
                unit = state.attributes.get("unit_of_measurement") or ""
                # P609b: the Studio slices the sensor value to 8 chars
                stmts = [f'{vobj}.txt="{display._dash_text((value + unit))[:8]}"']
        else:
            # P609b: the Studio's fallback branch — ON when on, — otherwise
            stmts = ([f'{vobj}.txt="ON"'] if st == "on" else [])
            lit = st == "on"
        # P609b: the LIT value is AMBER (#f5bc69 — the Studio's --amber);
        # the unlit is the txt colour — the colour rides the same mirror
        stmts.append(f'{vobj}.pco={"#f5bc69" if lit else "#e2e9ee"}')
        return stmts


    async def refresh_listeners(self) -> None:
        """P507: re-registered after the relay/button bindings change."""
        self._start_state_listener()

    # -- the touch routing: the panel presses -> the entity services ------

    async def restore(self) -> None:
        """P570: the delivery restores at the boot — the panels' touches,
        the control pages and the mirroring survive every app restart
        without the user remembering Send."""
        try:
            raw = await self._delivery_store.async_load()
        except Exception:  # noqa: BLE001
            raw = None
        if not raw:
            return
        for mac, d in (raw.get("deliveries") or {}).items():
            self.delivered[mac] = d.get("design")
            self.maps[mac] = d.get("maps") or {}
            self.page_ids[mac] = d.get("page_ids") or []
            # P572b: the JSON store round-trip stringifies the int keys
            # (gi) — the restored caps missed every lookup and the popup
            # never opened after a restart; normalize back to int
            self.capabilities[mac] = {
                int(k): v for k, v in (d.get("capabilities") or {}).items()
                if str(k).lstrip("-").isdigit()}
        _LOGGER.info("The delivery restored for %s panel(s) — the touches "
                     "and the mirroring are live without a new Send",
                     len(self.delivered))
        self._start_state_listener()

    def stop(self) -> None:
        """P555: the reload-safe unsubscribe (the leak doubled the mirroring)."""
        if self._unsub_state:
            try:
                self._unsub_state()
            except Exception:  # noqa: BLE001
                pass
            self._unsub_state = None

    def forget(self, mac: str) -> None:
        """P555: a deleted panel's delivery state goes with it."""
        self.maps.pop(mac, None)
        self.page_ids.pop(mac, None)
        self.delivered.pop(mac, None)
        self.capabilities.pop(mac, None)
        self.panel_page.pop(mac, None)
        self.open_popup.pop(mac, None)
        self._cancel_countdown(mac)
        self._start_state_listener()

    @callback
    def on_touch(self, mac: str, page_id: int, component: int, event: int) -> None:
        """The touch release (event 0) -> the tile -> the entity service.
        P550: a press on a card with a control page navigates the panel to
        it (with the fresh values); the touches ON a control page run the
        mapped actions (the colour, the brightness, the temperature...)."""
        # P555: the panel reports its page on every touch — the mirroring
        # gates on it (the dash statements addressed b1..b4 would corrupt a
        # control page's same-numbered objects, and vice versa)
        if event in (0, 1):
            self.panel_page[mac] = page_id
        if event != 0:
            return
        panel = self.app.config.panel_by_mac(mac)
        if panel is None:
            return
        design = self.delivered.get(mac)
        the_map = self.maps.get(mac)
        if design is None or not the_map:
            return

        # P550: the CONTROL page touches — the mapped actions
        for m in the_map.values():
            if m.get("page_id") != page_id or "controls" not in m:
                continue
            action = m["controls"].get(str(component))
            if not action:
                return
            if action.get("__back"):
                # the back: to the FIRST dash window (the cards)
                dash = next((n for n, mm in the_map.items()
                             if "controls" not in mm), None)
                if dash:
                    self.hass.async_create_task(self._publish_cmd(
                        panel, json.dumps({"command": "dash",
                                           "payload": f"page {dash}"})))
                return
            self._run_control(panel, m["entity_id"], action)
            return

        # the dash windows: the id -> the window -> the tile
        for name, m in the_map.items():
            if "controls" in m or m["page_id"] != page_id:
                continue
            wi = int(name.split("_")[1]) - 1
            tiles0 = design["pages"][0].get("tiles", [])
            windows = display.window_chunks(tiles0)
            if wi >= len(windows):
                return
            # P571 PHASE 3: the POPUP's controls live on this page — a
            # touch on any of them runs the mapped action (the ✕/the
            # outside strip close, the rest act on the popup's entity)
            for pop in (m.get("popups") or {}).values():
                action = pop["controls"].get(str(component))
                if not action:
                    continue
                if action.get("__close"):
                    self._close_popup(panel, mac)
                    return
                self._run_control(panel, pop["entity_id"], action)
                self._refresh_popup_values(panel, mac)
                return
            # the component -> the tile
            for ti, (gi, tile) in enumerate(windows[wi]):
                key = f"b{ti + 1}"
                if m["tile_components"].get(key) != component:
                    continue
                entity_id = tile.get("entity_id")
                if not entity_id:
                    return
                domain = entity_id.split(".")[0]
                # P571 PHASE 3 (Rule 1): the complex entity -> the POPUP
                # shows IN PLACE on the dashboard — no page navigation
                cap = self.capabilities.get(mac, {}).get(gi)
                if cap:
                    self._open_popup(panel, mac, name, gi, cap, entity_id)
                    return
                if domain in ("light", "switch", "fan", "input_boolean", "siren",
                              "humidifier", "water_heater", "valve", "remote",
                              "media_player", "vacuum"):
                    # P511: the press = TOGGLE (the 0.4.4 semantics — the
                    # state-read-then-set raced the rapid presses)
                    self.hass.async_create_task(self.hass.services.async_call(
                        domain, "toggle", {"entity_id": entity_id}, blocking=False))
                    return
                if domain == "lock":
                    st2 = self.hass.states.get(entity_id)
                    service = "unlock" if st2 and st2.state == "locked" else "lock"
                    self.hass.async_create_task(self.hass.services.async_call(
                        domain, service, {"entity_id": entity_id}, blocking=False))
                    return
                if domain in ("scene", "script"):
                    self.hass.async_create_task(self.hass.services.async_call(
                        domain, "turn_on", {"entity_id": entity_id},
                        blocking=False))
                    return
                if domain == "input_button":
                    self.hass.async_create_task(self.hass.services.async_call(
                        domain, "press", {"entity_id": entity_id},
                        blocking=False))
                    return
                if domain == "cover":
                    state = self.hass.states.get(entity_id)
                    service = "close_cover" if state and state.state == "open" else "open_cover"
                    self.hass.async_create_task(self.hass.services.async_call(
                        domain, service, {"entity_id": entity_id}, blocking=False))
                    return
            return

    def _run_control(self, panel, entity_id: str, action: dict) -> None:
        """One control-page action -> the entity service. The relative
        steps (the temperature, the position) read the CURRENT state."""
        if action.get("__back"):
            return
        service = str(action.get("service") or "")
        if "." not in service:
            return
        domain, svc = service.split(".", 1)
        data = dict(action.get("data") or {})
        if action.get("relative"):
            st = self.hass.states.get(entity_id)
            attrs = st.attributes if st else {}
            if action["relative"] == "temp":
                cur = attrs.get("temperature")
                cur = float(cur) if cur not in (None, "unknown", "unavailable") \
                    else (float(action["min"]) + float(action["max"])) / 2
                new = max(float(action["min"]), min(float(action["max"]),
                                                    cur + float(action["step"])))
                # P572b: the SERVICE field is `temperature` — the old
                # target_temperature key made HA reject every call
                # ("at least one of ['temperature', ...] is required")
                data["temperature"] = round(new, 1)
            elif action["relative"] == "position":
                cur = attrs.get("current_position")
                cur = float(cur) if cur not in (None, "unknown", "unavailable") else 0
                data["position"] = int(max(0, min(100, cur + float(action["step"]))))
        self.hass.async_create_task(self.hass.services.async_call(
            domain, svc, {"entity_id": entity_id, **data}, blocking=False))

    # P571 PHASE 3: THE POPUP (Rule 1) — press the card -> the popup's
    # baked components show IN PLACE on the dashboard (the firmware's vis
    # commands), the fresh values land first, the 15s countdown runs
    # beside the ✕ and closes it; the state listener refreshes the
    # values while it is open. No page navigation anywhere.
    def _open_popup(self, panel, mac: str, window_name: str, gi: int,
                    cap: dict, entity_id: str) -> None:
        the_map = self.maps.get(mac) or {}
        pop = ((the_map.get(window_name) or {}).get("popups") or {}).get(f"pp{gi}")
        if not pop:
            return
        state = self.hass.states.get(entity_id)

        async def _show():
            # the values BEFORE the show (they land on the hidden objects,
            # the vis reveals them already correct)
            for stmt in display.popup_value_statements(gi, cap, state):
                await self._publish_cmd(panel, json.dumps(
                    {"command": "dash", "payload": stmt}))
            for nm in pop["names"]:
                await self._publish_cmd(panel, json.dumps(
                    {"command": "dash", "payload": f"vis {nm},1"}))
            self.open_popup[mac] = {"window": window_name, "pre": f"pp{gi}",
                                    "gi": gi, "cap": dict(cap),
                                    "entity_id": entity_id, "names": pop["names"]}
            self._start_countdown(panel, mac)

        self._cancel_countdown(mac)
        self.hass.async_create_task(_show())

    def _start_countdown(self, panel, mac: str, seconds: int = 15) -> None:
        """P586 (the user: the countdown text is useless — removed): the
        popup still closes ITSELF after 15s, silently — one delayed
        callback, cancellable, no writes to any text."""
        from homeassistant.helpers.event import async_call_later

        async def _close(_now=None):
            if self.open_popup.get(mac):
                await self._close_popup_async(panel, mac)

        self._countdown_tasks[mac] = async_call_later(
            self.hass, timedelta(seconds=seconds), _close)

    def _cancel_countdown(self, mac: str) -> None:
        task = self._countdown_tasks.pop(mac, None)
        if task:
            try:
                task()
            except Exception:  # noqa: BLE001
                pass

    def _close_popup(self, panel, mac: str) -> None:
        self._cancel_countdown(mac)
        self.hass.async_create_task(self._close_popup_async(panel, mac))

    async def _close_popup_async(self, panel, mac: str) -> None:
        self._cancel_countdown(mac)
        info = self.open_popup.pop(mac, None)
        if not info:
            return
        for nm in info["names"]:
            await self._publish_cmd(panel, json.dumps(
                {"command": "dash", "payload": f"vis {nm},0"}))

    def _refresh_popup_values(self, panel, mac: str) -> None:
        """After a popup control acted — the fresh values land at once."""
        info = self.open_popup.get(mac)
        if not info:
            return
        state = self.hass.states.get(info["entity_id"])

        async def _vals():
            for stmt in display.popup_value_statements(
                    info["gi"], info["cap"], state):
                await self._publish_cmd(panel, json.dumps(
                    {"command": "dash", "payload": stmt}))

        self.hass.async_create_task(_vals())
