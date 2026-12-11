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
_TOGGLE_WIDGETS = ("light", "switch")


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

        async with self._COMPILE_SEM:
            page_names = await self._generate_and_compile(design, photos, kit, panel, mac)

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
                    k: (v.get("design"), self.maps.get(k), self.page_ids.get(k),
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
        _LOGGER.info("The dashboard sent to %s: %s pages, the tft_update "
                     "published", panel.name, len(page_names))
        return {"ok": True, "pages": len(page_names)}


    async def _generate_and_compile(self, design, photos, kit, panel, mac) -> list[str]:
        """P555: the generate + the compile under the semaphore."""
        with tempfile.TemporaryDirectory(prefix="nspgen") as tmp:
            project = os.path.join(tmp, "project")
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
                    tile_components[f"b{ti + 1}"] = comps
                    comps += 1
                else:
                    # the hotspot + the label text: the touch = the hotspot
                    tile_components[f"b{ti + 1}"] = comps
                    comps += 2
            comps += 1  # the back hotspot
            the_map[name] = {"page_id": 7 + wi, "components": [],
                             "tile_components": tile_components}
        # P550: the control pages — the ids after the windows; the touch
        # map = the component index -> the action; the values = the object
        # names the statements address
        n_win = len(windows)
        photo0 = design.get("pages", [{}])[0].get("photo", "") if design.get("pages") else ""
        bg0 = photo0 or "bg_plain"
        page_bg_co = (design.get("pages", [{}])[0].get("bg") if design.get("pages") else "") or "#0d1016"
        for k, spec in enumerate(display.control_specs(design, capabilities)):
            cap = dict(spec["cap"])
            friendly = str(cap.get("name") or spec["entity_id"])
            cpage = display.control_page(spec["name"], cap, spec["entity_id"],
                                         friendly, bg_pic=bg0, bg_co=page_bg_co)
            the_map[spec["name"]] = {
                "page_id": 7 + n_win + k,
                "controls": {str(idx): a for idx, a in cpage["controls"].items()},
                "values": cpage["values"],
                "entity_id": spec["entity_id"],
                "capabilities": cap,
            }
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
                        stmt = self._item_statement(tile, new_state)
                        if stmt:
                            self.hass.async_create_task(
                                self._publish_cmd(panel, json.dumps(
                                    {"command": "dash", "payload": stmt})))
                # the CONTROL page values — only while the panel sits on
                # THAT control page (the values refresh at the open too)
                if cur_name and cur_name.startswith("ctl_"):
                    gi = next((g for g, t in enumerate(
                        design.get("pages", [{}])[0].get("tiles", []))
                        if t.get("entity_id") == entity_id), None)
                    cap = self.capabilities.get(mac, {}).get(gi)
                    ctl_of_cap = f"ctl_{gi + 1}" if gi is not None else None
                    if cap and ctl_of_cap == cur_name:
                        for stmt in display.ctl_value_statements(cap, new_state):
                            self.hass.async_create_task(
                                self._publish_cmd(panel, json.dumps(
                                    {"command": "dash", "payload": stmt})))

        from homeassistant.helpers.event import async_track_state_change_event
        self._unsub_state = async_track_state_change_event(
            self.hass, list(entities), _on_state)

    def _item_statement(self, tile: dict, state) -> str | None:
        """The HA state -> the dash statement for the tile. P555: the
        object is the tile's WINDOW-LOCAL b{n} — the dash windows carry
        b1..b4 each (the components are numbered per window), so the
        global tile index wrote objects that do not exist on the panel
        (the cards 5+ never mirrored)."""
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
            return None
        obj = f"b{i}"
        kind = tile.get("kind")
        st = (state.state or "").lower()
        if kind in _TOGGLE_WIDGETS:
            if st in ("on", "off"):
                return f"{obj}.val={1 if st == 'on' else 0}"
            return None
        # P555: the VALUE text lives in t{i} (the generator's non-toggle
        # tile = the hotspot b{i} for the touch + the text t{i} for the
        # display) — b{i}.txt wrote to the invisible hotspot and the
        # sensor/climate values never showed
        obj = f"t{i}"
        if kind == "climate":
            temp = state.attributes.get("current_temperature")
            if temp is not None:
                return f'{obj}.txt="{display._dash_text(f"{float(temp):.1f}")}"'
            return None
        if kind == "sensor":
            value = str(state.state)
            if value in ("unknown", "unavailable", "none"):
                return None
            unit = state.attributes.get("unit_of_measurement") or ""
            text = display._dash_text((value + unit))[:32]
            return f'{obj}.txt="{text}"'
        return None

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
            self.capabilities[mac] = d.get("capabilities") or {}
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
            # the component -> the tile
            for ti, (gi, tile) in enumerate(windows[wi]):
                key = f"b{ti + 1}"
                if m["tile_components"].get(key) != component:
                    continue
                entity_id = tile.get("entity_id")
                if not entity_id:
                    return
                domain = entity_id.split(".")[0]
                # P550: the complex entity -> the CONTROL PAGE on the panel
                cap = self.capabilities.get(mac, {}).get(gi)
                if cap:
                    self._open_control_page(panel, mac, name, entity_id, cap)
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
                data["target_temperature"] = round(new, 1)
            elif action["relative"] == "position":
                cur = attrs.get("current_position")
                cur = float(cur) if cur not in (None, "unknown", "unavailable") else 0
                data["position"] = int(max(0, min(100, cur + float(action["step"]))))
        self.hass.async_create_task(self.hass.services.async_call(
            domain, svc, {"entity_id": entity_id, **data}, blocking=False))

    def _open_control_page(self, panel, mac: str, source_window: str,
                           entity_id: str, cap: dict) -> None:
        """Navigate the panel to the card's control page, then push the
        fresh values (the statements land AFTER the navigation, so they
        apply to the new current page)."""
        gi_caps = self.capabilities.get(mac, {})
        gi = next((g for g, c in gi_caps.items() if c is cap), None)
        ctl_name = f"ctl_{gi + 1}" if gi is not None else None
        if not ctl_name:
            return
        state = self.hass.states.get(entity_id)

        async def _nav():
            await self._publish_cmd(panel, json.dumps(
                {"command": "dash", "payload": f"page {ctl_name}"}))
            for stmt in display.ctl_value_statements(cap, state):
                await self._publish_cmd(panel, json.dumps(
                    {"command": "dash", "payload": stmt}))

        self.hass.async_create_task(_nav())
