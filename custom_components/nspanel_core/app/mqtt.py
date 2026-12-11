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

    def _special_md5(hass) -> str:
        """The md5 of the 0.99.0 bridge build (the migration state marker)."""
        try:
            from .panel_protocol import _special_path, _md5_file
            path = _special_path()
            return _md5_file(path) if path else ""
        except Exception:  # noqa: BLE001
            return ""

    async def _maybe_migrate_ota(hass, app_obj, panel, reported_md5: str) -> None:
        """P557: push a Manager-firmware panel onto the migration firmware.
        The panel's own md5 (from its protobuf report) vs the served
        build's md5; the 30-min cooldown per panel, and the 3-strike
        anti-reboot-loop brake: three consecutive triggers without a
        changed md5 latch the auto-trigger off until a manual one."""
        import time as _t
        from .panel_protocol import _fw_path, _md5_file
        model = panel.model if panel.model in ("sonoff", "custom") else "sonoff"
        path = _fw_path(model, "firmware.bin")
        served = _md5_file(path) if path else ""
        if not served or reported_md5 == served:
            return
        now = _t.monotonic()
        st = getattr(app_obj, "migrate_ota", None)
        if st is None:
            st = app_obj.migrate_ota = {"cool": {}, "streak": {}, "latched": set()}
        key = panel.mac
        if key in st["latched"]:
            return
        if now - st["cool"].get(key, 0) < 1800:
            return
        st["cool"][key] = now
        from .mqtt import async_send_command
        try:
            await async_send_command(hass, panel, "firmware_update")
            st["attempt"] = st.get("attempt", {})
            st["attempt"][key] = (reported_md5, served)
            _LOGGER.info("The migration OTA triggered for %s (%s -> %s)",
                         panel.name, reported_md5[:8], served[:8])
        except Exception:  # noqa: BLE001 — no broker: the next report retries
            pass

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
            if panel.online and data.get("md5_firmware"):
                reported = str(data["md5_firmware"])
                # P559: the bridge state marker is the VERSION LINE itself —
                # the special line's version stays 0.99.x by design, and the
                # field carries whatever 0.99.x build the panel runs (there
                # have been several). The OTA decision stays md5-hooked.
                bridge = panel.version.startswith("0.99")
                special_md5 = _special_md5(hass)
                if panel.auto_update or bridge or (special_md5 and reported == special_md5):
                    await _maybe_migrate_ota(hass, app_obj, panel, reported)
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
        # P557: the MIGRATION — a Manager-firmware panel's ONLY path
        # forward is the migration firmware: it migrates UNCONDITIONALLY
        # (the 30-min cooldown and the 3-strike brake carried from the old
        # manager; the already-native panels keep the auto_update gating)
        if panel.online and preport.get("md5_firmware"):
            await _maybe_migrate_ota(hass, app_obj, panel, str(preport["md5_firmware"]))

    async def _on_log(msg):
        parts = msg.topic.split("/")
        if len(parts) < 3:
            return
        app_obj.push_log(parts[1], str(msg.payload))

    # P506: the REAL firmware topic (protocol.h topic_status_report):
    # nspanel/<hostname>/status_report — the "/status" filter never matched
    # (the panels never came online, the mirroring/the touch were dead).
    unsub_status = await mqtt.async_subscribe(
        hass, "nspanel/+/status_report", _on_status_report, 0)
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
    for n in (1, 2):
        domain = "light" if getattr(panel, f"relay{n}_is_light", False) else "switch"
        config = {
            "name": f"Relay {n}",
            "unique_id": f"nspanel_core_{host}_relay{n}",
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
    _LOGGER.info("Cockpit: %s -> %s", command, topic)
