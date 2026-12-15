"""NSPanel Core — the app hub: the state, the events, the actions.

One object the websocket layer talks to. The UI never touches the
manager/internals — only this snapshot/subscription surface.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
from types import SimpleNamespace

from homeassistant.core import callback

from ..const import DOMAIN
from .discovery import Discovery
from .store import AppConfig, AppStore, STORAGE_KEY

_LOGGER = logging.getLogger(__name__)


def _normalize_single_page(design: dict) -> None:
    """P542: the ONE expanding page. The legacy multi-page designs merge
    into pages[0] — the tiles concatenate in order, pages[0]'s bg/photo/
    title stay. The page then expands sideways at compile time (the
    windows of 4 cards the firmware's swipe walks). In-place."""
    pages = design.get("pages") if isinstance(design, dict) else None
    if not isinstance(pages, list) or not pages:
        if isinstance(design, dict):
            design["pages"] = [{"name": "home", "title": "Home", "tiles": []}]
        return
    if len(pages) == 1:
        if isinstance(pages[0], dict) and not isinstance(pages[0].get("tiles"), list):
            pages[0]["tiles"] = []
        return
    first = pages[0] if isinstance(pages[0], dict) else {"name": "home", "title": "Home"}
    tiles = []
    for pg in pages:
        if isinstance(pg, dict) and isinstance(pg.get("tiles"), list):
            tiles.extend(pg["tiles"])
    first["tiles"] = tiles
    design["pages"] = [first]


class NSPanelCoreApp:
    def __init__(self, hass) -> None:
        self.hass = hass
        self.config = AppConfig()
        self.config_store = AppStore(hass, self.config)
        self.discovery = Discovery(self)
        self.unsubs: list = []
        self._subscribers: dict[int, callable] = {}
        self._event_seq = 0
        # P501: the per-panel live state (the hardware telemetry) + the logs
        self.status_data: dict[str, dict] = {}
        self.logs: dict[str, list] = {}
        # P572: the engine's published-latest probe (the cached 30-min
        # result; the REQUIRED comparison below is local, never probed)
        self._engine_probe: dict = {"at": 0, "latest": "", "busy": False}
        # P505: the display service (the compile/send/mirror/touch) — the
        # designs loaded FIRST, then the service (the delivered map)
        from .display_service import DisplayService
        self.display_service = DisplayService(hass, self)
        # P501: the dashboard designs (the studio) — the store file
        self.designs: dict[str, dict] = {}
        self._design_store = None

    # -- the lifecycle ---------------------------------------------------

    async def async_start(self) -> None:
        await self.config_store.async_load()
        from homeassistant.helpers.storage import Store
        self._design_store = Store(self.hass, 1, STORAGE_KEY + "_designs")
        raw = await self._design_store.async_load()
        if raw:
            self.designs = raw.get("designs", {})
            # P542: the legacy multi-page designs merge into the ONE
            # expanding page at load — every downstream consumer (the
            # studio, the save, the Send) sees a single page from boot
            for mac in list(self.designs):
                _normalize_single_page(self.designs[mac])
        from .mqtt import async_subscribe_panels
        await async_subscribe_panels(self.hass, self)
        await self.discovery.start()
        # P507: the relay bindings + the design mirrors live from the boot —
        # not only after a send or a settings change
        # P570: the delivery restores first — the touches, the control pages
        # and the mirroring survive every restart without a new Send
        await self.display_service.restore()
        self.display_service._start_state_listener()
        # P551: the button modes + the relay positions push at the boot —
        # the panel knows its detached buttons before the first press
        for p in self.config.panels:
            if p.accepted and not p.denied:
                try:
                    await self.push_button_config(p)
                except Exception:  # noqa: BLE001 — no broker yet: retry on save
                    pass
        # P522: the panel's screensaver clock — the firmware subscribes to
        # nspanel/status/{time,date,ampm} and the rewrite never published
        # them, so the screensaver ran dead at 00:00. The minute timer.
        from homeassistant.helpers.event import async_track_time_interval
        from datetime import timedelta
        try:
            await self.publish_clock()
        except Exception:  # noqa: BLE001 — no broker yet: the timer still starts
            pass
        self.unsubs.append(async_track_time_interval(
            self.hass, self._cb_clock, timedelta(seconds=60)))
        # P523 (the user: "weather can be found automatically from HA
        # integration"): the retained nspanel/status/weather feed the
        # firmware renders on the screensaver — the weather entity is
        # auto-detected from HA's integrations, no user pick. The feed goes
        # out at boot, every 30 minutes and on the weather state change.
        try:
            await self.publish_weather()
        except Exception:  # noqa: BLE001 — no broker yet: the timer still starts
            pass
        self.unsubs.append(async_track_time_interval(
            self.hass, self._cb_weather, timedelta(minutes=30)))
        # P606b: the room-sensor watcher (the bindings follow the panels)
        self._room_unsubs: list = []
        self._room_tracker_rebuild()
        # the boot-order catch-up: some weather integrations evaluate their
        # forecast after the config entries' setup, so the first boot publish
        # can carry no forecast rows — one re-publish shortly after
        from homeassistant.helpers.event import async_call_later
        self.unsubs.append(async_call_later(
            self.hass, 120, self._cb_weather))
        weather_ids = [s.entity_id for s in self.hass.states.async_all("weather")]
        if weather_ids:
            from homeassistant.helpers.event import async_track_state_change_event
            self.unsubs.append(async_track_state_change_event(
                self.hass, weather_ids, self._cb_weather_state))
        _LOGGER.info("NSPanel Core started: %s panels, %s rooms",
                     len(self.config.panels), len(self.config.rooms))

    def stop(self) -> None:
        # P555: the state listener unsubscribes too — on a config-entry
        # reload the old closure stayed subscribed and the mirroring
        # published every statement twice
        try:
            self.display_service.stop()
        except Exception:  # noqa: BLE001
            pass
        for unsub in self.unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass

    @callback
    def _cb_clock(self, _now) -> None:
        self.hass.async_create_task(self.publish_clock())

    # P606b: the room-sensor watcher — the bound sensor's change republishes
    # that panel's screensaver payload (the room value on the glass follows
    # HA, not the panel's internal probe). One tracker over all the bound
    # entity ids; rebuilt whenever the panels change.
    def _room_tracker_rebuild(self) -> None:
        for unsub in getattr(self, "_room_unsubs", []):
            try:
                unsub()
            except Exception:
                pass
        self._room_unsubs = []
        ids = {p.room_sensor_entity for p in self.config.panels
               if getattr(p, "room_sensor_entity", "")}
        if not ids:
            return
        from homeassistant.helpers.event import async_track_state_change_event
        def _cb(event):
            eid = event.data.get("entity_id")
            for p in self.config.panels:
                if getattr(p, "room_sensor_entity", "") == eid:
                    self.hass.async_create_task(self.publish_screensaver(p))
        self._room_unsubs.append(async_track_state_change_event(
            self.hass, list(ids), _cb))

    def _cb_panels_changed(self, _event=None) -> None:
        self._room_tracker_rebuild()

    async def publish_clock(self) -> None:
        """P522: the display strings the panel writes to the screensaver —
        immediately and on every screensaver open (the firmware caches them).
        P600: the AM/PM only when a panel runs the 12-hour clock; the 24-hour
        panels get the empty string and the firmware hides the element."""
        from homeassistant.components import mqtt as mqtt_mod
        from homeassistant.util import dt as dt_util
        from . import display as _display
        time_s, date_s, ampm_s = _display.clock_payloads(dt_util.now())
        # P604: the AM/PM element is RETIRED — the 12-hour time string
        # carries its own " PM" (one element, one box); the ampm topic
        # publishes empty so every firmware hides the element
        ampm_s = ""
        # P603: the 12-hour STRING rides its own topic — the panels on
        # 0.2.22+ pick the format by their own clock_12h switch (mixed
        # fleets stay correct); the old firmware ignores time12 and keeps
        # the 24h string. The 24h topic stays untouched.
        time12_s, _, _ = _display.clock_payloads(dt_util.now(), True)
        await mqtt_mod.async_publish(self.hass, "nspanel/status/time", time_s, 1, False)
        await mqtt_mod.async_publish(self.hass, "nspanel/status/time12", time12_s, 1, False)
        await mqtt_mod.async_publish(self.hass, "nspanel/status/date", date_s, 1, False)
        await mqtt_mod.async_publish(self.hass, "nspanel/status/ampm", ampm_s, 1, False)

    # -- P523: the auto-detected weather feed ----------------------------

    def _pick_weather(self):
        """The HA weather entity, found automatically: the one whose id
        carries 'home' first, then the first by id. None when the instance
        has no usable weather entity (the wire stays empty — the panel's
        overrides still work)."""
        states = [s for s in self.hass.states.async_all("weather")
                  if s.state not in ("", "unknown", "unavailable")]
        if not states:
            return None
        states.sort(key=lambda s: (0 if "home" in s.entity_id else 1, s.entity_id))
        return states[0]

    async def _weather_forecast(self, st) -> list:
        """The daily rows: the forecast attribute when the integration
        serves it, otherwise the weather.get_forecasts service (some
        integrations only answer there). Best effort — no rows is legal."""
        rows = st.attributes.get("forecast")
        if isinstance(rows, list) and rows:
            return rows[:5]
        from homeassistant.util import dt as _dt
        for ftype in ("daily", "twice_daily"):
            try:
                res = await self.hass.services.async_call(
                    "weather", "get_forecasts",
                    {"entity_id": st.entity_id, "type": ftype},
                    blocking=True, return_response=True)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("NSPanel Core: the weather forecast service "
                              "(%s) failed: %s", ftype, err)
                continue
            if not isinstance(res, dict):
                continue
            rows = (res.get(st.entity_id) or res.get("forecast")
                    or (next(iter(res.values())) if len(res) == 1 else []))
            if isinstance(rows, dict):
                rows = rows.get("forecast", [])
            if isinstance(rows, list) and rows:
                return rows[:5]
        return []

    async def publish_weather(self) -> None:
        """P523: the retained weather payload the panel's firmware renders
        on the screensaver (nspanel/status/weather, the screensaver_parse
        contract). The topic is shared — one instance, one feed."""
        st = self._pick_weather()
        if st is None:
            _LOGGER.info("NSPanel Core: no HA weather entity found — the "
                         "screensaver weather keeps the overrides/placeholders")
            return
        from . import display as _display
        st = self._pick_weather()
        if st is None:
            _LOGGER.info("NSPanel Core: no HA weather entity found — the "
                         "screensaver weather keeps the overrides/placeholders")
            return
        # most weather integrations carry no sunrise/sunset — the sun
        # integration always has them, and the firmware shows both when the
        # screensaver's sunrise/sunset flag is on
        attrs = dict(st.attributes)
        sun = self.hass.states.get("sun.sun")
        if sun:
            attrs.setdefault("sunrise", sun.attributes.get("next_rising"))
            attrs.setdefault("sunset", sun.attributes.get("next_setting"))
        st = SimpleNamespace(entity_id=st.entity_id, state=st.state, attributes=attrs)
        payload = _display.weather_payload(st, await self._weather_forecast(st))
        if payload is None:
            return
        from homeassistant.components import mqtt as mqtt_mod
        await mqtt_mod.async_publish(self.hass, "nspanel/status/weather",
                                     json.dumps(payload, ensure_ascii=False), 1, True)

    @callback
    def _cb_weather(self, _now) -> None:
        self.hass.async_create_task(self.publish_weather())

    @callback
    def _cb_weather_state(self, event) -> None:
        self.hass.async_create_task(self.publish_weather())

    # -- the snapshot + the events (the websocket surface) ---------------

    def snapshot(self) -> dict:
        return {
            "panels": [p.to_dict() for p in self.config.panels],
            "discovered": list(self.discovery.found.values()),
            "rooms": [r.to_dict() for r in self.config.rooms],
            "app_version": self.hass.data.get(f"{DOMAIN}_version", ""),
            "engine_status": self.engine_status(),
            "events": list(getattr(self, "events", [])),
        }

    def engine_status(self) -> dict:
        """P572: the engine's own versioning honoured — the app NEVER
        overwrites or auto-updates the runtime engine. It compares the
        INSTALLED version against the app's minimum (required=True — the
        app is built and tested against it, it breaks without it) and
        against the published latest (available=True — soft). The Studio
        shows the persistent notice; the button stays explicit on the
        Updates page."""
        from .updates import (MIN_ENGINE_VERSION, engine_version,
                              version_key)
        disk = engine_version(self.hass)
        kd, km = version_key(disk), version_key(MIN_ENGINE_VERSION)
        required = bool(kd is None or (km is not None and kd < km))
        self._maybe_probe_engine()
        latest = str(self._engine_probe.get("latest", ""))
        kl, kd2 = version_key(latest), version_key(disk)
        available = bool(kl and kd2 and kl != kd2)
        return {"disk": disk, "min": MIN_ENGINE_VERSION, "required": required,
                "latest": latest, "available": available}

    def _maybe_probe_engine(self) -> None:
        """The published-latest probe: cached 30 min, run on an executor
        thread, NEVER blocking the snapshot (the urlopen in the loop
        stalled HA — P555's lesson). When it lands the app pushes the
        event and the UI repaints with the notice."""
        import time as _t
        p = self._engine_probe
        if p.get("busy") or _t.time() - p.get("at", 0) < 1800:
            return
        p["busy"] = True

        def _probe():
            try:
                from .updates import latest_engine_version
                p["latest"] = latest_engine_version()
            except Exception:  # noqa: BLE001 — offline: the cache stays
                pass
            p["at"] = _t.time()
            p["busy"] = False
            self.hass.loop.call_soon_threadsafe(
                self.emit, {"kind": "engine_probe",
                            "latest": p.get("latest", "")})

        try:
            self.hass.async_add_executor_job(_probe)
        except Exception:  # noqa: BLE001
            p["busy"] = False

    def subscribe_events(self, forward) -> callable:
        """The UI subscribes once; the pushes flow as the event messages."""
        self._event_seq += 1
        token = self._event_seq
        self._subscribers[token] = forward
        return lambda: self._subscribers.pop(token, None)

    def emit(self, data: dict) -> None:
        # P507: the app's event ring — the Logs view reads the last 40
        try:
            self.events.append(data)
            del self.events[:-40]
        except AttributeError:
            self.events = [data]
        for fwd in list(self._subscribers.values()):
            try:
                fwd(data)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("the app push failed")

    # -- P551: the button config + the relay positions --------------------

    async def push_button_config(self, panel) -> None:
        """The studio's button modes + the relay positions reach the
        firmware's set_button_config (the push NEVER existed — the
        detach never actually reached the panel)."""
        from . import mqtt as _mqtt_mod
        mode = {"follow": "3", "detached": "1"}
        payload: dict = {
            "command": "set_button_config",
            "button1_mode": mode.get(panel.button1_mode, "0"),
            "button2_mode": mode.get(panel.button2_mode, "0"),
        }
        for n in (1, 2):
            pos = getattr(panel, f"relay{n}_pos", "")
            if pos in ("on", "off"):
                # the boot position rides the same push (P359's field)
                payload[f"relay{n}_default_mode"] = "1" if pos == "on" else "0"
        host = panel.hostname or panel.mac
        await _mqtt_mod.async_send_raw(self.hass, f"nspanel/{host}/command",
                                       json.dumps(payload))

    async def set_relay(self, panel, n: int, on: bool) -> None:
        """The immediate relay position — the relay respects it (the
        detached button never touches the relay)."""
        from . import mqtt as _mqtt_mod
        host = panel.hostname or panel.mac
        await _mqtt_mod.async_send_raw(self.hass, f"nspanel/{host}/r{n}_cmd",
                                       "1" if on else "0")

    # -- the identity + the status ---------------------------------------

    def resolve_identity(self, ident: str):
        """The status topic ident (the mac or the hostname) -> the panel."""
        ident_l = (ident or "").strip().lower()
        panel = self.config.panel_by_mac(ident_l)
        if panel is not None:
            return panel
        return next((p for p in self.config.panels
                     if p.hostname and p.hostname.lower() == ident_l), None)

    @callback
    def push_status(self, panel, data: dict) -> None:
        # P501: keep the last telemetry for the panel detail (the hardware)
        self.status_data[panel.mac] = data
        self.emit({"kind": "status", "mac": panel.mac, "data": data})

    def push_log(self, ident: str, line: str) -> None:
        panel = self.resolve_identity(ident)
        key = panel.mac if panel else ident
        buf = self.logs.setdefault(key, [])
        buf.append(line)
        del buf[:-60]
        self.emit({"kind": "log", "ident": key, "line": line})

    def panel_detail(self, mac: str) -> dict:
        """The panel detail for the UI: the identity + the last telemetry +
        the log tail + the settings."""
        panel = self.config.panel_by_mac(mac)
        if panel is None:
            return {}
        return {
            "panel": panel.to_dict(),
            "telemetry": self.status_data.get(panel.mac, {}),
            "logs": self.logs.get(panel.mac, [])[-40:],
        }

    # -- the designs (the studio) ----------------------------------------

    def get_design(self, mac: str) -> dict:
        design = self.designs.get(mac, {"mac": mac, "pages": [], "tiles_note": "the tiles live in the pages"})
        _normalize_single_page(design)  # P542: the ONE expanding page
        return design

    def _finish_design(self, design: dict, panel) -> dict:
        """P555: the heavy half of a design save — the ss clamp measurement
        (the kit copy, the font generation, the .zi measurement) and the ss
        field clamps. Pure: runs in the executor."""
        import copy as _copy
        design = _copy.deepcopy(design)
        from . import display as _display
        kit = _display.kit_dir(self.hass)
        # P526c: the FREE-size designs — the clamp measures with the GENERATED
        # fonts (a temp kit copy carries them), so the editor's dragged
        # positions SURVIVE the save (the kit-bbox clamp would snap them back
        # to the old 200px-era limits). The legacy designs keep the kit clamp.
        free_sizes = _display.ss_sizes(design) if design.get("ss_sizes") else None
        measure_kit = kit
        ss_style = {}
        if panel is not None and not free_sizes:
            ss_style = {
                "clock_font": ("NotoSans%d%s" % (
                    _display.SS_PX.get(panel.clock_size, 48),
                    "Bold" if panel.clock_bold else "")),
                "date_font": ("NotoSans%d%s" % (
                    _display.SS_PX.get(panel.date_size, 24),
                    "Bold" if panel.date_bold else "")),
            }
        try:
            if free_sizes:
                import tempfile
                tmp = tempfile.mkdtemp(prefix="nsp_ss_clamp_")
                shutil.copytree(kit, tmp)
                clock_bold = bool(panel.clock_bold) if panel else False
                date_bold = bool(panel.date_bold) if panel else False
                _display.ss_generate_fonts(tmp, free_sizes, clock_bold, date_bold,
                                           _display.engine_dir(self.hass))
                ss_style = {
                    "clock_font": _display.ss_font_name(free_sizes["clock"], clock_bold),
                    "date_font": _display.ss_font_name(free_sizes["date"], date_bold),
                }
                sizes = _display.ss_measure_comps(tmp, ss_style,
                                                  _display.engine_dir(self.hass))
            else:
                sizes = _display.ss_measure_comps(kit, ss_style,
                                                  _display.engine_dir(self.hass))
        except Exception as _err:  # noqa: BLE001
            _LOGGER.warning("the ss clamp measurement failed: %s", _err)
            sizes = {}
        if isinstance(design.get("ss_layout"), dict):
            norm = _display.normalize_ss_layout(measure_kit, design["ss_layout"], sizes)
            if norm:
                design["ss_layout"] = norm
            else:
                design.pop("ss_layout", None)
        else:
            design.pop("ss_layout", None)
        if isinstance(design.get("ss_colors"), dict):
            colors = {k: _display._hex_color(v, "")
                      for k, v in design["ss_colors"].items()
                      if k in _display.SS_COLOR_KEYS}
            colors = {k: v for k, v in colors.items() if v}
            if colors:
                design["ss_colors"] = colors
            else:
                design.pop("ss_colors", None)
        else:
            design.pop("ss_colors", None)
        if isinstance(design.get("ss_boxes"), dict):
            boxes = {k: _display._hex_color(v, "")
                     for k, v in design["ss_boxes"].items()
                     if k in _display.SS_BOX_KEYS}
            boxes = {k: v for k, v in boxes.items() if v}
            if boxes:
                design["ss_boxes"] = boxes
            else:
                design.pop("ss_boxes", None)
        else:
            design.pop("ss_boxes", None)
        bg = design.get("ss_bg")
        if isinstance(bg, dict):
            photo = str(bg.get("photo", "") or "")
            color = _display._hex_color(bg.get("color"), "") if not photo else ""
            if photo or color:
                design["ss_bg"] = {"photo": photo, "color": color}
            else:
                design.pop("ss_bg", None)
        else:
            design.pop("ss_bg", None)
        # P526: the CUSTOM elements (the free text + the emoji) — the safe
        # fields only, the positions/px clamped
        if isinstance(design.get("ss_custom"), list):
            items = []
            for it in design["ss_custom"]:
                if not isinstance(it, dict):
                    continue
                iid = str(it.get("id", ""))
                if not re.match(r"^c[0-9a-z]+$", iid):
                    continue
                kind = "emoji" if it.get("kind") == "emoji" else "text"
                try:
                    px = max(8, min(200, int(it.get("px", 24))))
                except (TypeError, ValueError):
                    px = 24
                try:
                    x = max(0, min(_display.PAGE_W - 1, int(it.get("x", 100))))
                    y = max(0, min(_display.PAGE_H - 1, int(it.get("y", 100))))
                except (TypeError, ValueError):
                    x, y = 100, 100
                item = {"id": iid, "kind": kind, "x": x, "y": y, "px": px}
                if kind == "emoji":
                    item["emoji"] = str(it.get("emoji", "😀"))[:8]
                else:
                    item["text"] = str(it.get("text", "Text"))[:24]
                    if it.get("bold"):
                        item["bold"] = True
                    color = _display._hex_color(it.get("color"), "")
                    if color:
                        item["color"] = color
                    box = _display._hex_color(it.get("box"), "")
                    if box:
                        item["box"] = box
                items.append(item)
            if items:
                design["ss_custom"] = items
            else:
                design.pop("ss_custom", None)
        else:
            design.pop("ss_custom", None)
        # P526b: the per-element FONT STYLE (the curated families) + the
        # HIDDEN groups (the user's remove-the-sun)
        if isinstance(design.get("ss_fonts"), dict):
            fonts = {k: v for k, v in design["ss_fonts"].items()
                     if k in _display.SS_SIZE_KEYS
                     and str(v) in _display.SS_FAMILIES}
            if fonts:
                design["ss_fonts"] = fonts
            else:
                design.pop("ss_fonts", None)
        else:
            design.pop("ss_fonts", None)
        if isinstance(design.get("ss_hidden"), dict):
            hid = {k: True for k, v in design["ss_hidden"].items()
                   if k in _display.SS_GROUPS and v}
            if hid:
                design["ss_hidden"] = hid
            else:
                design.pop("ss_hidden", None)
        else:
            design.pop("ss_hidden", None)
        # P524: the FREE per-element text sizes (px, 8..200) — junk dropped
        if isinstance(design.get("ss_sizes"), dict):
            sizes = {}
            for k in _display.SS_SIZE_KEYS:
                try:
                    sizes[k] = max(8, min(200, int(design["ss_sizes"].get(k))))
                except (TypeError, ValueError):
                    continue
            if sizes:
                design["ss_sizes"] = sizes
            else:
                design.pop("ss_sizes", None)
        else:
            design.pop("ss_sizes", None)
        for k in [k for k in design if k.startswith("ss_")
                  and k not in ("ss_layout", "ss_colors", "ss_boxes", "ss_bg",
                                "ss_sizes", "ss_custom", "ss_fonts", "ss_hidden")]:
            design.pop(k, None)
        return design

    async def save_design(self, design: dict) -> None:
        import json as _json
        mac = str(design.get("mac", ""))
        if not mac:
            raise ValueError("the design has no mac")
        # P555: the size cap — an unbounded design dict is a storage/compile
        # DoS from the ws
        if len(_json.dumps(design)) > 512 * 1024:
            raise ValueError("the design is too large (512 KB max)")
        # P542: the ONE expanding page — the legacy multi-page designs
        # merge here, the studio can only ever save one page
        _normalize_single_page(design)
        pages = design.get("pages")
        if not isinstance(pages, list):
            raise ValueError("the design has no pages list")
        if len(pages) > 6:
            raise ValueError("max 6 dashboard pages (the panel's menu is 3x2)")
        # P555: the photo names become file paths and TOML keys — the strict
        # charset, the empty allowed (no photo)
        import re as _re
        for pg in pages:
            photo = str(pg.get("photo", "") or "")
            if photo and not _re.match(r"^[a-z0-9_]{1,32}$", photo):
                raise ValueError(f"the bad photo name {photo[:40]}")
        ss_bg = design.get("ss_bg")
        if isinstance(ss_bg, dict):
            photo = str(ss_bg.get("photo", "") or "")
            if photo and not _re.match(r"^[a-z0-9_]{1,32}$", photo):
                raise ValueError(f"the bad screensaver photo name {photo[:40]}")
        names = set()
        for pg in pages:
            if not isinstance(pg, dict):
                raise ValueError("a page is not an object")
            # P505: the name auto-generated from the title when absent —
            # the UI designs carry the titles (the user's words), the
            # internal name derives from them.
            if not isinstance(pg.get("name"), str) or not pg["name"]:
                title = str(pg.get("title", "")).strip().lower()
                slug = "".join(c if c.isalnum() or c == "_" else "_" for c in title)[:14]
                pg["name"] = slug or f"page_{len(names) + 1}"
            if pg["name"] in names:
                raise ValueError(f"the duplicate page name {pg['name']}")
            names.add(pg["name"])
            tiles = pg.get("tiles")
            if tiles is not None and not isinstance(tiles, list):
                raise ValueError(f"the page {pg['name']}: the tiles are not a list")
            for tl in (tiles or []):
                # P542: the entity_id may be EMPTY (the "+ Add card"
                # placeholder binds via the search later) — only a missing
                # key or a non-string is junk
                if not isinstance(tl, dict) or not isinstance(tl.get("entity_id", ""), str):
                    raise ValueError(f"the page {pg['name']}: a tile without an entity")

        # P522: the free screensaver — the layout, the colours, the boxes
        # and the background live on the design (they bake at Send).
        # P555: the clamp measurement (the kit copy, the font generation,
        # the .zi glyph measurement) is heavy — it runs in the executor.
        panel = None
        if getattr(self, "config", None) is not None:
            try:
                panel = self.config.panel_by_mac(mac)
            except Exception:
                panel = None
        design = await self.hass.async_add_executor_job(
            self._finish_design, design, panel)
        self.designs[mac] = design

        # P501: the lazy init — the async_start crash no longer orphans the
        # design store (the saves must always work)
        from homeassistant.helpers.storage import Store
        if self._design_store is None:
            self._design_store = Store(self.hass, 1, STORAGE_KEY + "_designs")

        async def _persist():
            await self._design_store.async_save({"designs": self.designs})
        self.hass.async_create_task(_persist())
        self.emit({"kind": "design_saved", "mac": mac})

    # -- the update channels (P407 carried: the probes + the cache-bust) --

    def update_channels(self) -> dict:
        """The update channels: the on-disk versions. The 'latest' probes
        are fetched by the status endpoint (the network, cache-busted)."""
        # P501: the engine lives OUTSIDE the component (N5): at
        # <config>/nspanel_core_engine — installed by the engine update
        # channel or the boot restore.
        engine_dir = os.path.join(self.hass.config.config_dir,
                                  "nspanel_core_engine")
        manifest = os.path.join(engine_dir, "manifest.json")
        engine_disk = ""
        try:
            with open(manifest) as f:
                engine_disk = str(json.load(f).get("version", ""))
        except OSError:
            pass
        return {
            "app": {"disk": self.hass.data.get(f"{DOMAIN}_version", "")},
            "engine": {"disk": engine_disk},
        }
        # (the 'latest' probes: the ws update_status fetches them with the
        # cache-bust — offline => the empty latest, the buttons hidden)

    # -- the actions -------------------------------------------------------

    def accept_panel(self, mac: str, name: str):
        mac = (mac or "").lower().strip()
        # P555: the identity becomes a FILENAME ({mac}.tft) and the MQTT
        # topic root — reject anything that could traverse or inject
        import re as _re
        if not _re.match(r"^[a-z0-9][a-z0-9:_-]{0,31}$", mac) or ".." in mac:
            raise ValueError("the panel identity has invalid characters")
        panel = self.config.panel_by_mac(mac)
        if panel is None:
            # P505: the accept CREATES the panel record — the discovered
            # entry when one exists, otherwise from the user's input
            # directly (the explicit action: the user typed the name).
            from .store import Panel
            entry = self.discovery.found.get(f"esphome:{mac}") or next(
                (e for e in self.discovery.found.values()
                 if e["node"].lower() == mac), None)
            hostname = (entry["node"] if entry else mac)
            if not _re.match(r"^[a-z0-9][a-z0-9._-]{0,63}$", hostname) or ".." in hostname:
                hostname = _re.sub(r"[^a-z0-9._-]+", "_", hostname)[:63] or "panel"
            used = [r.id for r in self.config.rooms]
            self.config.next_id = max(used + [self.config.next_id]) + 1
            panel = Panel(
                mac=mac,
                name=(name or (entry["node"] if entry else mac))[:64],
                hostname=hostname,
                family=entry.get("family", "nspanel_core") if entry else "nspanel_core",
                version=entry.get("version", "") if entry else "",
                accepted=True,
            )
            self.config.panels.append(panel)
        else:
            panel.accepted = True
            if name:
                panel.name = name
        # N1: the accepted panel leaves the discovery forever
        self.discovery.found = {
            k: v for k, v in self.discovery.found.items()
            if not self.config.is_accepted_identity(v.get("node", ""))
        }
        self.hass.async_create_task(self.config_store.async_save())
        self.emit({"kind": "panels_changed"})
        # P513: the relay entities exist the moment a panel is accepted
        from . import mqtt as _mqtt_mod
        self.hass.async_create_task(_mqtt_mod.publish_panel_entities(self.hass, panel))
        return panel

    def deny_panel(self, mac: str) -> None:
        panel = self.config.panel_by_mac(mac)
        if panel:
            panel.denied = True
            from . import mqtt as _mqtt_mod
            self.hass.async_create_task(
                _mqtt_mod.publish_panel_entities(self.hass, panel, remove=True))
        for k in [k for k, v in self.discovery.found.items()
                  if v.get("node", "").lower() == mac.lower()]:
            self.discovery.found.pop(k, None)
        self.hass.async_create_task(self.config_store.async_save())
        self.emit({"kind": "panels_changed"})

    def delete_room(self, room_id: int) -> bool:
        """P502: the room delete — the panels unbind (the room_id -> 0),
        the config persists. The real removal, not a hide."""
        before = len(self.config.rooms)
        self.config.rooms = [r for r in self.config.rooms if r.id != room_id]
        if len(self.config.rooms) == before:
            return False
        for panel in self.config.panels:
            if panel.room_id == room_id:
                panel.room_id = 0
        self.hass.async_create_task(self.config_store.async_save())
        self.emit({"kind": "rooms_changed"})
        return True

    def delete_panel(self, mac: str) -> bool:
        """P502: the panel delete — the record is REMOVED (the deny only
        hid it; the user asked for the real control). P555: the retained
        relay-entity discovery payloads are cleaned up too (the stale
        entities lingered forever)."""
        mac = (mac or "").lower()
        before = len(self.config.panels)
        panel = self.config.panel_by_mac(mac)
        self.config.panels = [p for p in self.config.panels if p.mac != mac]
        if len(self.config.panels) == before:
            return False
        if panel is not None:
            from . import mqtt as _mqtt_mod
            self.hass.async_create_task(
                _mqtt_mod.publish_panel_entities(self.hass, panel, remove=True))
        # P555: the design and the delivery state go with the panel
        self.designs.pop(mac, None)
        self.display_service.forget(mac)
        self.hass.async_create_task(self.config_store.async_save())
        self.emit({"kind": "panels_changed"})
        return True

    def apply_panel_fields(self, mac: str, fields: dict) -> dict | None:
        """P501: the validated settings application (the explicit action).
        P507: the entity bindings are checked against the real hass states;
        the screensaver fields trigger the retained payload republish (the
        panels read it on every reconnect — N2: only on the explicit save)."""
        panel = self.config.panel_by_mac(mac)
        if panel is None:
            return None
        # the entity bindings: silently drop the ones that do not exist —
        # the applied list in the response is the user's feedback
        for key in ("r1_entity", "r2_entity", "button1_entity", "button2_entity"):
            val = fields.get(key)
            if isinstance(val, str) and val and self.hass.states.get(val) is None:
                fields = {k: v for k, v in fields.items() if k != key}
        applied = panel.apply_fields(fields)
        if applied:
            self.hass.async_create_task(self.config_store.async_save())
            if "room_sensor_entity" in applied:
                self._room_tracker_rebuild()
            self.emit({"kind": "panels_changed"})
            if any(k.startswith("ss_") or k == "show_weather" or
                   k == "clock_12h" for k in applied):
                self.hass.async_create_task(self.publish_screensaver(panel))
            if "clock_12h" in applied:
                self.hass.async_create_task(self.publish_clock())
            # P551: the button modes + the relay positions reach the panel
            # (the set_button_config push never existed — the studio's
            # detach never actually reached the firmware)
            if any(k in ("button1_mode", "button2_mode", "button1_entity",
                         "button2_entity", "relay1_pos", "relay2_pos")
                   for k in applied):
                self.hass.async_create_task(self.push_button_config(panel))
            for k in applied:
                if k in ("relay1_pos", "relay2_pos"):
                    n = 1 if k.startswith("relay1") else 2
                    pos = getattr(panel, k, "")
                    if pos in ("on", "off"):
                        self.hass.async_create_task(
                            self.set_relay(panel, n, pos == "on"))
            if any(k in ("relay1_is_light", "relay2_is_light", "model", "name") for k in applied):
                from . import mqtt as _mqtt_mod
                self.hass.async_create_task(_mqtt_mod.publish_panel_entities(self.hass, panel))
            if any(k.startswith(("r1_", "r2_", "button")) for k in applied):
                self.hass.async_create_task(self.display_service.refresh_listeners())
        return panel

    async def publish_screensaver(self, panel) -> None:
        """P507: the retained screensaver payload + the mode — the wire
        contract from screensaver_parse.cpp (the flags, the overrides, the
        timeout as the string; 0 = never sleep). P522: the mode is mapped
        to the firmware's two real values — 'clock'/'photo'/'blank' meant
        nothing to it, so blank never disabled the screensaver. P524: the
        clock/date fonts ride the design's FREE sizes as ABSOLUTE font ids
        (the deterministic plan the compile enumerated) — the firmware
        accepts the numeric id directly."""
        from homeassistant.components import mqtt as mqtt_mod
        from . import display as _display
        host = panel.hostname or panel.mac
        # P606b: the room temp source — the bound HA sensor's LIVE state
        # (the panel's internal NTC reads the panel's own heat: ~33 °C in a
        # ~21 °C room — "temperatures are hardcoded... they don't show the
        # reality"). Empty binding = the panel's probe (the old behavior).
        room_src = str(getattr(panel, "room_sensor_entity", "") or "")
        room_val = panel.room_override
        if room_src:
            st = self.hass.states.get(room_src)
            try:
                num = float(str(st.state)) if st and st.state not in (
                    "unknown", "unavailable", "") else None
            except (TypeError, ValueError):
                num = None
            room_val = (f"{num:.1f}°" if num is not None else "")
        wire_mode = _display.mode_wire(panel.screensaver_mode)
        design = self.designs.get(panel.mac) or {}
        sizes = _display.ss_sizes(design) if design.get("ss_sizes") else None
        if sizes:
            _extra, ids = _display.ss_font_plan(
                sizes, bool(panel.clock_bold), bool(panel.date_bold),
                design.get("ss_fonts") if isinstance(design.get("ss_fonts"), dict) else None)
            clock_font, date_font = str(ids["clock"]), str(ids["date"])
        else:
            clock_font, date_font = panel.clock_size, panel.date_size
        payload = json.dumps({
            "clock": {"color": panel.clock_color, "font": clock_font,
                      "weight": "bold" if panel.clock_bold else "normal",
                      "hidden": "true" if panel.clock_hidden else "false",
                      "twelve_hour": panel.clock_12h},
            "date": {"color": panel.date_color, "font": date_font,
                     "weight": "bold" if panel.date_bold else "normal",
                     "hidden": "true" if panel.date_hidden else "false"},
            "weather": {
                "outside_temp": panel.ss_outside_temp and panel.show_weather,
                "room_temp": panel.ss_room_temp,
                "forecast": panel.ss_forecast and panel.show_weather,
                "wind": panel.ss_wind and panel.show_weather,
                "rain": panel.ss_rain and panel.show_weather,
                "sunrise_sunset": panel.ss_sunrise_sunset and panel.show_weather,
                "outside_temp_override": panel.outside_override,
                "room_temp_override": room_val,
            },
            "activation_timeout": str(panel.ss_timeout),
        })
        await mqtt_mod.async_publish(self.hass, f"nspanel/{host}/screensaver", payload, 1, True)
        await mqtt_mod.async_publish(self.hass, f"nspanel/{host}/screensaver_mode",
                                     wire_mode, 1, True)
        self.emit({"kind": "log", "ident": panel.mac,
                   "line": "the screensaver config pushed (mode " + wire_mode + ")"})

    async def send_to_panel(self, mac: str) -> dict:
        """P505: the Studio's Send — the explicit action."""
        return await self.display_service.async_send_to_panel(mac)

    def add_room(self, name: str) -> dict:
        from .store import Room
        # P506: the id recomputed — the persisted next_id reset across the
        # boots created the DUPLICATE ids (the two rooms with the id 10:
        # the delete removed both / neither, unpredictably)
        used = [r.id for r in self.config.rooms]
        self.config.next_id = max(used + [self.config.next_id]) + 1
        room = Room(id=self.config.next_id, name=name)
        self.config.rooms.append(room)
        self.hass.async_create_task(self.config_store.async_save())
        self.emit({"kind": "rooms_changed"})
        return room.to_dict()
