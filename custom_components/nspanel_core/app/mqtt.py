"""NSPanel Core — the MQTT layer: HA's mqtt integration only.

The app never holds broker credentials: the connection comes from HA's
own mqtt config. Subscriptions: the panels' status/log + the discovery
topics. Publishes: the panel commands (the explicit user actions only).
"""
from __future__ import annotations

import json
import logging

from homeassistant.components import mqtt

from ..const import TOPIC_PANEL_COMMAND, TOPIC_PANEL_STATUS, TOPIC_PANEL_LOG

_LOGGER = logging.getLogger(__name__)


async def async_subscribe_panels(hass, app_obj) -> None:
    """The degraded-safe: without a configured broker the app still runs
    (the panels' flows wait for the broker — the P393 lesson carried)."""
    if not await mqtt.async_wait_for_mqtt_client(hass):
        _LOGGER.warning("NSPanel Core: no MQTT broker — the panels' flows wait "
                        "until one is configured")
        return
    """The status/log subscriptions for every accepted panel mac + the
    wildcard topics for the discovery. Unsubscribes are held on the app object."""

    async def _on_command(msg):
        """nspanel/<ident>/command — the register_request protocol: the
        panel asks; the app replies the register_accept with the
        address+port (the manager-family bridge, carried from the ledger).
        The COMMANDS from the app go out via async_send_command only
        (N2: nothing auto-triggers)."""
        parts = msg.topic.split("/")
        if len(parts) < 3 or parts[2] != "command":
            return
        try:
            data = json.loads(msg.payload)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict) or data.get("command") != "register_request":
            return
        ident = parts[1]
        panel = app_obj.resolve_identity(ident)
        if panel is None or not panel.accepted:
            _LOGGER.info("NSPanel Core: the register_request from %s — not an "
                         "accepted panel, ignoring", ident)
            return
        # P504 audit B3: the address the panel re-points to MUST be the HA
        # instance's URL — the old "core:8000" placeholder pointed the
        # panels at a dead address (they could never fetch the config or
        # the firmware).
        address = ""
        try:
            address = app_obj.hass.config.internal_url or \
                      app_obj.hass.config.external_url or ""
        except Exception:  # noqa: BLE001
            pass
        if address:
            from urllib.parse import urlparse
            parsed = urlparse(address)
            address = parsed.hostname or ""
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        else:
            address, port = "", 0
        reply = json.dumps({"command": "register_accept",
                            "address": address, "port": port})
        await mqtt.async_publish(hass, msg.topic, reply, 0, False)
        _LOGGER.info("NSPanel Core: the register_accept sent to %s", ident)

    async def _on_status(msg):
        # nspanel/<mac or hostname>/status — find the panel, update the
        # state, push to the websocket subscribers (the app UI)
        parts = msg.topic.split("/")
        if len(parts) < 3:
            return
        ident = parts[1]
        panel = app_obj.resolve_identity(ident)
        if panel is None:
            return
        try:
            data = json.loads(msg.payload)
        except (ValueError, TypeError):
            return
        # P504 audit B1/B2: the OFFLINE state (the LWT/status offline must
        # flip the panel off — the panels never went offline in the first
        # audit) and the IP store (the OTA identification needs it — the
        # missing ip served the WRONG binary to the Core panels).
        state = str(data.get("state", ""))
        panel.online = state != "offline"
        panel.version = str(data.get("version", panel.version))
        if data.get("md5_firmware"):
            panel.fw_md5 = str(data["md5_firmware"])
        if data.get("ip"):
            panel.ip = str(data["ip"])
        app_obj.push_status(panel, data)

    async def _on_log(msg):
        parts = msg.topic.split("/")
        if len(parts) < 3:
            return
        app_obj.push_log(parts[1], str(msg.payload))

    # P506: the REAL firmware topic (protocol.h topic_status_report):
    # nspanel/<hostname>/status_report — the "/status" filter never matched
    # (the panels never came online, the mirroring/the touch were dead).
    unsub_status = await mqtt.async_subscribe(
        hass, "nspanel/+/status_report", _on_status, 0)
    unsub_log = await mqtt.async_subscribe(
        hass, "nspanel/+/log", _on_log, 0)
    unsub_cmd = await mqtt.async_subscribe(
        hass, "nspanel/+/command", _on_command, 0)

    async def _on_touch(msg):
        """The panel's touch: {"page":N,"component":N,"event":N} ->
        the display service's routing."""
        parts = msg.topic.split("/")
        if len(parts) < 3:
            return
        panel = app_obj.resolve_identity(parts[1])
        if panel is None:
            return
        try:
            data = json.loads(msg.payload)
        except (ValueError, TypeError):
            return
        display_service = app_obj.display_service
        if display_service:
            display_service.on_touch(panel.mac, data.get("page", -1),
                                     data.get("component", -1),
                                     data.get("event", -1))

    unsub_touch = await mqtt.async_subscribe(
        hass, "nspanel/+/touch", _on_touch, 0)

    async def _on_button(msg):
        """P507: the physical button event {"button":N,"event":"press"} —
        the DETACHED buttons toggle the bound entity (the firmware's
        FOLLOW buttons actuate their relay locally)."""
        parts = msg.topic.split("/")
        if len(parts) < 3:
            return
        panel = app_obj.resolve_identity(parts[1])
        if panel is None:
            return
        try:
            data = json.loads(msg.payload)
        except (ValueError, TypeError):
            return
        n = data.get("button")
        if data.get("event") != "press" or n not in (1, 2):
            return
        if getattr(panel, f"button{n}_mode", "follow") != "detached":
            return  # FOLLOW: the panel handles it locally
        entity_id = getattr(panel, f"button{n}_entity", "")
        if not entity_id:
            return
        domain = entity_id.split(".")[0]
        # P511: the press = TOGGLE (the 0.4.4 semantics)
        if domain in ("light", "switch", "fan"):
            service = "toggle"
        elif domain in ("scene", "script"):
            service = "turn_on"
        elif domain == "input_button":
            service = "press"
        elif domain == "cover":
            st = hass.states.get(entity_id)
            service = "close_cover" if st and st.state == "open" else "open_cover"
        else:
            return
        hass.async_create_task(hass.services.async_call(
            domain, service, {"entity_id": entity_id}, blocking=False))

    async def _on_relay_state(msg):
        """P507: the panel's relay state "1"/"0" -> the bound HA entity
        (the hardware switched while HA looked away)."""
        parts = msg.topic.split("/")
        if len(parts) < 3:
            return
        ident = parts[1]
        m = parts[2]  # r1_state | r2_state
        if m not in ("r1_state", "r2_state"):
            return
        relay_no = 1 if m == "r1_state" else 2
        panel = app_obj.resolve_identity(ident)
        if panel is None:
            return
        entity_id = getattr(panel, f"r{relay_no}_entity", "")
        if not entity_id:
            return
        st = hass.states.get(entity_id)
        if st is None:
            return
        want = "on" if str(msg.payload).strip() == "1" else "off"
        if st.state == want:
            return  # in sync — no loop
        domain = entity_id.split(".")[0]
        service = "turn_on" if want == "on" else "turn_off"
        hass.async_create_task(hass.services.async_call(
            domain, service, {"entity_id": entity_id}, blocking=False))

    unsub_button = await mqtt.async_subscribe(hass, "nspanel/+/button", _on_button, 0)
    unsub_r1 = await mqtt.async_subscribe(hass, "nspanel/+/r1_state", _on_relay_state, 0)
    unsub_r2 = await mqtt.async_subscribe(hass, "nspanel/+/r2_state", _on_relay_state, 0)
    app_obj.unsubs.extend([unsub_button, unsub_r1, unsub_r2])
    app_obj.unsubs.extend([unsub_status, unsub_log, unsub_cmd, unsub_touch])


async def async_send_raw(hass, topic: str, payload: str) -> None:
    await mqtt.async_publish(hass, topic, payload, 0, False)


async def async_send_command(hass, mac: str, command: str) -> None:
    """An explicit user action — the only path that publishes to a panel."""
    topic = TOPIC_PANEL_COMMAND.format(mac=mac)
    payload = command if command.startswith("{") else json.dumps(
        {"command": command})
    await mqtt.async_publish(hass, topic, payload, 0, False)
    _LOGGER.info("Cockpit: %s -> %s", command, topic)
