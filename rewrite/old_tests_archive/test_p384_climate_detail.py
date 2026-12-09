"""P384 (user: "do the same for rgb and climate control"):
  - the RGB detail page carries the temperature row AND the presets
  - the CLIMATE items get detail pages: the target-temperature dials
    (minus/plus, 0.5-degree steps, clamped to the climate's min/max)
    with the target in the middle and the current temperature below
  - the presses route to climate.set_temperature and the mirror follows"""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import dashboard_design as dd  # noqa: E402
from nspanel_core import dashboard_manager as dm  # noqa: E402

MAC = "e465b849a100"


def _design(widget="climate"):
    return dd.PanelDesign(
        mac=MAC,
        pages=[dd.DashPage(name="dash_kitchen", title="Kitchen")],
        items=[dd.DashItem(id="clim1", page="dash_kitchen", widget=widget,
                           entity_id="climate.living", label="Living", slot=0)],
    )


def test_climate_detail_components():
    comps = {c["name"]: c for c in dd.climate_detail_components(_design(), _design().items[0], 0)}
    for name in ("ttemp", "ctemp", "minus", "plus", "back"):
        assert name in comps, name
    assert comps["ttemp"]["text"] == "--"


def test_climate_items_and_the_detail_order():
    d = dd.PanelDesign(
        mac=MAC,
        pages=[dd.DashPage(name="dash_kitchen", title="Kitchen")],
        items=[
            dd.DashItem(id="light1", page="dash_kitchen", widget="light",
                        entity_id="light.kitchen", label="Ceiling", slot=0),
            dd.DashItem(id="clim1", page="dash_kitchen", widget="climate",
                        entity_id="climate.living", label="Living", slot=1),
        ],
    )
    assert dd.climate_items(d) == [d.items[1]]
    details = dd.detail_items(d)
    assert details == [d.items[0], d.items[1]]  # the lights first, then the climates
    ids = dd.detail_page_ids(d)
    assert ids == [8, 9]  # 7 + 1 page, then the two detail pages


def _svc():
    svc = object.__new__(dm.DashboardService)
    svc.hass = MagicMock()
    svc.manager = MagicMock()
    svc.hass.async_create_task = MagicMock(side_effect=lambda coro: None)
    return svc


def _design_svc(svc, widget="light"):
    design = dd.PanelDesign(
        mac=MAC,
        pages=[dd.DashPage(name="dash_kitchen", title="Kitchen")],
        items=[dd.DashItem(id="light1", page="dash_kitchen", widget=widget,
                           entity_id=("climate.living" if widget == "climate"
                                      else "light.kitchen"), label="X", slot=0)],
    )
    svc._designs = {MAC: design}
    svc._delivered = {MAC: design}
    svc._maps = {MAC: {
        "dash_kitchen": {},
        dd.detail_name(0): {k: 100 + i for i, k in enumerate(
            ("back", "minus", "plus", "pwr", "pct", "tminus", "tplus", "tkelvin",
             "ttemp", "ctemp"))},
    }}
    svc._page_ids = {MAC: dd.page_ids(design)}
    svc._dash = MagicMock()
    svc._light_call = MagicMock()
    svc._temp_step = MagicMock()
    svc._climate_step = MagicMock()
    svc._run_item = MagicMock()
    return design


def test_climate_touch_plus_routes_to_the_climate_step():
    svc = _svc()
    _design_svc(svc, "climate")
    dm.DashboardService.on_touch(svc, MAC, 8, 102, 0)  # plus (the map: back=100, minus=101, plus=102)
    svc._climate_step.assert_called_once()
    item, direction = svc._climate_step.call_args.args
    assert direction == +1
    svc._temp_step.assert_not_called()


def test_climate_step_calls_set_temperature_half_degree():
    svc = _svc()
    st = MagicMock()
    st.attributes = {"temperature": 21.0, "min_temp": 7, "max_temp": 30}
    svc.hass.states.get = MagicMock(return_value=st)
    dm.DashboardService._climate_step(svc, _design().items[0], +1)
    svc.hass.services.async_call.assert_called_once()
    domain, service, data = svc.hass.services.async_call.call_args.args
    assert (domain, service) == ("climate", "set_temperature")
    assert data["temperature"] == 21.5


def test_climate_step_clamps_to_the_range():
    svc = _svc()
    st = MagicMock()
    st.attributes = {"temperature": 29.8, "min_temp": 7, "max_temp": 30}
    svc.hass.states.get = MagicMock(return_value=st)
    dm.DashboardService._climate_step(svc, _design().items[0], +1)
    data = svc.hass.services.async_call.call_args.args[2]
    assert data["temperature"] == 30


def test_climate_mirror_publishes_target_and_current():
    svc = _svc()
    design = _design_svc(svc, "climate")
    svc._cmd_topic = MagicMock(return_value="nspanel/kitchen/command")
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
    tasks = []
    svc.hass.async_create_task = MagicMock(side_effect=lambda coro: tasks.append(coro))
    st = MagicMock()
    st.state = "heat"
    st.attributes = {"temperature": 21.5, "current_temperature": 19.4}
    dm.DashboardService._send_item_state(svc, MAC, design.items[0], st)
    for task in tasks:
        asyncio.new_event_loop().run_until_complete(task)
    plist = [json.loads(x)["payload"] for x in pub_calls]
    assert 'ttemp.txt="21.5"' in plist, plist
    assert 'ctemp.txt="19.4"' in plist, plist


def test_open_detail_for_the_climate_page():
    svc = _svc()
    _design_svc(svc, "climate")
    dm.DashboardService._open_detail(svc, MAC, svc._designs[MAC].items[0])
    svc._dash.assert_called_once_with(MAC, "dp=8")
