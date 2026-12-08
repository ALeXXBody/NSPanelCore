"""P397: the websocket API — the Home Climate architecture: the data and
the commands ride HA's own authenticated websocket (hass.callWS from the
frontend component). No HTTP auth layer, no cookies, no tokens."""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import manager as M  # noqa: E402
from nspanel_core import websocket_api as W  # noqa: E402
from nspanel_core.models import IntegrationConfig, PanelConfig  # noqa: E402

MAC = "e465b849a100"


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _hass_with_manager(version="0.3.1102"):
    hass = MagicMock()
    cfg = IntegrationConfig()
    panel = PanelConfig(id=7, mac=MAC, name="Dressing", accepted=True,
                        version=version, wifi_hostname="Dressing")
    cfg.panels.append(panel)
    # a PLAIN object: the MagicMock wraps the assigned async functions into
    # non-awaitable mocks — the bridge helper must stay awaitable
    manager = SimpleNamespace(config=cfg, panels=lambda: list(cfg.panels),
                              get_messages=lambda: [],
                              mark_messages_read=lambda: None)
    manager.topics = []

    async def _publish(topic, payload, retain=False):
        manager.topics.append((topic, payload))

    async def _pub_cmd(pnl, payload):
        await _publish(f"nspanel/{pnl.mac}/command", json.dumps(payload))

    manager._publish = _publish
    manager._publish_panel_command = _pub_cmd
    hass.data = {M.DOMAIN: {"e": manager}}
    return hass, manager, panel


class _Conn:
    def __init__(self):
        self.results = []
        self.errors = []

    def send_result(self, msg_id, result):
        self.results.append((msg_id, result))

    def send_error(self, msg_id, code, message):
        self.errors.append((msg_id, code, message))


def test_ws_get_panels_returns_the_family():
    hass, manager, panel = _hass_with_manager()
    conn = _Conn()
    _run(W.ws_get_panels.__wrapped__(hass, conn, {"id": 1}))
    assert not conn.errors, conn.errors
    panels = conn.results[0][1]["panels"]
    assert panels[0]["firmware_family"] == "nspanel_manager"
    assert panels[0]["name"] == "Dressing"


def test_ws_send_command_routes_through_the_bridge():
    hass, manager, panel = _hass_with_manager()
    conn = _Conn()
    _run(W.ws_send_command.__wrapped__(hass, conn, {"id": 2, "mac": MAC,
                                        "command": "firmware_update_force"}))
    assert not conn.errors, conn.errors
    # the bridge: the payload went to the MAC topic (the NSPanel Manager
    # family listens there)
    topics = [t for t, _ in manager.topics]
    assert f"nspanel/{MAC}/command" in topics, topics
    payloads = [json.loads(p) for _, p in manager.topics]
    assert {"command": "firmware_update"} in payloads


def test_ws_send_command_rejects_the_unknown_panel():
    hass, manager, panel = _hass_with_manager()
    conn = _Conn()
    _run(W.ws_send_command.__wrapped__(hass, conn, {"id": 3, "mac": "deadbeef",
                                        "command": "firmware_update"}))
    assert conn.errors and conn.errors[0][1] == "unknown_panel"


def test_ws_migrate_tasmota_publishes_the_bridge():
    hass, manager, panel = _hass_with_manager()
    manager.config.settings.manager_address = "192.168.50.20"
    manager.config.settings.manager_port = 8123
    conn = _Conn()
    _run(W.ws_migrate_tasmota.__wrapped__(hass, conn, {"id": 4, "topic": "tasmota_dressing"}))
    assert not conn.errors, conn.errors
    topics = [t for t, _ in manager.topics]
    assert "cmnd/tasmota_dressing/OtaUrl" in topics
    assert "cmnd/tasmota_dressing/Upgrade" in topics
