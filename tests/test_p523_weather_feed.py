"""P523 — the auto-detected weather feed (the user: "weather can be found
automatically from HA integration"). The firmware renders the retained
nspanel/status/weather on the screensaver (screensaver_parse.cpp's
contract); the rewrite never published it, so the temps/forecast showed
placeholders even after Send. The entity is auto-detected — no user pick."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core.app import display  # noqa: E402


class FakeState:
    def __init__(self, entity_id, state, attributes=None):
        self.entity_id = entity_id
        self.state = state
        self.attributes = attributes or {}


class FakeStates:
    def __init__(self, states):
        self._states = states
        self.entities = {s.entity_id: s for s in states}

    def async_all(self, domain):
        return [s for s in self._states if s.entity_id.startswith(domain + ".")]

    def get(self, entity_id):
        return self.entities.get(entity_id)


def _wx(entity_id="weather.home", state="partlycloudy", **attrs):
    return FakeState(entity_id, state, {
        "temperature": 21.4, "wind_speed": 12.3, "wind_speed_unit": "km/h",
        "precipitation_probability": 42,
        "sunrise": "2026-12-10T07:42:00+01:00",
        "sunset": "2026-12-10T16:10:00+01:00",
        "forecast": [
            {"datetime": "2026-12-11T00:00:00+01:00", "condition": "rainy",
             "temperature": 9.2, "templow": 3.4},
            {"datetime": "2026-12-12T00:00:00+01:00", "condition": "snowy",
             "temperature": 1.0, "templow": -2.5},
        ],
        **attrs,
    })


def test_the_condition_maps_to_the_firmware_vocabulary():
    """screensaver_parse.cpp reads substrings: sunny/partly -> sun,
    snow -> snow, rain/sleet/thunder -> rain, the rest -> cloud."""
    assert display.WX_CONDITION_MAP["clear-night"] == "sunny"
    assert display.WX_CONDITION_MAP["partlycloudy"] == "partlycloudy_day"
    assert display.WX_CONDITION_MAP["lightning"] == "thunderstorm"
    assert display.WX_CONDITION_MAP["snowy"] == "snowy"
    assert display.WX_CONDITION_MAP["pouring"] == "rainy"
    assert display.WX_CONDITION_MAP["fog"] == "fog"
    # an unknown condition must still carry a legal wire token
    p = display.weather_payload(FakeState("weather.x", "purple-rain"))
    assert p["icon"] == "cloudy"


def test_the_wire_contract_shape():
    """The payload keys and value shapes the firmware parses."""
    p = display.weather_payload(_wx())
    assert p["icon"] == "partlycloudy_day"
    assert p["temp"] == "21.4°C"
    assert p["wind"] == "12.3 km/h"
    assert p["prepro"] == "42%"
    assert p["sunrise"] == "07:42" and p["sunset"] == "16:10"
    # today's row: high°/low°
    assert p["maxmin"] == "9.2°/3.4°"
    rows = p["forecast"]
    assert len(rows) == 2
    assert rows[0]["day"] == "Fri" and rows[0]["maxmin"] == "9.2°/3.4°"
    assert rows[0]["icon"] == "rainy" and rows[1]["icon"] == "snowy"
    # every text ≤ 24 chars (nsp_display_clean's cap)
    for k, v in p.items():
        if k != "forecast":
            assert len(str(v)) <= 24, k


def test_a_minimal_state_still_publishes_the_glyph():
    """An integration without wind/probability: the icon alone is a valid
    payload (the firmware sets r.valid = any)."""
    p = display.weather_payload(FakeState("weather.x", "sunny", {"temperature": 5}))
    assert p == {"icon": "sunny", "temp": "5°C"}


def test_unavailable_or_empty_never_reaches_the_wire():
    assert display.weather_payload(None) is None
    assert display.weather_payload(FakeState("weather.x", "unavailable")) is None
    assert display.weather_payload(FakeState("weather.x", "unknown")) is None
    assert display.weather_payload(FakeState("weather.x", "")) is None


def test_the_forecast_is_capped_at_five_rows():
    rows = [{"datetime": f"2026-12-{10 + i}T00:00:00+01:00", "condition": "cloudy",
             "temperature": i, "templow": i} for i in range(9)]
    p = display.weather_payload(_wx(), [{"datetime": f"2026-12-{10 + i}T00:00:00+01:00",
                                         "condition": "cloudy", "temperature": i,
                                         "templow": i} for i in range(9)])
    assert len(p["forecast"]) == 5


def test_the_service_fallback_when_the_attribute_is_missing():
    """Some integrations only answer weather.get_forecasts — the hub asks
    the service once and consumes the response."""
    import asyncio

    async def run():
        st = _wx(forecast={"forecast": []})
        called = {}

        class FakeServices:
            async def async_call(self, domain, service, data, **k):
                called["args"] = (domain, service, data)
                return {st.entity_id: {"forecast": [
                    {"datetime": "2026-12-11T00:00:00+01:00", "condition": "rainy",
                     "temperature": 4, "templow": 1}]}}

        class FakeHass:
            class services:
                async_call = FakeServices().async_call

        app = hub_app()
        app.hass = FakeHass()
        rows = await app._weather_forecast(st)
        return rows, called

    rows, called = asyncio.run(run())
    assert called["args"] == ("weather", "get_forecasts",
                              {"entity_id": "weather.home", "type": "daily"})
    assert rows and rows[0]["temperature"] == 4


def hub_app():
    from nspanel_core.app.hub import NSPanelCoreApp
    return NSPanelCoreApp.__new__(NSPanelCoreApp)


def test_the_auto_pick_prefers_home_then_the_first_by_id():
    app = hub_app()
    app.hass = SimpleNamespace(states=FakeStates([
        _wx("weather.lorient"), _wx("weather.home"), _wx("weather.berlin")]))
    assert app._pick_weather().entity_id == "weather.home"
    app.hass.states = FakeStates([_wx("weather.zulu"), _wx("weather.alpha")])
    assert app._pick_weather().entity_id == "weather.alpha"
    app.hass.states = FakeStates([])
    assert app._pick_weather() is None
    # unknown/unavailable entities are skipped
    app.hass.states = FakeStates([_wx("weather.home", state="unavailable")])
    assert app._pick_weather() is None


def test_the_publish_goes_out_retained_on_the_shared_topic():
    import asyncio

    async def run():
        captured = {}

        async def fake_publish(hass, topic, payload, qos, retain):
            captured["topic"], captured["qos"], captured["retain"] = topic, qos, retain
            captured["payload"] = json.loads(payload)

        import homeassistant.components.mqtt as mqtt_mod
        mqtt_mod.async_publish, real = fake_publish, mqtt_mod.async_publish
        try:
            app = hub_app()
            app.hass = SimpleNamespace(states=FakeStates([_wx()]),
                                       async_create_task=lambda c: c.close())
            await app.publish_weather()
        finally:
            mqtt_mod.async_publish = real
        return captured

    c = asyncio.run(run())
    assert c["topic"] == "nspanel/status/weather"
    assert c["retain"] is True and c["qos"] == 1
    assert c["payload"]["icon"] == "partlycloudy_day"


def test_no_weather_entity_publishes_nothing():
    import asyncio

    async def run():
        hit = {}

        async def fake_publish(hass, topic, payload, qos, retain):
            hit["topic"] = topic

        import homeassistant.components.mqtt as mqtt_mod
        mqtt_mod.async_publish, real = fake_publish, mqtt_mod.async_publish
        try:
            app = hub_app()
            app.hass = SimpleNamespace(states=FakeStates([]),
                                       async_create_task=lambda c: c.close())
            await app.publish_weather()
        finally:
            mqtt_mod.async_publish = real
        return hit

    assert asyncio.run(run()) == {}
