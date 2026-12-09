"""NSPanel Core — the cockpit panel registration.

THE EXACT Home Climate pattern (the proven registration on the user's HA):
the static path, the no-store JS route (the cache-poisoning guard), the
hashed cache key on the module URL, and panel_custom.async_register_panel
for the sidebar entry.
"""
from __future__ import annotations

import hashlib
import json
import logging
import pathlib

from aiohttp import web
from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

_PANEL_REGISTERED = "nspanel_cockpit_panel_registered"
_STATIC_REGISTERED = "nspanel_cockpit_static_registered"

WWW_DIR = pathlib.Path(__file__).parent / "www"
PANEL_JS = "cockpit.js"
PANEL_STATIC_URL = "/nspanel_cockpit_static"
PANEL_URL_PATH = "nspanel-core"
PANEL_TITLE = "NSPanel Core"
PANEL_ICON = "mdi:monitor-dashboard"
PANEL_WEBCOMPONENT = "nspanel-core-app"


async def async_register_panel(hass: HomeAssistant) -> None:
    """Serve the frontend assets and add NSPanel Core to the sidebar."""
    if hass.data.get(_PANEL_REGISTERED):
        return

    if not WWW_DIR.is_dir():
        _LOGGER.error("The cockpit www directory is missing")
        return

    if not hass.data.get(_STATIC_REGISTERED):
        async def _serve_panel_js(request):
            f = WWW_DIR / PANEL_JS
            if not f.is_file():
                return web.Response(status=404)
            resp = web.FileResponse(f)
            resp.headers["Cache-Control"] = "no-store, must-revalidate"
            resp.headers["Pragma"] = "no-cache"
            return resp

        hass.http.app.router.add_get(f"{PANEL_STATIC_URL}/{PANEL_JS}", _serve_panel_js)
        await hass.http.async_register_static_paths([
            StaticPathConfig(PANEL_STATIC_URL, str(WWW_DIR), cache_headers=False)
        ])
        hass.data[_STATIC_REGISTERED] = True

    version = "1.0.0"
    manifest = pathlib.Path(__file__).parent.parent / "manifest.json"
    if manifest.is_file():
        try:
            text = await hass.async_add_executor_job(manifest.read_text)
            version = json.loads(text).get("version", version)
        except (OSError, json.JSONDecodeError):
            pass

    # the cache key changes whenever the panel code changes: hash the JS
    panel_file = WWW_DIR / PANEL_JS
    digest = ""
    if panel_file.is_file():
        data = await hass.async_add_executor_job(panel_file.read_bytes)
        digest = hashlib.sha256(data).hexdigest()[:10]
    module_url = f"{PANEL_STATIC_URL}/{PANEL_JS}?v={version}-{digest}"

    await panel_custom.async_register_panel(
        hass,
        webcomponent_name=PANEL_WEBCOMPONENT,
        frontend_url_path=PANEL_URL_PATH,
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        module_url=module_url,
        embed_iframe=False,
        require_admin=False,
        config={"domain": "nspanel_cockpit"},
    )
    hass.data[_PANEL_REGISTERED] = True
    _LOGGER.info("Registered the sidebar panel at /%s", PANEL_URL_PATH)


async def async_unregister_panel(hass: HomeAssistant) -> None:
    if not hass.data.get(_PANEL_REGISTERED):
        return
    frontend.async_remove_panel(hass, PANEL_URL_PATH)
    hass.data[_PANEL_REGISTERED] = False