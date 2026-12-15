"""P522 — the FREE screensaver: the kit's real font contract, the design's
layout/colours/background, the honest mode wire, the panel's clock payloads,
and the compile bake. The user's order: NO presets — full customisation."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core.app import display  # noqa: E402

KIT = REPO / "engine" / "hmi_kit"
RUNTIME_KIT = Path("/opt/homeassistant/config/nspanel_core_engine/hmi_kit")

# the firmware's font-id contract (screensaver_parse.cpp font_base):
# small=0/1 medium=2/3 large=4/5 xlarge=6/7 (regular/bold)
FONT_ORDER = ["NotoSans24", "NotoSans24Bold", "NotoSans32", "NotoSans32Bold",
              "NotoSans48", "NotoSans48Bold", "NotoSans64", "NotoSans64Bold"]


def _read_comps(path):
    comps = {}
    cur = {}
    for line in open(path, encoding="utf-8"):
        s = line.strip()
        if s == "[[component]]":
            if cur.get("name"):
                comps[cur["name"]] = cur
            cur = {}
        elif "=" in s and cur is not None and s and s[0].isalpha():
            key, _, val = s.partition("=")
            key, val = key.strip(), val.strip().strip('"')
            assert key not in cur, f"duplicate key {key} in {cur.get('name')}"
            if key in ("x", "y", "w", "h"):
                try:
                    cur[key] = int(val)
                except ValueError:
                    pass
            else:
                cur[key] = val
    if cur.get("name"):
        comps[cur["name"]] = cur
    return comps


def test_kit_fonts_wire_contract():
    """The 8 fonts in the firmware's id order — both kit trees. The rewrite
    had rebuilt the kit with 2 fonts, so every font=/bold command was an
    invalid id on the panel."""
    for tree in (KIT, RUNTIME_KIT):
        text = (tree / "app.toml").read_text()
        block = text[text.index("fonts = ["):]
        block = block[:block.index("]")]
        names = [n.strip().strip('",') for n in block.split("\n")[1:] if n.strip()]
        assert names == FONT_ORDER, f"{tree}: {names}"
        for n in names:
            assert (tree / "fonts" / f"{n}.zi").is_file(), n


def test_mode_wire_mapping():
    """The firmware consumes exactly two mode values; the studio's keys map
    onto them (blank used to silently do NOTHING — the screensaver stayed)."""
    assert display.mode_wire("blank") == "no_screensaver"
    assert display.mode_wire("clock") == "with_background"
    assert display.mode_wire("photo") == "with_background"
    assert display.mode_wire("") == "with_background"


def test_clock_payloads_format():
    import datetime
    now = datetime.datetime(2026, 12, 9, 21, 36)
    t, d, a = display.clock_payloads(now)
    assert t == "21:36" and a == ""
    assert d == "Wednesday 9 December"


def test_normalize_ss_layout_closed_keys_and_clamps():
    kit = str(KIT)
    out = display.normalize_ss_layout(kit, {
        "clock": {"x": 60, "y": 40},           # legal
        "hacked": {"x": 1, "y": 2},            # not a group key -> dropped
        "wx": {"x": -999, "y": 9999},          # clamped on-page
        "nonsense": "junk",                     # ignored
    })
    assert set(out) == {"clock", "wx"}
    assert out["clock"] == {"x": 60, "y": 40}
    # wx: 64x64 box, the anchor range x in [0, 416], y in [0, 256]
    assert 0 <= out["wx"]["x"] <= 416
    assert 0 <= out["wx"]["y"] <= 256
    # nothing -> empty (the bake passes the kit defaults through)
    assert display.normalize_ss_layout(kit, None) == {}
    assert display.normalize_ss_layout(kit, {"clock": "junk"}) == {}


def _generate(design, out):
    return display.generate_project(design, {}, str(KIT), str(out))


def test_generate_bakes_layout(tmp_path):
    design = {"mac": "aabb", "pages": [],
              "ss_layout": {"clock": {"x": 40, "y": 30},
                            "forecast1": {"x": 300, "y": 240}}}
    _generate(design, tmp_path)
    toml = tmp_path / "pages" / "screensaver.page.toml"
    comps = _read_comps(toml)
    # clock group = curTime alone: the anchor IS the box corner; the hug
    # shifts y by the font's ink headroom (the box top = the ink top) and
    # the box = the ink band — no dead space
    assert comps["curTime"]["x"] == 40
    assert comps["curTime"]["w"] > 0 and comps["curTime"]["h"] > 0
    # P604: the hug fits "88:88 PM" (the integrated 12-hour string) —
    # wider than the kit's 200 box, still the text's exact extent
    assert 200 < comps["curTime"]["w"] < 260
    assert comps["curTime"]["y"] >= 30          # the ink shift only moves down
    # forecast1: the anchor (fDay1) moved to x=300; the glyph stack and the
    # max/min keep the kit's authored deltas inside the group
    dx = 300 - 310
    assert comps["fDay1"]["x"] == 300
    assert comps["fMM1"]["x"] == 360 + dx
    assert comps["fSun1"]["x"] == 262 + dx      # the picture keeps the delta
    # the untouched groups keep the kit x coords
    assert comps["curDay"]["x"] == 175
    # the page stays valid: every comp inside 480x320
    for c in comps.values():
        if "x" in c:
            assert 0 <= c["x"] and c["x"] + c.get("w", 0) <= 480
            assert 0 <= c["y"] and c["y"] + c.get("h", 0) <= 320


def test_generate_hugs_always(tmp_path):
    """P522b: the hug is NOT opt-in — every Send hugs every text box, even
    with no ss fields at all (the user's order: boxes exactly the text,
    no empty spaces, no borders)."""
    design = {"mac": "aabb", "pages": []}
    _generate(design, tmp_path)
    comps = _read_comps(tmp_path / "pages" / "screensaver.page.toml")
    for name, kit_w in (("wOutTemp", 190), ("fDay0", 160)):
        assert comps[name]["w"] < kit_w, name     # hugged tighter than the kit
    # P604: the clock's hug fits "88:88 PM" — its exact extent, not the kit's
    assert comps["curTime"]["w"] > 200
    # the boxes default to the background colour only when a bg colour is
    # set; with none, the kit's dark bco stays
    assert comps["curTime"]["bco"] == "#0d1016"


def test_generate_hugs_with_send_style(tmp_path):
    """The Send-time style: the compiled clock/date fonts = the panel's
    chosen sizes, and the hug follows the chosen font."""
    design = {"mac": "aabb", "pages": [],
              "ss_style": {"clock_font": "NotoSans32", "date_font": "NotoSans24Bold"}}
    _generate(design, tmp_path)
    comps = _read_comps(tmp_path / "pages" / "screensaver.page.toml")
    assert comps["curTime"]["font"] == "NotoSans32"
    assert comps["curDay"]["font"] == "NotoSans24Bold"
    # P604: the separate curAMPM comp is retired — the clock's string
    # carries its own PM; the hugged clock at 32px (the widest "88:88 PM")
    # is smaller than at the kit's 64px
    assert "curAMPM" not in comps
    assert comps["curTime"]["w"] < 150


def test_generate_bakes_colors_boxes_bg(tmp_path):
    design = {"mac": "aabb", "pages": [],
              "ss_colors": {"outtemp": "#ffaa00", "forecast": "#00ff88"},
              "ss_boxes": {"clock": "#112233", "forecast0": "#445566"},
              "ss_bg": {"color": "#0a141e", "photo": ""}}
    _generate(design, tmp_path)
    comps = _read_comps(tmp_path / "pages" / "screensaver.page.toml")
    assert comps["wOutTemp"]["pco"] == "#ffaa00"
    assert comps["fDay0"]["pco"] == "#00ff88"
    assert comps["fMM1"]["pco"] == "#00ff88"
    assert comps["curTime"]["bco"] == "#112233"
    assert comps["fDay0"]["bco"] == "#445566"
    # the background: the generated solid replaces bg_plain + registers
    assert comps["bg"]["pic"] == "ss_bg"
    assert (tmp_path / "pictures" / "ss_bg.png").is_file()
    assert '"ss_bg",' in (tmp_path / "app.toml").read_text()


def test_generate_bakes_photo_bg(tmp_path):
    photo = tmp_path / "gallery.jpg"
    from PIL import Image
    Image.new("RGB", (480, 320), "#222222").save(photo)
    design = {"mac": "aabb", "pages": [],
              "ss_bg": {"photo": "wall", "color": "#0a141e"}}
    out = tmp_path / "proj"          # the generate dir is wiped on entry —
    out.mkdir()                      # the photo lives OUTSIDE it
    display.generate_project(design, {"wall": str(photo)}, str(KIT), str(out))
    comps = _read_comps(out / "pages" / "screensaver.page.toml")
    assert comps["bg"]["pic"] == "wall"
    assert (out / "pictures" / "wall.jpg").is_file()


def test_generate_without_ss_fields_keeps_the_kit_positions(tmp_path):
    """No ss fields: the kit's POSITIONS and colours pass through (the hug
    still applies — it is not a design field, it is how the page renders)."""
    design = {"mac": "aabb", "pages": []}
    _generate(design, tmp_path)
    gen = _read_comps(tmp_path / "pages" / "screensaver.page.toml")
    kit = _read_comps(KIT / "pages" / "screensaver.page.toml")
    for name in ("curDay", "wOutTemp", "wRoomTemp", "bg", "wake"):
        assert gen[name]["x"] == kit[name]["x"], name
        # the ink shift moves the box DOWN by the font's headroom (the box
        # top = the ink top — zero dead space), never up
        assert kit[name]["y"] <= gen[name]["y"] <= kit[name]["y"] + 16, name
    assert gen["curDay"]["bco"] == kit["curDay"]["bco"]
    # P609b: the no-photo no-colour bg = #0f1921 (the Studio's default) —
    # not the kit's bg_plain (different pixels)
    assert gen["bg"]["pic"] == "ss_default_bg"


def test_runtime_kit_matches_the_source_kit():
    """The deployed runtime kit (what Send actually compiles) carries the
    same screensaver page + font contract as the source tree."""
    for rel in ("pages/screensaver.page.toml", "app.toml"):
        assert (KIT / rel).read_text() == (RUNTIME_KIT / rel).read_text(), rel


def test_junk_ss_fields_never_reach_the_design():
    """The hub's save_design validation: closed keys, hex coercion."""
    import homeassistant.helpers.storage as storage
    from nspanel_core.app.hub import NSPanelCoreApp

    class FakeStore(storage.Store):
        def __init__(self, *a, **k):
            pass

        async def async_save(self, data):
            FakeStore.saved = data

    FakeStore.saved = {}
    storage.Store = FakeStore

    # a fake HA config root with the runtime engine kit (kit_dir resolves it)
    import tempfile, os
    root = tempfile.mkdtemp()
    os.symlink(REPO / "engine", os.path.join(root, "nspanel_core_engine"))

    class FakeHass:
        class config:  # kit_dir reads hass.config.config_dir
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
    design = {"mac": "aabb", "pages": [],
              "ss_layout": {"clock": {"x": 10, "y": 20}, "evil": {"x": 1}},
              "ss_colors": {"outtemp": "#aabbcc", "nope": "#ffffff"},
              "ss_boxes": {"clock": "junk"},
              "ss_bg": {"photo": "", "color": "#0a141e"},
              "ss_junk": {"x": 1}}
    import asyncio as _aio
    _aio.run(app.save_design(design))
    saved_design = app.designs["aabb"]
    assert saved_design["ss_layout"] == {"clock": {"x": 10, "y": 20}}
    assert saved_design["ss_colors"] == {"outtemp": "#aabbcc"}
    assert "ss_boxes" not in saved_design          # junk -> dropped
    assert saved_design["ss_bg"] == {"photo": "", "color": "#0a141e"}
    assert "ss_junk" not in saved_design


def test_edge_positions_reach_the_margins(tmp_path):
    """P522e (user: the elements stop short of the right margin while the
    sun icon touches it): the clamp uses the HUGGED sizes — the clock can
    now sit flush against the right edge and the save keeps it there."""
    import tempfile, os
    root = tempfile.mkdtemp()
    os.symlink(REPO / "engine", os.path.join(root, "nspanel_core_engine"))
    # the layout clamp with the measured sizes: the clock (NotoSans64,
    # hugged 204 wide — P604: the widest "88:88 PM") may reach
    # x = 480-204 = 276
    kit = str(KIT)
    sizes = display.ss_measure_comps(kit, {}, str(REPO / "engine"))
    assert sizes.get("curTime", {}).get("w") == 204, sizes.get("curTime")
    out = display.normalize_ss_layout(kit, {"clock": {"x": 276, "y": 0}}, sizes)
    assert out["clock"]["x"] == 276, out
    # without the sizes the old kit-bbox clamp still guards (safety net)
    out2 = display.normalize_ss_layout(kit, {"clock": {"x": 359, "y": 0}})
    assert out2["clock"]["x"] == 280, out2
    # the sizes-driven clamp guards the WIDER hug: 359 would overflow
    out3 = display.normalize_ss_layout(kit, {"clock": {"x": 359, "y": 0}}, sizes)
    assert out3["clock"]["x"] == 276, out3
    # the BAKE honours the edge position: the compiled curTime's right
    # edge = the page's right edge
    design = {"mac": "aabb", "pages": [],
              "ss_layout": {"clock": {"x": 276, "y": 0}}}
    proj = tmp_path / "p"
    display.generate_project(design, {}, kit, str(proj),
                             engine_dir=str(REPO / "engine"))
    comps = _read_comps(proj / "pages" / "screensaver.page.toml")
    assert comps["curTime"]["x"] + comps["curTime"]["w"] == 480
    assert comps["curTime"]["y"] >= 0
