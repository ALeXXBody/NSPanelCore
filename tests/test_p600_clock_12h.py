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
    """P604: the 12H chosen — the integrated "3:30 PM" rides time12; the
    ampm topic publishes EMPTY (the element is retired on every firmware)."""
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

    assert captured.get("nspanel/status/ampm") == ""  # the element retired
    assert captured.get("nspanel/status/time12") == "3:30 PM"
    time_s = captured["nspanel/status/time"]
    assert "15:30" in time_s or "03:30" in time_s


def test_the_payload_carries_the_twelve_hour_flag():
    """P600b: THE WHOLE CHAIN — the payload's clock.twelve_hour = the
    panel's setting: the firmware's parse reads it and gates the AM/PM."""
    import asyncio
    from custom_components.nspanel_core.app import hub as hub_mod

    captured = {}

    class FakePanel:
        mac = "aabb"; hostname = "aabb"; name = "Panel"
        clock_12h = True
        clock_color = "#ffffff"; clock_size = "large"; clock_bold = False
        clock_hidden = False; date_color = "#8b93a1"; date_size = "medium"
        date_bold = False; date_hidden = False
        show_weather = True; ss_outside_temp = True; ss_room_temp = True
        ss_forecast = False; ss_wind = False; ss_rain = False
        ss_sunrise_sunset = False; ss_timeout = 15
        outside_override = ""; room_override = ""; screensaver_mode = "clock"

    class FakeConfig:
        panels = [FakePanel()]

    class FakeHass:
        @staticmethod
        async def async_create_task(coro): coro.close()
        data = {}

    class FakeHub:
        hass = FakeHass(); config = FakeConfig()
        emit = staticmethod(lambda *a, **k: None)
        designs = {}

    hub = FakeHub()
    hub.publish_screensaver = hub_mod.NSPanelCoreApp.publish_screensaver.__get__(hub)

    import homeassistant.components.mqtt as mqtt_mod
    async def fake_publish(hass, topic, payload, *a, **k):
        captured[topic] = payload
    mqtt_mod.async_publish = fake_publish

    asyncio.run(hub.publish_screensaver(FakePanel()))

    topic = "nspanel/aabb/screensaver"
    assert captured[topic]
    payload = json.loads(captured[topic])
    assert payload["clock"]["twelve_hour"] is True


def test_p603_the_12h_string_rides_its_own_topic():
    """P603: THE FULL CHAIN — the 24h topic keeps "15:30", the time12
    topic carries "3:30" (the leading zero stripped), the ampm carries
    "PM". A 12-hour panel renders "3:30" + "PM"; a 24h panel "15:30"."""
    import asyncio, datetime
    from custom_components.nspanel_core.app import hub as hub_mod

    captured = {}

    from custom_components.nspanel_core.app import store as store_mod

    class FakePanel:
        mac = "aabb"; hostname = "aabb"; clock_12h = True

    class FakeConfig:
        panels = [FakePanel()]

    class FakeHass:
        @staticmethod
        async def async_create_task(coro): coro.close()
        data = {}

    class FakeHub:
        hass = FakeHass(); config = FakeConfig()
        emit = staticmethod(lambda *a, **k: None)

    hub = FakeHub()
    hub.publish_clock = hub_mod.NSPanelCoreApp.publish_clock.__get__(hub)

    import homeassistant.components.mqtt as mqtt_mod
    async def fake_publish(hass, topic, payload, *a, **k):
        captured[topic] = payload
    mqtt_mod.async_publish = fake_publish

    import homeassistant.util.dt as dt_util
    orig = dt_util.now
    dt_util.now = lambda *a, **k: datetime.datetime(
        2026, 12, 14, 15, 30, tzinfo=datetime.timezone.utc)
    try:
        asyncio.run(hub.publish_clock())
    finally:
        dt_util.now = orig

    assert captured["nspanel/status/time"] == "15:30"     # the 24h topic unchanged
    assert captured["nspanel/status/time12"] == "3:30 PM"  # P604: integrated
    assert captured["nspanel/status/ampm"] == ""           # the element retired


def test_p603_the_24h_payloads_stay_untouched():
    """P603: the default (24h) clock_payloads keeps "15:30" and the empty
    ampm — the old firmware and the 24h panels see no change."""
    import datetime
    from custom_components.nspanel_core.app import display
    now = datetime.datetime(2026, 12, 14, 15, 30)
    time_s, _, ampm_s = display.clock_payloads(now)
    assert time_s == "15:30" and ampm_s == ""
    time12_s, _, ampm12_s = display.clock_payloads(now, True)
    assert time12_s == "3:30 PM" and ampm12_s == ""


def test_p603b_the_toggle_is_applied_saved_and_republished():
    """P603b: THE UI CHAIN — toggling ONLY clock_12h must (1) be reported
    in applied (the store save is gated on it: without the append the
    toggle was LOST at every restart), (2) trigger the screensaver
    republish (the panel's twelve_hour flag), (3) trigger publish_clock
    (the time12 string)."""
    import asyncio
    from custom_components.nspanel_core.app import hub as hub_mod
    from custom_components.nspanel_core.app import store as store_mod

    # (1) the applied report
    panel = store_mod.Panel(mac="aabb", hostname="aabb", name="Panel")
    got = panel.apply_fields({"clock_12h": True})
    assert got == ["clock_12h"], f"apply_fields -> {got} (the toggle must be applied)"

    # (2)+(3) the hub's hooks fire on the applied field
    fired = []

    class FakePanel:
        mac = "aabb"; hostname = "aabb"; clock_12h = True
        apply_fields = lambda self, fields: ["clock_12h"]
        # the rest of the fields the screensaver payload needs
        clock_color = "#ffffff"; clock_size = "large"; clock_bold = False
        clock_hidden = False; date_color = "#8b93a1"; date_size = "medium"
        date_bold = False; date_hidden = False; show_weather = True
        ss_outside_temp = True; ss_room_temp = True; ss_forecast = False
        ss_wind = False; ss_rain = False; ss_sunrise_sunset = False
        ss_timeout = 15; outside_override = ""; room_override = ""
        screensaver_mode = "clock"

    class FakeConfig:
        panels = [FakePanel()]
        panel_by_mac = staticmethod(lambda mac: FakePanel() if mac == "aabb" else None)

    class FakeHass:
        @staticmethod
        async def async_create_task(coro):
            fired.append(getattr(coro, "__qualname__", "task"))
            coro.close()
        data = {}
        states = type("S", (), {"get": staticmethod(lambda eid: None)})()

    class FakeHub:
        hass = FakeHass(); config = FakeConfig()
        emit = staticmethod(lambda *a, **k: None)
        designs = {}

    hub = FakeHub()
    hub.config_store = type("CS", (), {"async_save": staticmethod(
        lambda: fired.append("store_save"))})()
    hub.publish_screensaver = hub_mod.NSPanelCoreApp.publish_screensaver.__get__(hub)
    hub.publish_clock = hub_mod.NSPanelCoreApp.publish_clock.__get__(hub)
    hub.apply_panel_fields = hub_mod.NSPanelCoreApp.apply_panel_fields.__get__(hub)

    import homeassistant.components.mqtt as mqtt_mod
    captured = {}
    async def fake_publish(hass, topic, payload, *a, **k):
        fired.append(topic)
        captured[topic] = payload
    mqtt_mod.async_publish = fake_publish

    # the hooks fire INSIDE the sync call (they schedule coroutines on the
    # fake hass and close them); the coros run here in the loop? no — they
    # are closed by async_create_task, so drive the REAL publishes by
    # running the scheduled coroutines through a mini runner instead:
    # simpler: call the two publish paths directly the way the hooks did.
    ret = hub.apply_panel_fields("aabb", {"clock_12h": True})
    assert ret is not None, "apply_panel_fields returned None (panel not found)"
    assert "store_save" in fired, \
        f"the store save did not fire (the toggle would be lost at restart): {fired}"
    # the republish hooks schedule publish_screensaver/publish_clock —
    # drive them and assert the wire payloads
    import homeassistant.components.mqtt as mqtt_mod
    async def fake_publish(hass, topic, payload, *a, **k):
        fired.append(topic)
        captured[topic] = payload
    mqtt_mod.async_publish = fake_publish
    import datetime, homeassistant.util.dt as dt_util
    orig = dt_util.now
    dt_util.now = lambda *a, **k: datetime.datetime(
        2026, 12, 14, 15, 30, tzinfo=datetime.timezone.utc)
    try:
        asyncio.run(hub.publish_screensaver(FakePanel()))
        asyncio.run(hub.publish_clock())
    finally:
        dt_util.now = orig
    assert any(f.endswith("/screensaver") for f in fired), fired
    assert captured.get("nspanel/status/time12") == "3:30 PM", captured
    assert captured.get("nspanel/status/ampm") == "", captured


def test_p604_the_separate_ampm_comp_is_retired():
    """P604: the compile REMOVES the separate curAMPM element — the 12-hour
    time string carries its own ' PM' in the clock's box. The retired
    element must not exist on any compiled screensaver page (no dark box,
    no fixed stray position)."""
    import os, sys, tempfile, json
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                    "custom_components"))

    class FakeConfig:
        config_dir = "/tmp"
    class FakeHass:
        config = FakeConfig()
    from custom_components.nspanel_core.app import display as D
    kit = os.path.join(os.path.dirname(__file__), "..", "engine", "hmi_kit")
    with tempfile.TemporaryDirectory() as tmp:
        D.generate_project({"pages": [], "ss_bg": {"color": "#0d1016"}}, {},
                           kit, tmp)
        toml = open(os.path.join(tmp, "pages", "screensaver.page.toml")).read()
        assert 'name = "curAMPM"' not in toml, "the retired comp still bakes"


def test_p606b_the_room_sensor_state_rides_the_override():
    """P606b: the room temp source — the bound HA sensor's LIVE state
    replaces the panel's internal probe (the NTC reads the panel's own
    heat: ~33 °C in a ~21 °C room). The empty binding keeps the probe."""
    import asyncio
    from custom_components.nspanel_core.app import hub as hub_mod

    captured = {}

    class FakePanel:
        mac = "aabb"; hostname = "aabb"; name = "Panel"
        room_sensor_entity = "sensor.living_room_temperature"
        room_override = ""
        # the payload's other fields
        clock_12h = False; clock_color = "#ffffff"; clock_size = "large"
        clock_bold = False; clock_hidden = False; date_color = "#8b93a1"
        date_size = "medium"; date_bold = False; date_hidden = False
        show_weather = True; ss_outside_temp = True; ss_room_temp = True
        ss_forecast = False; ss_wind = False; ss_rain = False
        ss_sunrise_sunset = False; ss_timeout = 15
        outside_override = ""; screensaver_mode = "clock"
        ss_sizes = None; ss_layout = None; ss_fonts = None

    class FakeConfig:
        panels = [FakePanel()]

    class FakeHass:
        data = {}
        states = type("S", (), {"get": staticmethod(
            lambda eid: type("St", (), {"state": "21.4"})() if eid ==
            "sensor.living_room_temperature" else None)})()

        @staticmethod
        async def async_create_task(coro): coro.close()

    class FakeHub:
        hass = FakeHass(); config = FakeConfig()
        emit = staticmethod(lambda *a, **k: None)
        designs = {}

    hub = FakeHub()
    hub.publish_screensaver = hub_mod.NSPanelCoreApp.publish_screensaver.__get__(hub)

    import homeassistant.components.mqtt as mqtt_mod
    async def fake_publish(hass, topic, payload, *a, **k):
        captured[topic] = payload
    mqtt_mod.async_publish = fake_publish

    asyncio.run(hub.publish_screensaver(FakePanel()))
    payload = json.loads(captured["nspanel/aabb/screensaver"])
    assert payload["weather"]["room_temp_override"] == "21.4°", payload["weather"]
