"""P524 — the FREE SIZES (the user: "WHY PRESETS?! I ASKED FOR FULL
CUSTOMISATION!!! SOME OF THEM HAVE FIXED SIZES!!!"): every screensaver text
element takes ANY px value 8..200 — the compile GENERATES the exact .zi font
from the vendored Noto Sans (no presets), the boxes hug that ink, and the
runtime wire carries the ABSOLUTE font id (the deterministic plan the compile
enumerated)."""
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core.app import display  # noqa: E402

KIT = str(REPO / "engine" / "hmi_kit")
ENGINE = str(REPO / "engine")


def _compile(sizes, tmp_path, style=None):
    design = {"mac": "aabb", "pages": [], "ss_sizes": sizes}
    if style:
        design["ss_style"] = style
    proj = str(tmp_path / "proj")
    display.generate_project(design, {}, KIT, proj, engine_dir=ENGINE)
    toml = open(os.path.join(proj, "pages", "screensaver.page.toml")).read()
    fonts = dict(re.findall(
        r'name = "(\w+)"\ntype = "text"\n(?:(?!\[\[).)*?font = "([^"]+)"',
        toml, re.S))
    return proj, fonts


def test_any_px_generates_its_exact_font(tmp_path):
    """The user's sizes are real compiled assets — 37px bold clock, 19px
    date, 30px outtemp, 20px roomtemp, 16px forecast."""
    proj, fonts = _compile({"clock": 37, "date": 19, "outtemp": 30,
                            "roomtemp": 20, "forecast": 16}, tmp_path,
                           {"clock_font": "NotoSans48Bold"})
    assert fonts["curTime"] == "NotoSans37Bold"
    assert fonts["curDay"] == "NotoSans19"
    assert fonts["wOutTemp"] == "NotoSans30"
    assert fonts["wRoomTemp"] == "NotoSans20"
    assert fonts["fDay0"] == "NotoSans16" and fonts["fMM1"] == "NotoSans16"
    for name in ("NotoSans37Bold", "NotoSans19", "NotoSans30",
                 "NotoSans20", "NotoSans16"):
        assert os.path.isfile(os.path.join(proj, "fonts", name + ".zi")), name


def test_the_boxes_hug_the_free_ink(tmp_path):
    """37px bold ink is WIDER than the 24px kit hug — the box must fit the
    37px glyphs exactly (the measurement reads the generated font)."""
    proj, fonts = _compile({"clock": 37}, tmp_path,
                           {"clock_font": "NotoSans48Bold"})
    toml = open(os.path.join(proj, "pages", "screensaver.page.toml")).read()
    m = re.search(r'name = "curTime"\ntype = "text"\n.*?w = (\d+)\nh = (\d+)',
                  toml, re.S)
    w, h = int(m.group(1)), int(m.group(2))
    # P604: the widest string includes the integrated 12-hour "88:88 PM"
    ref = display._zi_measure(proj, "NotoSans37Bold",
                              ["88:88", "21:36", "00:00", "88:88 PM"], ENGINE)
    # P594c: the box is the FULL CELL (the panel draws the glyphs from the
    # box's top — an ink-band box clipped their lower half); the height
    # must equal the font's cell height, not the ink band
    assert w == ref[0] and h == 37
    assert w > 60  # 37px bold "88:88 PM" is far wider than the old 24px boxes


def test_the_font_plan_is_deterministic_and_kit_aware():
    """The ids: the kit's eight first (0..7), then the extras in the fixed
    element order (clock, date, outtemp, roomtemp, forecast). A preset size
    maps onto the kit's own font — no duplicate assets."""
    extra, ids = display.ss_font_plan(
        {"clock": 37, "date": 19, "outtemp": 30, "roomtemp": 20,
         "forecast": 16}, True, False)
    assert [n for n, _p, _b in extra] == ["NotoSans37Bold", "NotoSans19",
                                          "NotoSans30", "NotoSans20",
                                          "NotoSans16"]
    assert ids == {"clock": 8, "date": 9, "outtemp": 10,
                   "roomtemp": 11, "forecast": 12}
    # the preset sizes ride the kit's compiled fonts (ids 0..7)
    _e, ids2 = display.ss_font_plan({"clock": 64, "date": 24, "outtemp": 48,
                                     "roomtemp": 24, "forecast": 24}, False, False)
    assert ids2 == {"clock": 6, "date": 0, "outtemp": 4,
                    "roomtemp": 0, "forecast": 0}


def test_the_sizes_clamp_to_8_200():
    s = display.ss_sizes({"ss_sizes": {"clock": 3, "date": 999,
                                       "outtemp": "junk", "roomtemp": -5,
                                       "forecast": 55.7}})
    assert s == {"clock": 8, "date": 200, "outtemp": 64,
                 "roomtemp": 8, "forecast": 55}


def test_a_design_without_sizes_behaves_as_before(tmp_path):
    """No ss_sizes -> the kit's compiled sizes, no generated fonts."""
    proj, fonts = _compile({}, tmp_path, {"clock_font": "NotoSans48Bold"})
    assert fonts["curTime"] == "NotoSans48Bold"
    assert not [f for f in os.listdir(os.path.join(proj, "fonts"))
                if "Bold" in f and f != "NotoSans48Bold.zi" and f != "NotoSans24Bold.zi"
                and f != "NotoSans32Bold.zi" and f != "NotoSans64Bold.zi"
                and f != "NotoSans22Bold.zi"]  # P614: the tile value's font


def test_the_hub_wires_the_numeric_font_id(tmp_path, monkeypatch):
    """publish_screensaver: a design with free sizes -> the ABSOLUTE font id
    on the wire (the firmware P524 accepts it directly)."""
    import asyncio
    import importlib
    mqtt_mod = importlib.import_module("homeassistant.components.mqtt")
    from nspanel_core.app.hub import NSPanelCoreApp

    captured = {}

    async def fake_publish(hass, topic, payload, qos, retain):
        if topic.endswith("/screensaver"):
            captured["topic"] = topic
            captured["payload"] = json.loads(payload)

    monkeypatch.setattr(mqtt_mod, "async_publish", fake_publish)

    app = NSPanelCoreApp.__new__(NSPanelCoreApp)
    app.hass = None  # the fake publisher ignores it
    app.events = []
    app._subscribers = {}
    app.designs = {"aabb": {"mac": "aabb", "pages": [],
                            "ss_sizes": {"clock": 37, "date": 19}}}
    panel = {"mac": "aabb", "hostname": "aabb", "screensaver_mode": "clock",
             "clock_color": "#ffffff", "clock_size": "large",
             "clock_bold": True, "clock_hidden": False,
             "clock_12h": False, "room_sensor_entity": "",
             "date_color": "#8b93a1", "date_size": "medium",
             "date_bold": False, "date_hidden": False,
             "show_weather": True, "ss_outside_temp": True,
             "ss_room_temp": True, "ss_forecast": False, "ss_wind": False,
             "ss_rain": False, "ss_sunrise_sunset": False,
             "ss_timeout": 15, "outside_override": "", "room_override": ""}
    p = type("P", (), {"__getattr__": lambda self, k: panel[k]})()
    asyncio.run(app.publish_screensaver(p))
    assert captured["topic"] == "nspanel/aabb/screensaver"
    assert captured["payload"]["clock"]["font"] == "8"    # 37px bold
    assert captured["payload"]["date"]["font"] == "9"     # 19px



def test_the_save_keeps_ss_sizes_and_ss_custom(tmp_path, monkeypatch):
    """P524/P526 regression: the save used to pop ss_sizes (and later
    ss_custom) as unknown keys — the user's free sizes were lost on every
    reload. The save must persist both."""
    import asyncio
    import importlib
    import homeassistant.helpers.storage as storage
    from nspanel_core.app.hub import NSPanelCoreApp

    class FakeStore(storage.Store):
        def __init__(self, *a, **k):
            pass
        async def async_save(self, data):
            FakeStore.saved = data
    FakeStore.saved = {}
    monkeypatch.setattr(storage, "Store", FakeStore)

    import tempfile
    root = tempfile.mkdtemp()
    os.symlink(REPO / "engine", os.path.join(root, "nspanel_core_engine"))

    class FakeHass:
        class config:
            config_dir = root
        @staticmethod
        def async_create_task(coro):
            coro.close()

        @staticmethod
        async def async_add_executor_job(fn, *a, **k):
            return fn(*a, **k)

    app = NSPanelCoreApp.__new__(NSPanelCoreApp)
    app.hass = FakeHass()
    app.designs = {}
    app._design_store = None
    app.events = []
    app._subscribers = {}
    import asyncio as _aio
    _aio.run(app.save_design({"mac": "aabb", "pages": [],
                              "ss_sizes": {"clock": 37, "date": 19},
                              "ss_custom": [{"id": "c1", "kind": "emoji", "emoji": "🔥",
                                             "x": 210, "y": 160, "px": 40}]}))
    saved = app.designs["aabb"]
    assert saved.get("ss_sizes") == {"clock": 37, "date": 19}, saved.get("ss_sizes")
    assert saved.get("ss_custom") and saved["ss_custom"][0]["emoji"] == "🔥"
