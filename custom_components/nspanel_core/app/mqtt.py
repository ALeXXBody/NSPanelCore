"""NSPanel Core — the MQTT layer: HA's mqtt integration only.

The app never holds broker credentials: the connection comes from HA's
own mqtt config. Subscriptions: the panels' status/log + the discovery
topics. Publishes: the panel commands (the explicit user actions only).
"""
from __future__ import annotations

import json
import logging

from homeassistant.components import mqtt
# P617 (audit C1): the broker-drop excepts below referenced this name for
# its whole life without ever importing it — on the exact path they guard
# the except clause itself raised NameError.
from homeassistant.exceptions import HomeAssistantError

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
        # P612b: ALL the panels publish the register to the SAME topic
        # (nspanel/mqttmanager/command) — the topic's ident is the fixed
        # "mqttmanager" string, never the panel's. The identity lives in
        # the payload (mac_origin / friendly_name); resolving by the topic
        # dropped EVERY register before its truth was read.
        # P612c: the mac FORMATS differ — the register's mac_origin carries
        # the colons and the uppercase ("E4:65:B8:49:A1:00"); the panels'
        # store mac is colonless lowercase ("e465b849a100"). Normalize
        # before the resolution (the colonful form matched nothing and the
        # register dropped again).
        mac_raw = str(data.get("mac_origin") or "")
        mac_norm = mac_raw.replace(":", "").replace("-", "").strip().lower()
        panel = app_obj.resolve_identity(
            mac_norm or
            str(data.get("friendly_name") or "") or ident)
        if panel is None or not panel.accepted:
            _LOGGER.info("NSPanel Core: the register_request from %s — not an "
                         "accepted panel, ignoring", ident)
            return
        # P611b: THE REGISTER CARRIES THE PANEL'S TRUTH — the firmware and
        # the display hashes ride it; the handler ignored them entirely
        # (the only md5 update lived in the status path, which never
        # carries md5 fields — the panel's display hash in the Studio was
        # STALE FOREVER: the monitored Send's recorded c4b82498 never
        # reached the state, the panel kept reporting the old 407b781c)
        if data.get("md5_firmware"):
            panel.fw_md5 = str(data["md5_firmware"])
        if data.get("md5_tft_file"):
            panel.tft_md5 = str(data["md5_tft_file"])
        if data.get("version"):
            panel.version = str(data["version"])
        if data.get("address"):
            panel.ip = str(data["address"])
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

    async def _on_status_report(msg):
        """P506: nspanel/<hostname>/status_report — TWO wire formats, both
        accepted (the old manager's contract, restored for a smooth
        transition from the legacy panels):
        - JSON (the firmware >= 0.2.x): state/version/md5_firmware/ip.
        - PROTOBUF (the legacy firmware <= 0.3.x): parsed with the
          panel_pb codec — the rssi/temperature/ip plus the md5 checksums
          the OTA decisions consume."""
        parts = msg.topic.split("/")
        if len(parts) < 3:
            return
        ident = parts[1]
        panel = app_obj.resolve_identity(ident)
        if panel is None:
            return
        data = None
        try:
            data = json.loads(msg.payload)
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            state = str(data.get("state", ""))
            panel.online = state != "offline"
            panel.version = str(data.get("version", panel.version))
            if data.get("md5_firmware"):
                panel.fw_md5 = str(data["md5_firmware"])
            if data.get("ip"):
                panel.ip = str(data["ip"])
            app_obj.push_status(panel, data)
            # P559: the 0.99.0 SPECIAL state is a bridge, not a home — a
            # panel reporting the special's md5 moves to the normal build
            # UNCONDITIONALLY (the md5 contract: never version-hooked, so
            # 0.99.0 is never mistaken for newer). The other native panels
            # keep the auto_update gating.
            return
        # the legacy protobuf report
        try:
            from ..panel_pb import messages as pbw
            payload = msg.payload
            if isinstance(payload, str):
                payload = payload.encode("utf-8", "replace")
            preport = pbw.parse_nspanel_status_report(bytes(payload))
        except Exception:  # noqa: BLE001 — junk is dropped, the app never dies
            _LOGGER.debug("Ignoring unparsable status report from %s", ident)
            return
        updaters = {"updating_tft", "updating_fw", "updating_fs"}
        pb_state = str(preport.get("updater_state", ""))
        panel.online = pb_state not in updaters
        ip = str(preport.get("ip_address") or "").strip()
        if ip and panel.ip != ip:
            panel.ip = ip
        if preport.get("md5_firmware"):
            panel.fw_md5 = str(preport["md5_firmware"])
        if preport.get("md5_tft_gui") or preport.get("md5_tft_file"):
            panel.tft_md5 = str(preport.get("md5_tft_gui") or preport.get("md5_tft_file"))
        report = {"state": pb_state if pb_state in updaters else "",
                  "progress": preport.get("update_progress", 0),
                  "rssi": preport.get("rssi"),
                  "temperature": preport.get("temperature"),
                  "ip": ip,
                  "warnings": preport.get("warnings", [])}
        app_obj.push_status(panel, report)
        # P564: NO pushes — the panels SELF-UPDATE by polling the
        # checksum endpoints (both the native and the Manager-firmware
        # firmware lines poll and flash on their own)

    async def _on_log(msg):
        parts = msg.topic.split("/")
        if len(parts) < 3:
            return
        app_obj.push_log(parts[1], str(msg.payload))

    # P506: the REAL firmware topic (protocol.h topic_status_report):
    # nspanel/<hostname>/status_report — the "/status" filter never matched
    # (the panels never came online, the mirroring/the touch were dead).
    unsub_status = unsub_log = unsub_cmd = None
    try:
        unsub_status = await mqtt.async_subscribe(
            hass, "nspanel/+/status_report", _on_status_report, 0)
        unsub_log = await mqtt.async_subscribe(
            hass, "nspanel/+/log", _on_log, 0)
        unsub_cmd = await mqtt.async_subscribe(
            hass, "nspanel/+/command", _on_command, 0)
    except HomeAssistantError as _err:  # noqa: BLE001 — the broker dropped mid-boot
        _LOGGER.warning("NSPanel Core: the broker dropped during the panel "
                        "subscriptions — the panel flows wait for the next "
                        "restart: %s", _err)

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

    unsub_touch = None
    try:
        unsub_touch = await mqtt.async_subscribe(
            hass, "nspanel/+/touch", _on_touch, 0)
    except HomeAssistantError as _err:  # noqa: BLE001 — the broker dropped mid-boot
        _LOGGER.warning("NSPanel Core: the touch subscription failed: %s", _err)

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
        # P566: the wider toggleable set — the user's input_boolean et al
        if domain in ("light", "switch", "fan", "input_boolean", "siren",
                      "humidifier", "water_heater", "valve", "remote"):
            service = "toggle"
        elif domain in ("scene", "script"):
            service = "turn_on"
        elif domain == "input_button":
            service = "press"
        elif domain == "media_player":
            service = "toggle"
        elif domain == "lock":
            st2 = hass.states.get(entity_id)
            service = "unlock" if st2 and st2.state == "locked" else "lock"
        elif domain == "vacuum":
            service = "toggle"
        elif domain == "cover":
            st = hass.states.get(entity_id)
            service = "close_cover" if st and st.state == "open" else "open_cover"
        else:
            return
        hass.async_create_task(hass.services.async_call(
            domain, service, {"entity_id": entity_id}, blocking=False))

    unsub_button = None
    try:
        unsub_button = await mqtt.async_subscribe(hass, "nspanel/+/button", _on_button, 0)
        # P513: the relay entities (the 0.4.4 manager's function) at the boot
        await async_publish_discovery_all(hass, app_obj)
    except HomeAssistantError as _err:  # noqa: BLE001 — the broker dropped mid-boot
        _LOGGER.warning("NSPanel Core: the broker dropped during the setup — "
                        "the panel flows wait for the next restart: %s", _err)
    app_obj.unsubs.extend([u for u in (unsub_status, unsub_log, unsub_cmd, unsub_touch, unsub_button) if u])


async def publish_panel_entities(hass, panel, remove: bool = False) -> None:
    """P513: the panel's relays as real Home Assistant entities — the SAME
    function the 0.4.4 manager performed with its switch/light platforms
    (the verified source: every accepted panel, the per-panel
    "register relay as" flag choosing switch or light). Done as the MQTT
    discovery (retained): the entity's command goes straight out on the
    firmware's rN_cmd, the state comes back on rN_state. The DETACHED
    button leaves the relay fully controllable through this entity."""
    if not panel.accepted or panel.denied:
        return
    host = panel.hostname or panel.mac
    device = {
        "identifiers": [f"nspanel_core_{host}"],
        "name": panel.name,
        "manufacturer": "Sonoff",
        "model": f"NSPanel ({panel.model.upper()})" if panel.model in ("eu", "us") else "NSPanel",
    }
    # P564: the unique_id MUST match the 0.4.4 manager's (the topic-safe
    # mac, the colons stripped) — a different unique_id orphaned the old
    # entities and broke every automation pointing at them on update
    def _topic_safe(value: str) -> str:
        import re as _re
        s = (value or "").strip().lower().replace(":", "").replace("-", "")
        s = _re.sub(r"[^a-z0-9_]", "_", s)
        s = _re.sub(r"_+", "_", s).strip("_")
        return s
    safe_mac = _topic_safe(panel.mac)
    for n in (1, 2):
        domain = "light" if getattr(panel, f"relay{n}_is_light", False) else "switch"
        config = {
            "name": f"Relay {n}",
            "unique_id": f"nspanel_core_{safe_mac}_relay{n}",
            "command_topic": f"nspanel/{host}/r{n}_cmd",
            "state_topic": f"nspanel/{host}/r{n}_state",
            "payload_on": "1",
            "payload_off": "0",
            "device": device,
        }
        payload = "" if remove else json.dumps(config)
        await mqtt.async_publish(
            hass, f"homeassistant/{domain}/nspanel_core_{host}_relay{n}/config",
            payload, 0, True)


async def async_publish_discovery_all(hass, app_obj) -> None:
    """P513: the entities for every accepted panel (the boot)."""
    for p in app_obj.config.panels:
        await publish_panel_entities(hass, p)


async def async_send_raw(hass, topic: str, payload: str) -> None:
    await mqtt.async_publish(hass, topic, payload, 0, False)


async def async_send_command(hass, panel, command: str) -> None:
    """An explicit user action — the only path that publishes to a panel.
    P558: the topic = nspanel/<hostname VERBATIM>/command — the same
    contract the panels subscribe with (the mac topic missed every panel
    whose mac differs from its hostname: the firmware-update and reboot
    buttons did nothing for them)."""
    hostname = getattr(panel, "hostname", "") or panel.mac
    topic = f"nspanel/{hostname}/command"
    payload = command if command.startswith("{") else json.dumps(
        {"command": command})
    await mqtt.async_publish(hass, topic, payload, 0, False)
    _LOGGER.info("NSPanel Core: %s -> %s", command, topic)
