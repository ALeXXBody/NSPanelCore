"""NSPanel Cockpit — the cockpit hub: the state, the events, the actions.

One object the websocket layer talks to. The UI never touches the
manager/internals — only this snapshot/subscription surface.
"""
from __future__ import annotations

import logging

from homeassistant.core import callback

from .const import DOMAIN
from .discovery import Discovery
from .store import CockpitConfig, CockpitStore

_LOGGER = logging.getLogger(__name__)


class Cockpit:
    def __init__(self, hass) -> None:
        self.hass = hass
        self.config = CockpitConfig()
        self.config_store = CockpitStore(hass, self.config)
        self.discovery = Discovery(self)
        self.unsubs: list = []
        self._subscribers: dict[int, callable] = {}
        self._event_seq = 0

    # -- the lifecycle ---------------------------------------------------

    async def async_start(self) -> None:
        await self.config_store.async_load()
        from .mqtt import async_subscribe_panels
        await async_subscribe_panels(self.hass, self)
        self.discovery.start()
        _LOGGER.info("Cockpit started: %s panels, %s rooms",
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
        }

    def subscribe_events(self, forward) -> callable:
        """The UI subscribes once; the pushes flow as the event messages."""
        self._event_seq += 1
        token = self._event_seq
        self._subscribers[token] = forward
        return lambda: self._subscribers.pop(token, None)

    def emit(self, data: dict) -> None:
        for fwd in list(self._subscribers.values()):
            try:
                fwd(data)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("the cockpit push failed")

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
        self.emit({"kind": "status", "mac": panel.mac, "data": data})

    def push_log(self, ident: str, line: str) -> None:
        self.emit({"kind": "log", "ident": ident, "line": line})

    # -- the actions -------------------------------------------------------

    def accept_panel(self, mac: str, name: str):
        mac = (mac or "").lower().strip()
        panel = self.config.panel_by_mac(mac)
        if panel is None:
            # the discovered entry: adopt it
            entry = self.discovery.found.get(f"esphome:{mac}") or next(
                (e for e in self.discovery.found.values()
                 if e["node"].lower() == mac), None)
            if entry is None:
                return None
            panel = self.config_store.config.__class__ and None
            from .store import Panel
            panel = Panel(
                mac=mac or entry["node"].lower(),
                name=name or entry["node"],
                hostname=entry["node"],
                family=entry.get("family", "esphome"),
                version=entry.get("version", ""),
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

    def add_room(self, name: str) -> dict:
        from .store import Room
        room = Room(id=self.config.next_id, name=name)
        self.config.next_id += 1
        self.config.rooms.append(room)
        self.hass.async_create_task(self.config_store.async_save())
        self.emit({"kind": "rooms_changed"})
        return room.to_dict()
