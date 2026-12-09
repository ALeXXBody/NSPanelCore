"""NSPanel Core — the discovery: the mDNS + the MQTT presence.

N1 (P412): an accepted panel NEVER re-appears in the discovery, and the
accept removes the entry. The filter is the device's OWN declared
project_name (the mDNS TXT record) — never a name guess.
"""
from __future__ import annotations

import logging

from homeassistant.core import callback

from ..const import MDNS_ESPHOME, NSPANEL_PROJECT_TOKENS

_LOGGER = logging.getLogger(__name__)


class Discovery:
    """The unprovisioned/foreign panels the app can accept."""

    def __init__(self, app) -> None:
        self.app = app
        self.found: dict[str, dict] = {}

    async def start(self) -> None:
        """The mDNS browser — the EXACT pattern the old app ran for months:
        async_get_instance + the sync ServiceBrowser in the executor."""
        try:
            from homeassistant.components.zeroconf import async_get_instance
            zc = await async_get_instance(self.app.hass)
        except Exception:  # noqa: BLE001 — zeroconf not available: no discovery
            _LOGGER.warning("NSPanel Core: zeroconf unavailable — the discovery "
                            "is off")
            return
        from zeroconf import ServiceBrowser

        app = self.app

        class _L:
            def add_service(self, zc_, type_, name):
                try:
                    info = zc_.get_service_info(type_, name, timeout=2000)
                except Exception:  # noqa: BLE001
                    info = None
                Discovery._on_mdns(app, name, info)

            def update_service(self, zc_, type_, name):
                self.add_service(zc_, type_, name)

        browser = await self.app.hass.async_add_executor_job(
            ServiceBrowser, zc, MDNS_ESPHOME, _L())
        self.app.unsubs.append(browser)
        _LOGGER.info("NSPanel Core discovery running on %s", MDNS_ESPHOME)

    @staticmethod
    def _on_mdns(app_obj, name: str, info) -> None:
        node = (name or "").split(".")[0]
        if not node:
            return
        # N1: an accepted panel NEVER re-appears
        if app_obj.config.is_accepted_identity(node):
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
        if self_entry := app_obj.discovery.found.get(key):
            self_entry.update(entry)
        else:
            app_obj.discovery.found[key] = entry
            app_obj.emit({"kind": "discovered", "panel": entry})
            _LOGGER.info("NSPanel Core: NSPanel discovered (%s, %s)", node, project)
