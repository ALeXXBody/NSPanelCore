"""P600b: THE 12H/24H CLOCK — the switch's whole chain, tested."""
import asyncio, json
import pytest


@pytest.mark.asyncio
async def test_publish_clock_24h_hides_the_ampm(tmp_path, monkeypatch):
    """The 24H (the default): the ampm string is EMPTY — the firmware hides
    the element."""
    from custom_components.nspanel_core.app import display
    now = display.dt_util_now() if hasattr(display, "dt_util_now") else None
    import datetime
    now = datetime.datetime(2026, 12, 14, 15, 30)
    time_s, date_s, ampm_s = display.clock_payloads(now)
    assert ampm_s == ""  # the empty slot: the firmware hides the element


def test_publish_clock_12h_sends_the_ampm():
    """The 12H chosen: the publish substitutes the actual AM/PM."""
    from custom_components.nspanel_core.app import hub as hub_mod

    captured = {}

    class FakePanel:
        mac = "aabb"; hostname = "aabb"; name = "Panel"
        clock_12h = True

    class FakeConfig:
        panels = [FakePanel()]

    class FakeHass:
        services = type("S", (), {"async_call": staticmethod(
            lambda *a, **k: captured.setdefault("service", a))()})() \
            if False else None
        data = {}

        @staticmethod
        async def async_create_task(coro):
            coro.close()

    class FakeHub:
        hass = FakeHass()
        config = FakeConfig()
        emit = staticmethod(lambda *a, **k: None)

    hub = FakeHub()
    hub.publish_clock = hub_mod.NSPanelCoreApp.publish_clock.__get__(hub)

    import homeassistant.components.mqtt as mqtt_mod
    async def fake_publish(hass, topic, payload, *a, **k):
        captured[topic] = payload
    mqtt_mod.async_publish = fake_publish

    import homeassistant.util.dt as dt_util
    orig = dt_util.now
    import datetime
    dt_util.now = lambda *a, **k: datetime.datetime(
        2026, 12, 14, 15, 30, tzinfo=datetime.timezone.utc)
    try:
        asyncio.run(hub.publish_clock())
    finally:
        dt_util.now = orig

    ampm = json.loads(captured["nspanel/status/ampm"]) if captured.get(
        "nspanel/status/ampm", "").startswith("{") else captured.get(
        "nspanel/status/ampm")
    assert ampm == "PM"  # 15:30 → PM
    time_s = captured["nspanel/status/time"]
    assert "15:30" in time_s or "03:30" in time_s
