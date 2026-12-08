"""P397: the websocket API for the NSPanel Core — the Home Climate
architecture (the user's own app, the user's order: "SEE WHAT THAT APP IS
DOING AND YOURS DOES NOT").

The panel data and the commands ride HA's OWN authenticated websocket:
the frontend component (inside HA) calls hass.callWS({type: ...}) — HA
authenticates every call and hands us the live connection. No HTTP views,
no session cookies, no tokens, no auth layer — HA does the auth."""
from __future__ import annotations

import json
import logging

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def _manager(hass: HomeAssistant):
    return hass.data.get(DOMAIN, {}).get(
        next(iter(hass.data.get(DOMAIN, {})), ""))


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/get_panels",
})
@websocket_api.async_response
async def ws_get_panels(hass, connection, msg):
    """The panel list: the cards' data (the family, the state, the version)."""
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    panels = []
    for panel in manager.panels():
        if panel.denied:
            continue
        panels.append({
            "id": panel.id,
            "mac": panel.mac,
            "name": panel.name,
            "accepted": panel.accepted,
            "version": panel.version,
            "firmware_family": panel.firmware_family,
            "ip_address": panel.ip_address,
            "online": panel.online,
        })
    connection.send_result(msg["id"], {"panels": panels})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/get_messages",
})
@websocket_api.async_response
async def ws_get_messages(hass, connection, msg):
    """The inbox messages (the migration milestones, the alerts)."""
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    messages = [{"id": m.id, "title": m.title, "message": m.message,
                 "read": m.read} for m in manager.get_messages()]
    manager.mark_messages_read()
    connection.send_result(msg["id"], {"messages": messages})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/send_command",
    vol.Required("mac"): str,
    vol.Required("command"): str,
})
@websocket_api.async_response
async def ws_send_command(hass, connection, msg):
    """A panel command (the firmware update, the TFT, the reboot) — through
    the topic bridge (the NSPanel Manager family listens on the MAC topic)."""
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    panel = next((p for p in manager.panels()
                  if p.mac == msg["mac"] or p.wifi_hostname == msg["mac"]), None)
    if panel is None or not panel.accepted:
        connection.send_error(msg["id"], "unknown_panel", "panel not found/accepted")
        return
    command_map = {"gui_update": "tft_update", "firmware_update_force": "firmware_update"}
    command = command_map.get(msg["command"], msg["command"])
    await manager._publish_panel_command(panel, {"command": command})
    connection.send_result(msg["id"], {"ok": True, "command": command})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/migrate_tasmota",
    vol.Required("topic"): str,
})
@websocket_api.async_response
async def ws_migrate_tasmota(hass, connection, msg):
    """The Tasmota migration: the OtaUrl/Upgrade publishes (the same logic
    as the HTTP action, now on the authenticated WS channel)."""
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    topic = (msg["topic"] or "").strip()
    import re as _re
    if not topic or not _re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", topic):
        connection.send_error(msg["id"], "bad_topic", "bad topic")
        return
    base = f"http://{manager.config.settings.manager_address}:{manager.config.settings.manager_port}"
    await manager._publish(f"cmnd/{topic}/OtaUrl", f"{base}/download_special_firmware")
    await manager._publish(f"cmnd/{topic}/Upgrade", "1")
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/get_topic",
    vol.Required("topic"): str,
})
@websocket_api.async_response
async def ws_get_topic(hass, connection, msg):
    """The retained-delivery command: the last value of a UI topic
    (P401 — the STOMP server is retired; the frontend fetches the last
    value through this command and then rides the event bus)."""
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    topic = msg["topic"]
    value = getattr(getattr(manager, "ui_bus", None), "topics", {}).get(topic)
    connection.send_result(msg["id"], {"topic": topic, "message": value})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/publish",
    vol.Required("topic"): str,
    vol.Required("message"): str,
})
@websocket_api.async_response
async def ws_publish(hass, connection, msg):
    """A UI send — routes through the same command bridge the STOMP SEND
    fed (P401: nspanel/<panel>/command -> MQTT, everything else ignored)."""
    manager = _manager(hass)
    if manager is None:
        connection.send_error(msg["id"], "not_loaded", "NSPanel Core not started")
        return
    bridge = getattr(manager, "_on_ui_send", None)
    if bridge is None:
        connection.send_error(msg["id"], "not_loaded", "the command bridge is not ready")
        return
    bridge({"destination": msg["topic"], "body": msg["message"]})
    connection.send_result(msg["id"], {"ok": True})


async def async_setup_ws(hass: HomeAssistant) -> None:
    """Register the websocket commands (the manager start calls this).

    P401 (the test instance caught it): the registration function is
    ``async_register_command`` — ``async_register`` does not exist in
    current HA, so the P397 registration silently degraded everywhere."""
    for handler in (ws_get_panels, ws_get_messages, ws_send_command,
                    ws_migrate_tasmota, ws_get_topic, ws_publish):
        websocket_api.async_register_command(hass, handler)
    _LOGGER.info("NSPanel Core websocket API registered")
