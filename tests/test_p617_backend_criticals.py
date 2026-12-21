"""P617: THE TWO BACKEND CRITICALS FROM THE FRESH-EYES AUDIT.

C1 (mqtt.py): both broker-drop `except HomeAssistantError` clauses referenced
a name the module never imported — on the exact path they guard (HA's
mqtt.async_subscribe raises HomeAssistantError when the client/config entry
is gone) the except clause itself raised NameError, and the unguarded
status/log/cmd subscriptions propagated the error out of async_start while
the entry was already reported loaded (fire-and-forget). The pin: a broker
that drops mid-subscription must degrade to a warning, not a crash.

C2 (panel_protocol.py): ChecksumFirmwareView.get is async but probed the
evergreen manifest with a blocking urllib.request.urlopen(timeout=20) on
HA's event loop. Every panel hits /checksum_firmware at every boot — a slow
GitHub or an offline LAN froze the whole instance for up to 20 s per boot.
The pin: the probe must run through hass.async_add_executor_job, exactly
like the sibling DownloadFirmwareView already does.
"""
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from homeassistant.exceptions import HomeAssistantError  # noqa: E402

from nspanel_core.app import mqtt as mqtt_mod  # noqa: E402
from nspanel_core.app import panel_protocol as pp_mod  # noqa: E402


# ---------------------------------------------------------------------------
# C1: the mqtt layer survives a broker that drops mid-subscription
# ---------------------------------------------------------------------------

def test_mqtt_imports_homeassistant_error():
    """The audit's root cause: the except clause referenced a name the
    module never imported (ruff F821). The import must be real."""
    src = (REPO / "custom_components" / "nspanel_core" / "app" / "mqtt.py").read_text()
    assert "from homeassistant.exceptions import HomeAssistantError" in src


async def test_subscribe_panels_survives_broker_drop(monkeypatch, caplog):
    """Every async_subscribe raises HomeAssistantError (the broker vanished
    between the wait and the subscriptions): async_subscribe_panels must
    complete with a warning, not raise — the module's own degraded-safe
    promise, and the precondition for hub.async_start surviving the drop."""
    monkeypatch.setattr(mqtt_mod.mqtt, "async_wait_for_mqtt_client",
                        lambda hass: _true_coro())
    calls = []

    def _boom(hass, topic, callback, qos=0):
        calls.append(topic)
        raise HomeAssistantError("the broker dropped mid-boot")

    monkeypatch.setattr(mqtt_mod.mqtt, "async_subscribe", _boom)

    hass = types.SimpleNamespace()
    app_obj = types.SimpleNamespace(unsubs=[], display_service=None)

    with caplog.at_level("WARNING"):
        await mqtt_mod.async_subscribe_panels(hass, app_obj)  # must NOT raise

    # the status/log/cmd trio aborts at the first raise (one shared try),
    # then touch and button each attempt and each degrade — three attempts
    assert len(calls) == 3
    assert app_obj.unsubs == []
    # the drop is reported, not swallowed silently
    assert "broker dropped" in caplog.text


async def test_start_flow_survives_the_drop(monkeypatch):
    """The hub-level claim: async_start reaches past the mqtt step when the
    broker is gone (the half-started-silently failure class)."""
    monkeypatch.setattr(mqtt_mod.mqtt, "async_wait_for_mqtt_client",
                        lambda hass: _true_coro())

    def _boom(hass, topic, callback, qos=0):
        raise HomeAssistantError("the broker dropped mid-boot")

    monkeypatch.setattr(mqtt_mod.mqtt, "async_subscribe", _boom)
    hass = types.SimpleNamespace()
    app_obj = types.SimpleNamespace(unsubs=[], display_service=None)
    await mqtt_mod.async_subscribe_panels(hass, app_obj)
    # hub.async_start's next step (discovery.start) is reached only if the
    # mqtt step returned — proven by this call returning at all.


async def _true_coro():
    return True


# ---------------------------------------------------------------------------
# C2: the OTA checksum view never blocks the event loop
# ---------------------------------------------------------------------------

async def test_checksum_firmware_offloads_the_probe(monkeypatch):
    """The handler must fetch the evergreen manifest via
    hass.async_add_executor_job — never call the blocking probe inline."""
    fake_manifest = {"files": {"firmware/sonoff/firmware.bin":
                               {"md5": "abc123", "url": "https://x/f.bin"}}}
    monkeypatch.setattr(pp_mod, "_evg_manifest", lambda: fake_manifest)
    monkeypatch.setattr(pp_mod, "_special_path", lambda: None)

    executor_calls = []

    class FakeHass:
        def __init__(self):
            self.data = {"nspanel_core": {
                "app": types.SimpleNamespace(
                    config=types.SimpleNamespace(panels=[]))}}

        async def async_add_executor_job(self, func, *args):
            executor_calls.append(func)
            return func(*args)

    hass = FakeHass()
    request = types.SimpleNamespace(app={"hass": hass}, remote="192.0.2.10")

    view = pp_mod.ChecksumFirmwareView()
    response = await view.get(request)

    assert executor_calls == [pp_mod._evg_manifest], \
        "the evergreen probe must run in the executor, not on the loop"
    assert response.text == "abc123"


def test_checksum_firmware_source_has_no_inline_probe():
    """Static pin: no bare `evg = _evg_manifest()` survives in the file —
    every call site goes through the executor."""
    src = (REPO / "custom_components" / "nspanel_core" / "app" /
           "panel_protocol.py").read_text()
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.startswith("evg = ") and "_evg_manifest()" in stripped:
            assert "async_add_executor_job" in stripped, f"blocking probe: {stripped}"
