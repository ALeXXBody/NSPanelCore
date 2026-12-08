"""P401 (the user: "why is STOMP needed?!?" / "HCC doesnt have a STOMP
Server"): the STOMP server is RETIRED. The UI's live data rides HA's OWN
transport — the event bus (nspanel_core_ui) for pushes, the
nspanel_core/get_topic websocket command for the retained delivery, and
nspanel_core/publish for the UI's sends. HA IS the transport."""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import manager as M  # noqa: E402
from nspanel_core import ui_bus as UB  # noqa: E402
from nspanel_core import websocket_api as W  # noqa: E402


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_no_stomp_server_file():
    assert not (REPO / "custom_components" / "nspanel_core" / "stomp_server.py").exists()
    assert not (REPO / "custom_components" / "ui" / "static" / "stomp.min-1.7.0.js").exists()


def test_no_stomp_views_registered():
    src = (REPO / "custom_components" / "nspanel_core" / "dashboard.py").read_text()
    assert "StompView" not in src
    assert "nspanel_core/ws" not in src
    assert "WebappIndexView" not in src  # the webapp went with it (the consent)


def test_ui_bus_fires_the_event_and_keeps_the_value():
    fired = []
    hass = MagicMock()
    hass.bus = MagicMock()
    hass.bus.async_fire = lambda et, data: fired.append((et, data))
    bus = UB.UIBus(hass)
    bus.update_topic("nspanel/aabb/status", json.dumps({"state": "online"}))
    assert fired and fired[0][0] == UB.EVENT_UI_UPDATE
    assert fired[0][1]["topic"] == "nspanel/aabb/status"
    assert bus.topics["nspanel/aabb/status"] == json.dumps({"state": "online"})


def test_ui_bus_mirror_mqtt_decodes_bytes():
    bus = UB.UIBus(None)
    bus.mirror_mqtt("nspanel/x/log", b'{"level": "INFO"}')
    assert bus.topics["nspanel/x/log"] == '{"level": "INFO"}'


def test_ui_send_routes_through_the_bridge():
    seen = []
    bus = UB.UIBus(None)
    bus.attach_global_callback(lambda frame: seen.append(frame))
    bus.ui_send("nspanel/aabb/command", "reboot")
    assert seen == [{"destination": "nspanel/aabb/command", "body": "reboot"}]


def test_ws_get_topic_returns_the_retained_value():
    bus = UB.UIBus(None)
    bus.update_topic("nspanel/aabb/status", '{"state": "online"}')
    manager = SimpleNamespace(ui_bus=bus)
    hass = MagicMock()
    hass.data = {M.DOMAIN: {"e": manager}}

    class _Conn:
        def __init__(self):
            self.results = []
            self.errors = []

        def send_result(self, msg_id, result):
            self.results.append((msg_id, result))

        def send_error(self, msg_id, code, message):
            self.errors.append((msg_id, code, message))

    conn = _Conn()
    _run(W.ws_get_topic.__wrapped__(hass, conn, {"id": 1, "topic": "nspanel/aabb/status"}))
    assert not conn.errors
    assert conn.results[0][1]["message"] == '{"state": "online"}'


def test_ws_publish_routes_the_command_bridge():
    seen = []
    manager = SimpleNamespace(
        _on_ui_send=lambda frame: seen.append(frame))
    hass = MagicMock()
    hass.data = {M.DOMAIN: {"e": manager}}

    class _Conn:
        def __init__(self):
            self.results = []

        def send_result(self, msg_id, result):
            self.results.append((msg_id, result))

        def send_error(self, msg_id, code, message):
            self.errors = (msg_id, code, message)

    conn = _Conn()
    _run(W.ws_publish.__wrapped__(hass, conn, {"id": 2, "topic": "nspanel/aabb/command",
                                   "message": "reboot"}))
    assert seen == [{"destination": "nspanel/aabb/command", "body": "reboot"}]


def test_the_ui_send_command_bridge_is_unchanged():
    """The rename must not change the bridge's contract: a bare word
    becomes {"command": ...}; the manager-family maps gui_update."""
    src = (REPO / "custom_components" / "nspanel_core" / "manager.py").read_text()
    assert '"gui_update": "tft_update"' in src
    assert 'firmware_update_force": "firmware_update"' in src
