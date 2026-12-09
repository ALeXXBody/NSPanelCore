"""NSPanel Cockpit — the rewrite from zero (P500).

THE WHOLE INTEGRATION IS THIS FILE + the cockpit/ package:

- the UI = a panel_custom web component INSIDE Home Assistant (HA hands it
  the live hass object — zero auth, zero tokens, zero own servers);
- the data = HA's own websocket API (callWS + the subscriptions);
- the MQTT = HA's mqtt integration (the broker from HA's config);
- the store migrates once from the old app (.storage/nspanel_core_config).

The ledger non-negotiables live in rewrite/BLUEPRINT.md. Every one of them
is enforced by a test in tests/test_p5xx_rewrite.py.
"""
from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config) -> bool:
    return True


async def async_setup_entry(hass: HomeAssistant, entry) -> bool:
    hass.data.setdefault(DOMAIN, {})

    from .cockpit.hub import Cockpit
    from .cockpit.panel import async_register_panel
    from .cockpit.panel_protocol import async_register_protocol
    from .cockpit.ws import async_setup_ws

    cockpit = Cockpit(hass)
    hass.data[DOMAIN]["cockpit"] = cockpit
    hass.data[f"{DOMAIN}_version"] = "1.0.0"

    await async_setup_ws(hass)
    await async_register_panel(hass)
    await async_register_protocol(hass)
    entry.async_on_unload(entry.add_update_listener(_reload))
    hass.async_create_task(cockpit.async_start())
    _LOGGER.info("NSPanel Cockpit started (the rewrite, v%s)", "1.0.0")
    return True


async def _reload(hass: HomeAssistant, entry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry) -> bool:
    cockpit = hass.data.get(DOMAIN, {}).get("cockpit")
    if cockpit:
        cockpit.stop()
    hass.data.pop(DOMAIN, None)
    try:
        await hass.async_remove_frontend_panel("nspanel-cockpit")
    except Exception:  # noqa: BLE001 — already gone
        pass
    return True
