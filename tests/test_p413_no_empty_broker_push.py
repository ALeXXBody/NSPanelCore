"""P413 (the user: 'WHAT IS DRESSING PANEL DOING ACCEPTED IN THE .200???
WHO AUTHORISED THIS?!?!?!' — the .200 test instance had an EMPTY broker
host and the accept pushed an EMPTY mqtt_server to a REAL panel, wiping
its MQTT settings: the panel dropped offline). THE HARD GUARD: the broker
push REFUSES when the broker host is not configured — no panel ever gets
a wiped MQTT config again."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import dashboard as D  # noqa: E402


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_the_push_refuses_an_empty_broker_host():
    """No broker host -> 409, and NOTHING is sent to the panel."""
    mgr = MagicMock()
    mgr.config.settings = SimpleNamespace(panel_broker_host="", panel_broker_port=1883,
                                          panel_broker_user="", panel_broker_pass="")
    def _exec(fn, *a):
        # the real executor semantics, inline: run now, return the future
        fut = asyncio.get_event_loop().create_future()
        fut.set_result(fn(*a))
        return fut

    mgr.hass = MagicMock()
    mgr.hass.async_add_executor_job = _exec
    sent = []

    class _Resp:
        def __init__(self):
            self.status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"ok"

    with patch("urllib.request.urlopen", side_effect=lambda req, timeout: sent.append(req) or _Resp()):
        resp = _run(D._push_broker_to_panel(mgr, "http://192.168.50.28", "DressingRoom"))
    assert resp.status == 409
    assert sent == [], "the empty config must never reach the panel"


def test_the_push_proceeds_with_a_configured_broker():
    mgr = MagicMock()
    mgr.config.settings = SimpleNamespace(panel_broker_host="192.168.50.20",
                                          panel_broker_port=1883,
                                          panel_broker_user="u", panel_broker_pass="p")
    def _exec(fn, *a):
        # the real executor semantics, inline: run now, return the future
        fut = asyncio.get_event_loop().create_future()
        fut.set_result(fn(*a))
        return fut

    mgr.hass = MagicMock()
    mgr.hass.async_add_executor_job = _exec
    sent = []

    class _Resp:
        def __init__(self):
            self.status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"ok"

    with patch("urllib.request.urlopen", side_effect=lambda req, timeout: sent.append(req) or _Resp()):
        resp = _run(D._push_broker_to_panel(mgr, "http://192.168.50.28", "DressingRoom"))
    assert resp.status == 200
    assert len(sent) == 1
    body = sent[0].data
    assert b"192.168.50.20" in body
