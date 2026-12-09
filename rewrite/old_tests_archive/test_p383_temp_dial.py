"""P383 (user: pressing a box must show dials for the light intensity AND
the light temperature): the light detail page gains a color-temperature
row - warmer minus / the kelvin text / cooler plus. The manager routes the
touches to light.turn_on with color_temp_kelvin (stepped within the
light's own range), mirrors the kelvin value, and HIDES the row for lights
without color-temp support."""
import asyncio
import json
import sys
import tomllib
from pathlib import Path
from unittest.mock import MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import dashboard_design as dd  # noqa: E402
from nspanel_core import dashboard_manager as dm  # noqa: E402


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _design():
    return dd.PanelDesign(
        mac="e465b849a100",
        pages=[dd.DashPage(name="dash_kitchen", title="Kitchen")],
        items=[dd.DashItem(id="light1", page="dash_kitchen", widget="light",
                           entity_id="light.kitchen_ceiling", label="Ceiling", slot=0)],
    )


def test_detail_page_has_the_temp_row():
    comps = {c["name"]: c for c in dd.detail_components(_design(), _design().items[0], 0)}
    for name in ("tminus", "tminus_pic", "tkelvin", "tplus", "tplus_pic"):
        assert name in comps, name
    assert comps["tkelvin"]["text"] == "--"
    # the brightness row stays above
    assert "minus" in comps and "plus" in comps and "pct" in comps


def test_rgb_page_has_the_temp_row_and_the_presets():
    # P384 (user: "do the same for rgb"): the rgb page carries BOTH the
    # temperature row and the color presets
    d = _design()
    d.items[0].widget = "rgb_light"
    comps = {c["name"]: c for c in dd.detail_components(d, d.items[0], 0)}
    assert "tkelvin" in comps and "tminus" in comps and "tplus" in comps
    assert "c0" in comps and "c5" in comps  # the presets stay


def _svc():
    svc = object.__new__(dm.DashboardService)
    svc.hass = MagicMock()
    svc.manager = MagicMock()
    svc.hass.async_create_task = MagicMock(
        side_effect=lambda coro: asyncio.get_event_loop_policy()
        .new_event_loop().run_until_complete(coro))
    return svc


def _touch(svc, component):
    design = _design()
    cmap = {dd.detail_name(0): {k: f"det_{k}" for k in
                                ("back", "minus", "plus", "pwr", "pct",
                                 "tminus", "tplus", "tkelvin")}}
    svc._designs = {"e465b849a100": design}
    svc._maps = {"e465b849a100": cmap}
    svc._page_ids = {"e465b849a100": dd.page_ids(design)}
    svc._delivered = {"e465b849a100": design}
    svc._dash = MagicMock()
    svc._light_call = MagicMock()
    svc._run_item = MagicMock()
    svc._temp_step = MagicMock()
    dm.DashboardService.on_touch(
        svc, "e465b849a100", 7 + 1, f"det_{component}", 0)


def test_touch_tminus_routes_to_the_temp_step():
    svc = _svc()
    _touch(svc, "tminus")
    svc._temp_step.assert_called_once()
    item, direction = svc._temp_step.call_args.args
    assert direction == -1


def test_touch_tplus_routes_to_the_temp_step():
    svc = _svc()
    _touch(svc, "tplus")
    svc._temp_step.assert_called_once()
    assert svc._temp_step.call_args.args[1] == +1


def _temp_svc(state_attrs):
    svc = _svc()
    svc._light_call = MagicMock()
    st = MagicMock()
    st.attributes = state_attrs
    svc.hass.states.get = MagicMock(return_value=st)
    return svc


def test_temp_step_uses_the_lights_own_range():
    svc = _temp_svc({
        "color_temp_kelvin": 4000,
        "min_color_temp_kelvin": 2700,
        "max_color_temp_kelvin": 6500,
    })
    dm.DashboardService._temp_step(svc, _design().items[0], +1)
    svc._light_call.assert_called_once()
    data = svc._light_call.call_args.args[1]
    assert data["color_temp_kelvin"] == 4000 + 316  # (6500-2700)/12 = 316


def test_temp_step_clamps_to_the_range():
    svc = _temp_svc({
        "color_temp_kelvin": 6400,
        "min_color_temp_kelvin": 2700,
        "max_color_temp_kelvin": 6500,
    })
    dm.DashboardService._temp_step(svc, _design().items[0], +1)
    data = svc._light_call.call_args.args[1]
    assert data["color_temp_kelvin"] == 6500


def test_temp_step_without_support_falls_back_to_the_midrange():
    svc = _temp_svc({})
    dm.DashboardService._temp_step(svc, _design().items[0], +1)
    data = svc._light_call.call_args.args[1]
    assert 2700 <= data["color_temp_kelvin"] <= 6500


def test_mirror_publishes_the_kelvin_and_hides_for_unsupported():
    svc = _svc()
    svc._cmd_topic = MagicMock(return_value="nspanel/kitchen/command")
    design = _design()
    lights = dd.light_items(design)
    page_map = {k: f"det_{k}" for k in ("pct", "pwr", "tkelvin", "tminus", "tplus")}
    svc._designs = {"e465b849a100": design}
    svc._maps = {"e465b849a100": {dd.detail_name(0): page_map}}
    pub_calls = []

    class _Done:
        def __await__(self):
            if False:
                yield
            return

    def _pub(topic, payload, retain=False):
        pub_calls.append(payload)
        return _Done()
    svc.manager._publish = _pub
    # the recorder: run each created task through a loop (the same pattern
    # the other mirror tests use)
    tasks = []
    svc.hass.async_create_task = MagicMock(side_effect=lambda coro: tasks.append(coro))
    st = MagicMock()
    st.state = "on"
    st.attributes = {"brightness": 128, "color_temp_kelvin": 3700,
                     "min_color_temp_kelvin": 2700, "max_color_temp_kelvin": 6500}
    dm.DashboardService._send_item_state(svc, "e465b849a100", lights[0], st)
    for task in tasks:
        asyncio.new_event_loop().run_until_complete(task)
    payloads = [json.loads(x) for x in pub_calls]
    plist = [p["payload"] for p in payloads]
    assert 'tkelvin.txt="3700K"' in plist, plist
    for nm in ("tminus", "tplus", "tkelvin"):
        assert f"{nm}.vis=1" in plist, plist
