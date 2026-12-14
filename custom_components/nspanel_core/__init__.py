"""NSPanel Core — the rewrite from zero (P500).

THE WHOLE INTEGRATION IS THIS FILE + the app/ package:

- the UI = a panel_custom web component INSIDE Home Assistant (HA hands it
  the live hass object — zero auth, zero tokens, zero own servers);
- the data = HA's own websocket API (callWS + the subscriptions);
- the MQTT = HA's mqtt integration (the broker from HA's config);
- the store migrates once from the old app (.storage/nspanel_core_config).

The ledger non-negotiables live in rewrite/BLUEPRINT.md. Every one of them
is enforced by a test in tests/test_p5xx_rewrite.py.
"""
from __future__ import annotations

import json
import logging
import os

from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config) -> bool:
    return True


async def async_setup_entry(hass: HomeAssistant, entry) -> bool:
    hass.data.setdefault(DOMAIN, {})

    from .app.hub import NSPanelCoreApp
    from .app.panel import async_register_panel
    from .app.panel_protocol import async_register_protocol
    from .app.ws import async_setup_ws

    app = NSPanelCoreApp(hass)
    hass.data[DOMAIN]["app"] = app
    # P554: the version lives in ONE place — the manifest (HA's canonical);
    # every release bumps the manifest only
    import json as _json
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "manifest.json"), encoding="utf-8") as _mf:
        _manifest = _json.load(_mf)
        hass.data[f"{DOMAIN}_version"] = _manifest.get("version", "?")
    # P601: the config entry's title follows the manifest's name — the old
    # branding ("NSPanel Cockpit") in the existing entries is corrected at
    # every boot
    if entry.title != _manifest.get("name"):
        hass.config_entries.async_update_entry(entry, title=_manifest["name"])

    await async_setup_ws(hass)
    await async_register_panel(hass)
    await async_register_protocol(hass)
    entry.async_on_unload(entry.add_update_listener(_reload))
    hass.async_create_task(app.async_start())
    _LOGGER.info("NSPanel Core started (the rewrite, v%s)", "1.0.0")
    return True


async def _reload(hass: HomeAssistant, entry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry) -> bool:
    app = hass.data.get(DOMAIN, {}).get("app")
    if app:
        app.stop()
    hass.data.pop(DOMAIN, None)
    try:
        await hass.async_remove_frontend_panel("nspanel-core")
    except Exception:  # noqa: BLE001 — already gone
        pass
    return True
