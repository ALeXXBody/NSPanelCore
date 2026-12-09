"""NSPanel Cockpit — the discovery: the mDNS + the MQTT presence.

N1 (P412): an accepted panel NEVER re-appears in the discovery, and the
accept removes the entry. The filter is the device's OWN declared
project_name (the mDNS TXT record) — never a name guess.
"""
from __future__ import annotations

import logging

from homeassistant.core import callback

from .const import MDNS_ESPHOME, NSPANEL_PROJECT_TOKENS

_LOGGER = logging.getLogger(__name__)


class Discovery:
    """The unprovisioned/foreign panels the cockpit can accept."""

    def __init__(self, cockpit) -> None:
        self.cockpit = cockpit
        self.found: dict[str, dict] = {}

    def start(self) -> None:
        """The mDNS browser (the executor — zeroconf runs its own thread)."""
        from zeroconf import ServiceBrowser
        zc = self.cockpit.hass.data["zeroconf"]

        class _L:
            def add_service(self, zc_, type_, name):
                try:
                    info = zc_.get_service_info(type_, name, timeout=2000)
                except Exception:  # noqa: BLE001
                    info = None
                self._handle(name, info)

            def update_service(self, zc_, type_, name):
                self.add_service(zc_, type_, name)

            def _handle(self, name, info):
                Discovery._on_mdns(self.cockpit, name, info)

        self.cockpit.unsubs.append(
            ServiceBrowser(zc, MDNS_ESPHOME, _L()))
        _LOGGER.info("Cockpit discovery running on %s", MDNS_ESPHOME)

    @staticmethod
    def _on_mdns(cockpit, name: str, info) -> None:
        node = (name or "").split(".")[0]
        if not node:
            return
        # N1: an accepted panel NEVER re-appears
        if cockpit.config.is_accepted_identity(node):
            return
        # the device's OWN declared project (the mDNS TXT record)
        props = getattr(info, "properties", None) or {}
        project = str(props.get("project_name", "") or "").strip()
        pl = project.lower()
        if not any(tok in pl for tok in NSPANEL_PROJECT_TOKENS):
            return
        version = str(props.get("project_version", "") or "")
        key = f"esphome:{node}"
        entry = {
            "key": key,
            "node": node,
            "project": project,
            "version": version,
            "family": "esphome",
        }
        if self_entry := cockpit.discovery.found.get(key):
            self_entry.update(entry)
        else:
            cockpit.discovery.found[key] = entry
            cockpit.emit({"kind": "discovered", "panel": entry})
            _LOGGER.info("Cockpit: NSPanel discovered (%s, %s)", node, project)
