"""NSPanel Cockpit — the panel_custom registration + the static UI.

The cockpit runs INSIDE Home Assistant's frontend: HA loads cockpit.js
and hands the component the live hass object. Zero auth code — HA did it.
"""
from __future__ import annotations

import pathlib

from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

_STATIC_REGISTERED = f"{DOMAIN}_static_registered"
_PANEL_REGISTERED = f"{DOMAIN}_panel_registered"

WWW_DIR = pathlib.Path(__file__).parent / "www"


async def async_register_panel(hass: HomeAssistant) -> None:
    """Register the panel (the sidebar entry) + the static files."""
    if hass.data.get(_STATIC_REGISTERED):
        return
    await hass.http.async_register_static_paths([
        StaticPathConfig(
            f"/nspanel_cockpit_static", str(WWW_DIR), cache_headers=False)
    ])
    hass.data[_STATIC_REGISTERED] = True

    if hass.data.get(_PANEL_REGISTERED):
        return
    await hass.async_add_frontend_panel(
        "nspanel-cockpit",
        "NSPanel Core",
        frontend_url_path="nspanel-cockpit",
        module_url=f"/nspanel_cockpit_static/cockpit.js",
        require_admin=False,
        icon="mdi:monitor-dashboard",
    )
    hass.data[_PANEL_REGISTERED] = True
    _LOGGER.info("Cockpit panel registered in the HA frontend")
