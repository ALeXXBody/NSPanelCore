"""NSPanel Core — HA's websocket API: ALL the data lives here.

The app UI calls hass.callWS({type: "nspanel_core/..."}). HA authenticates
every call. The live status pushes ride hass.connection.subscribe.
"""
from __future__ import annotations

import json
import logging

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from ..const import DOMAIN

_LOGGER = logging.getLogger(__name__)



def _admin(connection, msg) -> bool:
    """P555: the mutating handlers run for the admin users only — any
    logged-in user may READ (the household's dashboard) but not wipe the
    panels, the designs or flash firmware."""
    if getattr(getattr(connection, "user", None), "is_admin", False):
        return True
    connection.send_error(msg["id"], "unauthorized", "the admin account required")
    return False


def _app(hass: HomeAssistant):
    return hass.data.get(DOMAIN, {}).get("app")


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/get_state",
})
@callback
def ws_get_state(hass, connection, msg):
    """One call, one snapshot: the panels, the rooms, the version."""
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    connection.send_result(msg["id"], app_obj.snapshot())


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/subscribe",
})
@callback
def ws_subscribe(hass, connection, msg):
    """The live pushes: the panel status changes + the discovery events.
    HA owns the connection; the unsub is registered on the connection."""
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return

    def _forward(event_data: dict) -> None:
        connection.send_message(websocket_api.event_message(
            msg["id"], event_data))

    connection.subscriptions[msg["id"]] = app_obj.subscribe_events(_forward)
    connection.send_result(msg["id"])


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/send_command",
    vol.Required("mac"): str,
    vol.Required("command"): str,
})
@websocket_api.async_response
async def ws_send_command(hass, connection, msg):
    """An EXPLICIT user action (N2: nothing auto-triggers this path)."""
    from .mqtt import async_send_command
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    if not _admin(connection, msg):
        return
    panel = app_obj.config.panel_by_mac(msg["mac"])
    if panel is None or not panel.accepted:
        connection.send_error(msg["id"], "unknown_panel", "panel not accepted")
        return
    await async_send_command(hass, panel, msg["command"])
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/accept_panel",
    vol.Required("mac"): str,
    vol.Optional("name"): str,
})
@websocket_api.async_response
async def ws_accept_panel(hass, connection, msg):
    """Accept a discovered panel (N1: the discovery then drops it)."""
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    if not _admin(connection, msg):
        return
    panel = app_obj.accept_panel(msg["mac"], str(msg.get("name", "")).strip())
    if panel is None:
        connection.send_error(msg["id"], "unknown", "no such discovered panel")
        return
    connection.send_result(msg["id"], {"ok": True, "panel": panel.to_dict()})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/deny_panel",
    vol.Required("mac"): str,
})
@websocket_api.async_response
async def ws_deny_panel(hass, connection, msg):
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    if not _admin(connection, msg):
        return
    app_obj.deny_panel(msg["mac"])
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/set_panel",
    vol.Required("mac"): str,
    vol.Required("fields"): dict,
})
@websocket_api.async_response
async def ws_set_panel(hass, connection, msg):
    """P501: the per-panel settings — VALIDATED (the enums, the bounds).
    The unknown/invalid fields are silently skipped; the response lists
    what was applied."""
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    if not _admin(connection, msg):
        return
    panel = app_obj.apply_panel_fields(msg["mac"], msg["fields"])
    if panel is None:
        connection.send_error(msg["id"], "unknown", "no such panel")
        return
    connection.send_result(msg["id"], {"ok": True, "panel": panel.to_dict(),
                                       "applied": msg["fields"]})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/add_room",
    vol.Required("name"): str,
})
@websocket_api.async_response
async def ws_add_room(hass, connection, msg):
    """The room add — a REAL websocket command (the old app 405'd it)."""
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    if not _admin(connection, msg):
        return
    name = str(msg["name"]).strip()
    if not name or len(name) > 64:
        connection.send_error(msg["id"], "bad_name", "the room name is empty or too long")
        return
    room = app_obj.add_room(name)  # P501: already a dict (the hub returns to_dict)
    connection.send_result(msg["id"], {"ok": True, "room": room})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/get_panel_detail",
    vol.Required("mac"): str,
})
@callback
def ws_get_panel_detail(hass, connection, msg):
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    detail = app_obj.panel_detail(msg["mac"])
    if not detail:
        connection.send_error(msg["id"], "unknown", "no such panel")
        return
    connection.send_result(msg["id"], detail)


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/get_design",
    vol.Required("mac"): str,
})
@callback
def ws_get_design(hass, connection, msg):
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    connection.send_result(msg["id"], {"design": app_obj.get_design(msg["mac"])})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/save_design",
    vol.Required("design"): dict,
})
@websocket_api.async_response
async def ws_save_design(hass, connection, msg):
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    if not _admin(connection, msg):
        return
    try:
        await app_obj.save_design(msg["design"])
    except ValueError as err:
        connection.send_error(msg["id"], "bad_design", str(err))
        return
    except Exception as err:  # P527: the save errors surface to the user, not "unknown"
        _LOGGER.exception("save_design failed for %s", msg["design"].get("mac"))
        connection.send_error(msg["id"], "save_failed", str(err) or repr(err))
        return
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/delete_room",
    vol.Required("room_id"): int,
})
@websocket_api.async_response
async def ws_delete_room(hass, connection, msg):
    """P502: the room delete — the panels unbind."""
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    if not _admin(connection, msg):
        return
    ok = app_obj.delete_room(int(msg["room_id"]))
    if not ok:
        connection.send_error(msg["id"], "unknown", "no such room")
        return
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/delete_panel",
    vol.Required("mac"): str,
})
@websocket_api.async_response
async def ws_delete_panel(hass, connection, msg):
    """P502: the panel delete — the record is removed."""
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    if not _admin(connection, msg):
        return
    ok = app_obj.delete_panel(msg["mac"])
    if not ok:
        connection.send_error(msg["id"], "unknown", "no such panel")
        return
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/update_status",
})
@websocket_api.async_response
async def ws_update_status(hass, connection, msg):
    """The update channels: the on-disk versions + the published probes.
    P555: the fetches run in the executor — the blocking urlopen inside a
    callback stalled HA's event loop for up to 30s per call."""
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return

    def _probe():
        import time as _t
        import urllib.request
        channels = app_obj.update_channels()
        base = "https://github.com/ALeXXBody/NSPanelCore/releases/latest/download/"
        # P588: the engine's probe = the repo's own raw manifest (the
        # independent channel), the app's stays on the releases
        for name, asset in (("app", "app-manifest.json"),
                            ("engine", "../../main/engine/manifest.json")):
            try:
                _url = (f"{base}{asset}?v={int(_t.time())}"
                        if not asset.startswith("../") else
                        f"https://raw.githubusercontent.com/ALeXXBody/NSPanelCore/"
                        f"main/engine/manifest.json?v={int(_t.time())}")
                with urllib.request.urlopen(_url, timeout=15) as resp:
                    latest = str(json.loads(resp.read().decode()).get("version", ""))
                channels[name]["latest"] = latest
                channels[name]["update_available"] = latest != channels[name]["disk"]
            except Exception:  # noqa: BLE001 — offline: the buttons stay hidden
                channels[name]["latest"] = ""
                channels[name]["update_available"] = False
        return channels

    channels = await hass.async_add_executor_job(_probe)
    connection.send_result(msg["id"], channels)


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/studio_send",
    vol.Required("mac"): str,
})
@websocket_api.async_response
async def ws_studio_send(hass, connection, msg):
    """P505: the Studio's Send — the compile + the push (the explicit action)."""
    app_obj = _app(hass)
    if app_obj is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    if not _admin(connection, msg):
        return
    try:
        result = await app_obj.send_to_panel(msg["mac"])
    except Exception as err:  # noqa: BLE001 — P582: the REAL error to the
        # UI (the "Unknown error" hid every diagnosis for three releases)
        import traceback as _tb
        _LOGGER.exception("the studio_send failed for %s", msg["mac"])
        connection.send_error(msg["id"], "send_failed",
                              f"{err} | {_tb.format_exc()[-500:]}")
        return
    if result.get("ok"):
        connection.send_result(msg["id"], result)
    else:
        connection.send_error(msg["id"], "send_failed",
                              result.get("error", "unknown"))


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/update_engine",
})
@websocket_api.async_response
async def ws_update_engine(hass, connection, msg):
    """P504 audit B5: the engine update — the REAL handler (the button was
    dead). The download/validate/swap runs in the executor."""
    if not _admin(connection, msg):
        return
    from .updates import update_engine
    result = await hass.async_add_executor_job(update_engine, hass)
    if result.get("ok"):
        connection.send_result(msg["id"], result)
    else:
        connection.send_error(msg["id"], "engine_update_failed",
                              result.get("error", "unknown"))


HANDLERS = (ws_get_state, ws_subscribe, ws_send_command, ws_accept_panel,
            ws_deny_panel, ws_set_panel, ws_add_room, ws_update_engine,
            ws_get_panel_detail, ws_get_design, ws_save_design,
            ws_update_status, ws_delete_room, ws_delete_panel,
            ws_studio_send)


async def async_setup_ws(hass: HomeAssistant) -> None:
    for handler in HANDLERS:
        websocket_api.async_register_command(hass, handler)
    _LOGGER.info("NSPanel Core websocket API registered (%s commands)", len(HANDLERS))
