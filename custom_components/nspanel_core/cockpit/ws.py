"""NSPanel Cockpit — HA's websocket API: ALL the data lives here.

The cockpit UI calls hass.callWS({type: "cockpit/..."}). HA authenticates
every call. The live status pushes ride hass.connection.subscribe.
"""
from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def _cockpit(hass: HomeAssistant):
    return hass.data.get(DOMAIN, {}).get("cockpit")


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/get_state",
})
@callback
def ws_get_state(hass, connection, msg):
    """One call, one snapshot: the panels, the rooms, the version."""
    cockpit = _cockpit(hass)
    if cockpit is None:
        connection.send_error(msg["id"], "not_loaded", "Cockpit not started")
        return
    connection.send_result(msg["id"], cockpit.snapshot())


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/subscribe",
})
@callback
def ws_subscribe(hass, connection, msg):
    """The live pushes: the panel status changes + the discovery events.
    HA owns the connection; the unsub is registered on the connection."""
    cockpit = _cockpit(hass)
    if cockpit is None:
        connection.send_error(msg["id"], "not_loaded", "Cockpit not started")
        return

    def _forward(event_data: dict) -> None:
        connection.send_message(websocket_api.event_message(
            msg["id"], event_data))

    connection.subscriptions[msg["id"]] = cockpit.subscribe_events(_forward)
    connection.send_result(msg["id"])


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/send_command",
    vol.Required("mac"): str,
    vol.Required("command"): str,
})
async def ws_send_command(hass, connection, msg):
    """An EXPLICIT user action (N2: nothing auto-triggers this path)."""
    from .mqtt import async_send_command
    cockpit = _cockpit(hass)
    if cockpit is None:
        connection.send_error(msg["id"], "not_loaded", "Cockpit not started")
        return
    panel = cockpit.config.panel_by_mac(msg["mac"])
    if panel is None or not panel.accepted:
        connection.send_error(msg["id"], "unknown_panel", "panel not accepted")
        return
    await async_send_command(hass, panel.mac, msg["command"])
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/accept_panel",
    vol.Required("mac"): str,
    vol.Optional("name"): str,
})
async def ws_accept_panel(hass, connection, msg):
    """Accept a discovered panel (N1: the discovery then drops it)."""
    cockpit = _cockpit(hass)
    if cockpit is None:
        connection.send_error(msg["id"], "not_loaded", "Cockpit not started")
        return
    panel = cockpit.accept_panel(msg["mac"], str(msg.get("name", "")).strip())
    if panel is None:
        connection.send_error(msg["id"], "unknown", "no such discovered panel")
        return
    connection.send_result(msg["id"], {"ok": True, "panel": panel.to_dict()})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/deny_panel",
    vol.Required("mac"): str,
})
async def ws_deny_panel(hass, connection, msg):
    cockpit = _cockpit(hass)
    if cockpit is None:
        connection.send_error(msg["id"], "not_loaded", "Cockpit not started")
        return
    cockpit.deny_panel(msg["mac"])
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/set_panel",
    vol.Required("mac"): str,
    vol.Required("fields"): dict,
})
async def ws_set_panel(hass, connection, msg):
    """The per-panel settings (the name, the room, auto_update...)."""
    cockpit = _cockpit(hass)
    if cockpit is None:
        connection.send_error(msg["id"], "not_loaded", "Cockpit not started")
        return
    panel = cockpit.config.panel_by_mac(msg["mac"])
    if panel is None:
        connection.send_error(msg["id"], "unknown", "no such panel")
        return
    allowed = {"name", "room_id", "auto_update"}
    for k, v in msg["fields"].items():
        if k in allowed:
            setattr(panel, k, v)
    await cockpit.config_store.async_save()
    connection.send_result(msg["id"], {"ok": True, "panel": panel.to_dict()})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/add_room",
    vol.Required("name"): str,
})
async def ws_add_room(hass, connection, msg):
    """The room add — a REAL websocket command (the old app 405'd it)."""
    cockpit = _cockpit(hass)
    if cockpit is None:
        connection.send_error(msg["id"], "not_loaded", "Cockpit not started")
        return
    name = str(msg["name"]).strip()
    if not name or len(name) > 64:
        connection.send_error(msg["id"], "bad_name", "the room name is empty or too long")
        return
    room = cockpit.add_room(name)
    connection.send_result(msg["id"], {"ok": True, "room": room.to_dict()})


HANDLERS = (ws_get_state, ws_subscribe, ws_send_command, ws_accept_panel,
            ws_deny_panel, ws_set_panel, ws_add_room)


async def async_setup_ws(hass: HomeAssistant) -> None:
    for handler in HANDLERS:
        websocket_api.async_register_command(hass, handler)
    _LOGGER.info("Cockpit websocket API registered (%s commands)", len(HANDLERS))
