"""NSPanel Core — the app hub: the state, the events, the actions.

One object the websocket layer talks to. The UI never touches the
manager/internals — only this snapshot/subscription surface.
"""
from __future__ import annotations

import json
import logging
import os

from homeassistant.core import callback

from ..const import DOMAIN
from .discovery import Discovery
from .store import AppConfig, AppStore, STORAGE_KEY

_LOGGER = logging.getLogger(__name__)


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
        from .mqtt import async_subscribe_panels
        await async_subscribe_panels(self.hass, self)
        await self.discovery.start()
        # P507: the relay bindings + the design mirrors live from the boot —
        # not only after a send or a settings change
        self.display_service._start_state_listener()
        _LOGGER.info("NSPanel Core started: %s panels, %s rooms",
                     len(self.config.panels), len(self.config.rooms))

    def stop(self) -> None:
        for unsub in self.unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass

    # -- the snapshot + the events (the websocket surface) ---------------

    def snapshot(self) -> dict:
        return {
            "panels": [p.to_dict() for p in self.config.panels],
            "discovered": list(self.discovery.found.values()),
            "rooms": [r.to_dict() for r in self.config.rooms],
            "app_version": self.hass.data.get(f"{DOMAIN}_version", ""),
            "events": list(getattr(self, "events", [])),
        }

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
        return self.designs.get(mac, {"mac": mac, "pages": [], "tiles_note": "the tiles live in the pages"})

    def save_design(self, design: dict) -> None:
        mac = str(design.get("mac", ""))
        if not mac:
            raise ValueError("the design has no mac")
        pages = design.get("pages")
        if not isinstance(pages, list):
            raise ValueError("the design has no pages list")
        if len(pages) > 6:
            raise ValueError("max 6 dashboard pages (the panel's menu is 3x2)")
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
                if not isinstance(tl, dict) or not tl.get("entity_id"):
                    raise ValueError(f"the page {pg['name']}: a tile without an entity")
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
        panel = self.config.panel_by_mac(mac)
        if panel is None:
            # P505: the accept CREATES the panel record — the discovered
            # entry when one exists, otherwise from the user's input
            # directly (the explicit action: the user typed the name).
            from .store import Panel
            entry = self.discovery.found.get(f"esphome:{mac}") or next(
                (e for e in self.discovery.found.values()
                 if e["node"].lower() == mac), None)
            used = [r.id for r in self.config.rooms]
            self.config.next_id = max(used + [self.config.next_id]) + 1
            panel = Panel(
                mac=mac,
                name=name or (entry["node"] if entry else mac),
                hostname=entry["node"] if entry else mac,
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
        hid it; the user asked for the real control)."""
        mac = (mac or "").lower()
        before = len(self.config.panels)
        self.config.panels = [p for p in self.config.panels if p.mac != mac]
        if len(self.config.panels) == before:
            return False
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
            self.emit({"kind": "panels_changed"})
            if any(k.startswith("ss_") or k == "show_weather" for k in applied):
                self.hass.async_create_task(self.publish_screensaver(panel))
            if any(k in ("relay1_is_light", "relay2_is_light", "model", "name") for k in applied):
                from . import mqtt as _mqtt_mod
                self.hass.async_create_task(_mqtt_mod.publish_panel_entities(self.hass, panel))
            if any(k.startswith(("r1_", "r2_", "button")) for k in applied):
                self.hass.async_create_task(self.display_service.refresh_listeners())
        return panel

    async def publish_screensaver(self, panel) -> None:
        """P507: the retained screensaver payload + the mode — the wire
        contract from screensaver_parse.cpp (the flags, the overrides, the
        timeout as the string; 0 = never sleep)."""
        from homeassistant.components import mqtt as mqtt_mod
        host = panel.hostname or panel.mac
        payload = json.dumps({
            "clock": {"color": panel.clock_color, "font": panel.clock_size,
                      "weight": "bold" if panel.clock_bold else "normal",
                      "hidden": "true" if panel.clock_hidden else "false"},
            "date": {"color": panel.date_color, "font": panel.date_size,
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
                "room_temp_override": panel.room_override,
            },
            "activation_timeout": str(panel.ss_timeout),
        })
        await mqtt_mod.async_publish(self.hass, f"nspanel/{host}/screensaver", payload, 1, True)
        await mqtt_mod.async_publish(self.hass, f"nspanel/{host}/screensaver_mode",
                                     panel.screensaver_mode, 1, True)
        self.emit({"kind": "log", "ident": panel.mac,
                   "line": "the screensaver config pushed (mode " + panel.screensaver_mode + ")"})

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
