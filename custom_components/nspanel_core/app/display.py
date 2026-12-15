"""NSPanel Core — the display engine (P505).

THE PIPELINE: the design (the pages, the tiles, the photos) → the HMI
project generation (the declarative TOML pages in the kit's format) →
the compile (the vendored nxwright, the subprocess) → the per-panel TFT
served for the explicit update → the live statements (the values, the
labels) → the touch routing (the Nextion 0x65 frames → the entities).

The page format is the kit's declarative TOML (room.page.toml/
home.page.toml are the reference layouts). The touch map = the component
ORDER in the generated TOML (the Nextion assigns the ids in order; the
0x65 frame carries the page + the component index).
"""
from __future__ import annotations

import json
import logging
import os
import pathlib
import re
import shutil
import subprocess
import sys

_LOGGER = logging.getLogger(__name__)

# the tile grid on a dash page: 2 columns x 2 rows (the 480x320 panel,
# the kit's button geometry scaled: the room page's 210x96 buttons)
TILE_COLS, TILE_ROWS = 2, 2
TILES_PER_PAGE = TILE_COLS * TILE_ROWS
PAGE_W, PAGE_H = 480, 320
TILE_W, TILE_H = 210, 96
TILE_XS = (20, 250)
TILE_YS = (60, 170)


def engine_dir(hass) -> str:
    return os.path.join(hass.config.config_dir, "nspanel_core_engine")


def kit_dir(hass) -> str:
    """The HMI kit: the runtime engine's copy, the in-tree fallback."""
    runtime = os.path.join(engine_dir(hass), "hmi_kit")
    if os.path.isdir(runtime):
        return runtime
    return os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "engine", "hmi_kit")


def dashboards_dir(hass) -> str:
    d = os.path.join(hass.config.path(""), "nspanel_core_dashboards")
    os.makedirs(d, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# the project generation: the design -> the HMI project (the tomls + the pics)
# ---------------------------------------------------------------------------

# P522: the FREE screensaver layout. The screensaver page's elements move as
# groups (the kit's authored deltas inside a group are preserved); the
# positions bake into the generated HMI at Send — the panel's firmware moves
# nothing at runtime, the box corner IS the text corner (P377's left anchor).
SS_PAGE_W, SS_PAGE_H = 480, 320
SS_GROUPS: dict[str, list[str]] = {
    "clock": ["curTime"],
    "date": ["curDay"],
    "wx": ["wx_sun", "wx_cloud", "wx_rain", "wx_snow"],
    "outtemp": ["wOutTemp"],
    "roomtemp": ["wRoomTemp"],
    "forecast0": ["fDay0", "fMM0", "fSun0", "fCloud0", "fRain0", "fSnow0"],
    "forecast1": ["fDay1", "fMM1", "fSun1", "fCloud1", "fRain1", "fSnow1"],
    "forecast2": ["fDay2", "fMM2", "fSun2", "fCloud2", "fRain2", "fSnow2"],
    "forecast3": ["fDay3", "fMM3", "fSun3", "fCloud3", "fRain3", "fSnow3"],
    "forecast4": ["fDay4", "fMM4", "fSun4", "fCloud4", "fRain4", "fSnow4"],
}
# the weather text colours: the runtime payload never overrides them (it
# re-asserts only the clock/date), so they bake from the design at Send.
SS_COLOR_KEYS = ("outtemp", "roomtemp", "forecast")
# the text box colours (bco): every text element's box — over a colour
# background it matches it seamlessly; over a photo the user tunes it.
SS_BOX_KEYS = ("clock", "date", "outtemp", "roomtemp", "forecast0", "forecast1",
               "forecast2", "forecast3", "forecast4")  # P602: ALL the forecast rows

# the studio's size keys -> the real .zi font assets (the px ARE the font
# cell heights; bold is its own compiled font)
SS_PX = {"small": 24, "medium": 32, "large": 48, "xlarge": 64}
# P524 (the user: "FULL CUSTOMISATION!!!" — no presets, no fixed sizes):
# the text size is a FREE px value per element; the compile GENERATES the
# exact .zi font (from the vendored Noto Sans TTFs) for whatever the user
# typed, so any size 8..200 is a real asset, not a label.
_SS_FONT_RE = re.compile(r"^NotoSans(\d{2,3})(Bold)?$")


def _valid_ss_font(name) -> str | None:
    """A generated-or-kit font name carrying a legal size."""
    m = _SS_FONT_RE.match(str(name or ""))
    if not m:
        return None
    px = int(m.group(1))
    return str(name) if 8 <= px <= 200 else None

_ZI_FONTS: dict[str, object] = {}


def _load_zi_font(path: str, engine_dir: str | None):
    """nxwright's own reader over the compiled .zi — the SAME glyphs the
    panel draws, so the hug is exact. None when nxwright is not loadable
    here (the bake then keeps the kit's boxes)."""
    # P594b: THE IMPORT ISOLATION — the first try imports the engine's
    # nxwright with the engine NOT yet on sys.path: the partial package
    # then CACHES in sys.modules and every later import reuses it ("No
    # module named 'nxwright.project'") — the hug's measurement silently
    # died and the compiled pages kept the kit's geometry (the user's
    # clipped texts). The engine path goes in FIRST and a stale partial
    # package is purged before the import.
    if not engine_dir or not os.path.isdir(engine_dir):
        return None
    if engine_dir not in sys.path:
        sys.path.insert(0, engine_dir)
    sys.modules.pop("nxwright", None)
    try:
        from nxwright.project import zi_font
        from nxwright.project.device_settings import TextCodec
    except ImportError:
        return None
    try:
        return zi_font.decode_font(open(path, "rb").read()), TextCodec
    except Exception:
        return None


def _zi_measure(project: str, font_name: str, texts, engine_dir: str | None):
    """The exact drawn extents of the WIDEST of `texts` in the project's
    compiled .zi font: (width, ink_top, ink_bottom) — the glyphs' own
    advances AND the ink band (the rows that actually carry pixels), so the
    box can hug the INK with no dead headroom. (0, 0, 0) when unavailable."""
    if not _SS_FONT_RE.match(font_name):
        return 0, 0, 0
    path = os.path.join(project, "fonts", font_name + ".zi")
    if not os.path.isfile(path):
        return 0, 0, 0
    loaded = _ZI_FONTS.get(path)
    if loaded is None:
        loaded = _load_zi_font(path, engine_dir)
        if loaded is None:
            return 0, 0, 0
        _ZI_FONTS[path] = loaded
    font, TextCodec = loaded
    best_w, ink_top, ink_bot = 0, font.height, -1
    for text in texts:
        try:
            chars = font.characters_of(TextCodec(font.encoding).encode(text, "text"))
        except Exception:
            continue
        w = 0
        for c in chars:
            if c is None:
                continue
            w += c.advance
            cov = c.coverages()
            for r in range(font.height):
                if any(cov[r * c.width:(r + 1) * c.width]):
                    ink_top = min(ink_top, r)
                    break
            for r in range(font.height - 1, -1, -1):
                if any(cov[r * c.width:(r + 1) * c.width]):
                    ink_bot = max(ink_bot, r)
                    break
        best_w = max(best_w, w)
    if best_w <= 0 or ink_bot < 0:
        return 0, 0, 0
    return best_w, ink_top, ink_bot


def _ss_day_texts() -> list[str]:
    """Every date string the panel can show (%A %d %B): the longest one
    defines the date box."""
    import calendar
    return [f"{wd} {d} {m}"
            for wd in calendar.day_name for d in range(1, 32)
            for m in calendar.month_name[1:]]

def ss_hug_texts(style: dict | None = None) -> dict[str, list[str]]:
    """The realistic longest strings per screensaver text comp — what the
    box must fit (P522b). The user's own overrides ride the style."""
    style = style if isinstance(style, dict) else {}
    overrides = [str(style.get(k, "") or "") for k in ("outside_override", "room_override")]
    temp_texts = ["--", "88.8°", "-99.9°", "100°", "88.88°"] + [o for o in overrides if o]
    wind_texts = ["--", "88 km/h", "8.8 m/s", "100 km/h"]
    prepro_texts = ["--", "88%", "100%"]
    sunrise_texts = ["--", "88:88", "00:00"]
    # the forecast rows: the day name and the max/min sit side by side on
    # ONE line; the manager publishes 3-char day names
    day_texts = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    mm_texts = ["88°/88°", "-88°/-88°", "88.8°/88.8°", "100%/2mm"]
    return {
        "curTime": ["88:88", "21:36", "00:00", "88:88 PM"],
        "curDay": _ss_day_texts(),
        "wOutTemp": temp_texts,
        "wRoomTemp": temp_texts,
        "fDay0": day_texts, "fDay1": day_texts, "fDay2": day_texts,
        "fDay3": day_texts, "fDay4": day_texts,
        "fMM0": mm_texts, "fMM1": mm_texts, "fMM2": mm_texts,
        "fMM3": mm_texts, "fMM4": mm_texts,
        "wWind": wind_texts, "wPrepro": prepro_texts,
        "wSunrise": sunrise_texts, "wSunset": sunrise_texts,
    }


# P524: the FREE per-element text sizes (design px, 8..200) — the defaults
# are the kit's compiled sizes, so a design without ss_sizes behaves as before
SS_SIZE_KEYS = ("clock", "date", "outtemp", "roomtemp", "forecast")
SS_SIZE_DEFAULTS = {"clock": 64, "date": 24, "outtemp": 64, "roomtemp": 24,
                    "forecast": 24}
KIT_FONT_NAMES = ("NotoSans24", "NotoSans24Bold", "NotoSans32", "NotoSans32Bold",
                  "NotoSans48", "NotoSans48Bold", "NotoSans64", "NotoSans64Bold")


def ss_sizes(design: dict) -> dict:
    """The design's FREE text sizes (px): the user-typed integers, clamped
    8..200; an element without one keeps the kit's compiled size."""
    raw = design.get("ss_sizes") if isinstance(design.get("ss_sizes"), dict) else {}
    out = {}
    for k in SS_SIZE_KEYS:
        try:
            v = int(raw.get(k))
        except (TypeError, ValueError):
            v = None
        out[k] = max(8, min(200, v)) if v is not None else SS_SIZE_DEFAULTS[k]
    return out


# P526b (the user: the clock had no customisation beside the size): the
# per-element FONT STYLE — the curated typefaces, all compiled from the
# vendored Noto TTFs at Send, any px
SS_FAMILIES = {"sans": "NotoSans", "display": "NotoSansDisplay", "serif": "NotoSerif"}
SS_FAMILY_TTF = {
    "sans": ("NotoSans-Regular.ttf", "NotoSans-Bold.ttf"),
    "display": ("NotoSansDisplay-Regular.ttf", "NotoSansDisplay-Bold.ttf"),
    "serif": ("NotoSerif-Regular.ttf", "NotoSerif-Bold.ttf"),
}


def ss_font_name(px: int, bold: bool = False, family: str = "sans") -> str:
    fam = SS_FAMILIES.get(str(family or "sans"), "NotoSans")
    return f"{fam}{int(px)}" + ("Bold" if bold else "")


def ss_font_plan(sizes: dict, clock_bold: bool = False,
                 date_bold: bool = False,
                 families: dict | None = None) -> tuple[list, dict]:
    """The font assets the compile needs, in a DETERMINISTIC order — the
    runtime style's font ids are positions in [the kit's 8 fonts] + [this
    plan], so the hub (the wire) and the bake (the project's app.toml) must
    enumerate identically. Returns (the extra fonts beyond the kit's eight
    as [(name, px, bold), ...], {element: font_id})."""
    fams = families if isinstance(families, dict) else {}
    extra: list[tuple[str, int, bool]] = []
    ids: dict[str, int] = {}
    for key, px, bold in (("clock", sizes["clock"], bool(clock_bold)),
                          ("date", sizes["date"], bool(date_bold)),
                          ("outtemp", sizes["outtemp"], False),
                          ("roomtemp", sizes["roomtemp"], False),
                          ("forecast", sizes["forecast"], False)):
        name = ss_font_name(px, bold, fams.get(key, "sans"))
        if name in KIT_FONT_NAMES:
            ids[key] = KIT_FONT_NAMES.index(name)
            continue
        hit = next((i for i, (n, _p, _b) in enumerate(extra) if n == name), None)
        if hit is None:
            extra.append((name, px, bold))
            hit = len(extra) - 1
        ids[key] = len(KIT_FONT_NAMES) + hit
    return extra, ids


def ss_generate_fonts(project: str, sizes: dict, clock_bold: bool = False,
                      date_bold: bool = False, engine_dir: str | None = None,
                      families: dict | None = None,
                      extra_specs: list | None = None) -> dict:
    """P524: generate the exact-size .zi fonts into the COMPILED project for
    every element whose size is not one of the kit's eight — from the
    vendored Noto TTFs via nxwright (no internet, no Nextion Editor).
    Registers them in the project's app.toml font list (the kit's eight
    stay at ids 0..7; the extras append in the plan's order). Returns the
    font-id map for the runtime wire. P526b: the per-element FONT STYLE
    (sans/display/serif); the custom text elements ride extra_specs
    ([(name, px, bold, family), ...]) after the plan's fonts."""
    extra, ids = ss_font_plan(sizes, clock_bold, date_bold, families)
    specs = [(n, px, bold) for n, px, bold in extra]
    for spec in (extra_specs or []):
        name, px, bold, family = (list(spec) + ["sans"])[:4]
        if name not in [s[0] for s in specs]:
            specs.append((name, int(px), bool(bold), family))
    if not specs:
        return ids
    ttf_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "www")
    eng = engine_dir or pathlib.Path(__file__).resolve().parents[3] / "engine"
    if not os.path.isdir(str(eng)):
        eng = str(pathlib.Path(__file__).resolve().parents[3] / "engine")
    fontdir = os.path.join(project, "fonts")
    os.makedirs(fontdir, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(eng) + os.pathsep + env.get("PYTHONPATH", "")
    import subprocess
    for spec in specs:
        name, px, bold = spec[0], spec[1], spec[2]
        family = (spec[3] if len(spec) > 3 else "sans") or "sans"
        reg, boldttf = SS_FAMILY_TTF.get(family, SS_FAMILY_TTF["sans"])
        target = os.path.join(fontdir, name + ".zi")
        ttf = os.path.join(ttf_dir, boldttf if bold else reg)
        if not os.path.isfile(ttf):
            continue  # the vendored typeface is gone — keep the kit's size
        subprocess.run([sys.executable, "-m", "nxwright", "font", str(project),
                        ttf, str(px), "--name", name],
                       check=False, env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not os.path.isfile(target):
            continue  # the generation failed — keep the kit's size for this one
    # the registry: the kit's eight first, then the generated ones that exist
    app_toml = os.path.join(project, "app.toml")
    text = open(app_toml, encoding="utf-8").read()
    m = re.search(r"fonts = \[[^\]]*\]", text)
    have = re.findall(r'"(Noto\w+)"', m.group(0)) if m else []
    names = list(have)
    for spec in specs:
        name = spec[0]
        if os.path.isfile(os.path.join(fontdir, name + ".zi")) and name not in names:
            names.append(name)
    block = "fonts = [\n" + "".join(f'    "{n}",\n' for n in names) + "]"
    text = re.sub(r"fonts = \[[^\]]*\]", block, text, count=1)
    open(app_toml, "w", encoding="utf-8").write(text)
    return ids


def ss_measure_comps(project: str, style: dict | None = None,
                     engine_dir: str | None = None,
                     style_overrides: bool = True) -> dict[str, dict]:
    """The HUGGED geometry per screensaver TEXT comp: {name: {w, ink_top,
    ink_bot}} measured with the comp's OWN compiled .zi font (the Send-time
    style's clock/date fonts when given). The clamp and the hug both use
    this — the editor's limits then match the panel exactly."""
    style = style if isinstance(style, dict) else {}
    hugs = ss_hug_texts(style)
    out: dict[str, dict] = {}
    comps = _kit_ss_comps(project)
    for name, texts in hugs.items():
        comp = comps.get(name, {})
        font = str(comp.get("font", "") or "")
        # the Send/save-time style's fonts override the comp's kit font —
        # EXCEPT when the comp already carries a GENERATED free-size font
        # (the P524 designs: the comp's font IS the size the panel shows)
        if style_overrides:
            if name in ("curTime", "curAMPM") and style.get("clock_font"):
                font = str(style["clock_font"])
            elif name == "curDay" and style.get("date_font"):
                font = str(style["date_font"])
        w, ink_top, ink_bot = _zi_measure(project, font, texts, engine_dir)
        if w > 0:
            entry = {"w": w, "ink_top": ink_top, "ink_bot": ink_bot}
            # P594c: the font's FULL cell height — the box must hold the
            # glyphs from the box's top (the panel draws the full cell)
            comp_font = _kit_ss_comps(project).get(name, {}).get("font", "")
            m = _SS_FONT_RE.match(str(comp_font))
            if m:
                entry["cell"] = int(m.group(1))
            out[name] = entry
    return out


def _kit_ss_comps(kit: str) -> dict[str, dict]:
    """The kit's screensaver page components (name -> {x, y, w, h}) — the
    DEFAULT geometry. Parsed from the kit's own toml so the code never
    drifts from the compiled page."""
    comps: dict[str, dict] = {}
    cur: dict = {}
    path = os.path.join(kit, "pages", "screensaver.page.toml")
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line.startswith("[[component]]"):
            if cur.get("name"):
                comps[cur["name"]] = cur
            cur = {}
        elif "=" in line and cur is not None and line[0].isalpha():
            key, _, val = line.partition("=")
            key = key.strip()
            if key in ("name",):
                cur[key] = val.strip().strip('"')
            elif key == "font":
                cur[key] = val.strip().strip('"')
            elif key in ("x", "y", "w", "h"):
                try:
                    cur[key] = int(val.strip())
                except ValueError:
                    pass
    if cur.get("name"):
        comps[cur["name"]] = cur
    return comps


def ss_group_bbox(kit: str, group: str) -> tuple[int, int, int, int]:
    """The group's bounding box in kit coords: (min_x, min_y, max_x, max_y)
    over every component in the group (inclusive of the w/h)."""
    comps = _kit_ss_comps(kit)
    xs, ys, xe, ye = [], [], [], []
    for name in SS_GROUPS.get(group, []):
        c = comps.get(name)
        if not c or "x" not in c:
            continue
        xs.append(c["x"]); ys.append(c["y"])
        xe.append(c["x"] + c.get("w", 0)); ye.append(c["y"] + c.get("h", 0))
    if not xs:
        return (0, 0, SS_PAGE_W, SS_PAGE_H)
    return (min(xs), min(ys), max(xe), max(ye))


def normalize_ss_layout(kit: str, layout,
                        sizes: dict[str, dict] | None = None) -> dict[str, dict]:
    """The design's ss_layout -> the validated {group: {x, y}}: closed keys,
    integer coords, each group's anchor clamped so EVERY component in the
    group stays on the 480x320 page. P522e: `sizes` carries the HUGGED
    text-comp geometry (ss_measure_comps) — the clamp then uses the real
    box sizes, so elements can reach the screen margins exactly like the
    pictures can; without it the kit's authored (wider) boxes apply."""
    comps = _kit_ss_comps(kit)
    sizes = sizes if isinstance(sizes, dict) else {}
    out: dict[str, dict] = {}
    raw = layout if isinstance(layout, dict) else {}
    for group, names in SS_GROUPS.items():
        pos = raw.get(group)
        if not isinstance(pos, dict):
            continue
        try:
            x = int(pos.get("x", 0)); y = int(pos.get("y", 0))
        except (TypeError, ValueError):
            continue
        anchor = comps.get(names[0]) if names else None
        if not anchor or "x" not in anchor:
            continue
        # the design stores the group's ANCHOR; the clamp bounds the DELTA
        # (every comp of the group stays inside the page, in its REAL size:
        # the text comps' hugged boxes shifted by their ink headroom)
        min_dx = min_dy = -(1 << 30)
        max_dx = max_dy = 1 << 30
        for name in names:
            c = comps.get(name)
            if not c or "x" not in c:
                continue
            m = sizes.get(name)
            if m:
                w, yshift, h = m["w"], m["ink_top"], m["ink_bot"] - m["ink_top"] + 1
            else:
                w, yshift, h = c.get("w", 0), 0, c.get("h", 0)
            min_dx = max(min_dx, -c["x"])
            min_dy = max(min_dy, -(c["y"] + yshift))
            max_dx = min(max_dx, SS_PAGE_W - (c["x"] + w))
            max_dy = min(max_dy, SS_PAGE_H - (c["y"] + yshift + h))
        dx = max(min_dx, min(max_dx, x - anchor["x"]))
        dy = max(min_dy, min(max_dy, y - anchor["y"]))
        out[group] = {"x": anchor["x"] + dx, "y": anchor["y"] + dy}
    return out


def mode_wire(mode: str) -> str:
    """The screensaver mode -> the firmware's wire value (mqtt.cpp consumes
    exactly two: with_background / no_screensaver). The old 'clock'/'photo'
    strings were silently 'enabled' — blank never disabled anything."""
    return "no_screensaver" if mode == "blank" else "with_background"


# P523 (the user: "weather can be found automatically from HA integration"):
# the HA weather condition -> the firmware's icon vocabulary
# (screensaver_parse.cpp reads substrings: sunny/partly -> sun, snow -> snow,
# rain/sleet/thunder -> rain, everything else -> cloud).
WX_CONDITION_MAP = {
    "clear-night": "sunny", "sunny": "sunny",
    "partlycloudy": "partlycloudy_day",
    "cloudy": "cloudy", "fog": "fog",
    "windy": "cloudy", "windy-variant": "cloudy", "exceptional": "cloudy",
    "rainy": "rainy", "pouring": "rainy",
    "snowy": "snowy", "snowy-rainy": "sleet", "hail": "sleet", "sleet": "sleet",
    "lightning": "thunderstorm", "lightning-rainy": "thunderstorm",
}


def _fnum(v):
    try:
        return round(float(v), 1)
    except (TypeError, ValueError):
        return None


def _highlow(row: dict) -> str:
    """'high°/low°' from a forecast row; the low alone falls back."""
    hi, lo = _fnum(row.get("temperature")), _fnum(row.get("templow"))
    if hi is None:
        return ""
    return f"{hi:g}°/{lo:g}°" if lo is not None else f"{hi:g}°"


def weather_payload(state, forecast=None) -> dict | None:
    """The retained nspanel/status/weather payload — the firmware's contract
    (screensaver_parse.cpp: the top-level icon/temp/wind/prepro/sunrise/
    sunset/maxmin + the forecast rows day/maxmin/icon, ≤5 rows, every text
    ≤24 chars on the wire). None when the state carries nothing usable."""
    if state is None:
        return None
    cond = str(state.state or "").lower()
    if cond in ("", "unknown", "unavailable"):
        return None
    a = state.attributes
    payload: dict = {"icon": WX_CONDITION_MAP.get(cond, "cloudy")}
    from homeassistant.util import dt as dt_util
    t = _fnum(a.get("temperature"))
    if t is not None:
        payload["temp"] = f"{t:g}°C"
    w = _fnum(a.get("wind_speed"))
    if w is not None:
        payload["wind"] = f"{w:g} {a.get('wind_speed_unit') or 'km/h'}"
    pp = a.get("precipitation_probability")
    if isinstance(pp, (int, float)) and not isinstance(pp, bool):
        payload["prepro"] = f"{int(pp)}%"
    for key, out in (("sunrise", "sunrise"), ("sunset", "sunset")):
        raw = a.get(key)
        if not raw:
            continue
        try:
            d = dt_util.parse_datetime(raw) if isinstance(raw, str) else raw
            payload[out] = d.strftime("%H:%M")
        except (TypeError, ValueError):
            pass
    rows_src = forecast if forecast is not None else a.get("forecast")
    rows = [r for r in (rows_src or []) if isinstance(r, dict)]
    if rows:
        mm = _highlow(rows[0])
        if mm:
            payload["maxmin"] = mm
        if "prepro" not in payload:
            pp0 = rows[0].get("precipitation_probability")
            if isinstance(pp0, (int, float)) and not isinstance(pp0, bool):
                payload["prepro"] = f"{int(pp0)}%"
    fc = []
    for r in rows[:5]:
        day, dt_raw = "", r.get("datetime")
        if dt_raw:
            try:
                d = dt_util.parse_datetime(dt_raw) if isinstance(dt_raw, str) else dt_raw
                day = d.strftime("%a")[:5]
            except (TypeError, ValueError):
                pass
        mm = _highlow(r)
        if not day and not mm and not r.get("condition"):
            continue
        fc.append({"day": day, "maxmin": mm,
                   "icon": WX_CONDITION_MAP.get(str(r.get("condition") or "").lower(), "cloudy")})
    if fc:
        payload["forecast"] = fc
    return payload


def clock_payloads(now, twelve_hour: bool = False) -> tuple[str, str, str]:
    """The three strings the panel's firmware writes to the screensaver
    (nspanel/status/{time,date,ampm}): the raw display strings. The AM/PM
    slot stays empty on the 24-hour clock (the firmware hides it).
    P603: twelve_hour=True returns the 12-hour string ("3:30", the
    leading zero stripped) — the app publishes BOTH formats and the
    panel's firmware picks by its own clock_12h switch."""
    # P604: the 12H time string INTEGRATES its own " PM" — one element,
    # one box, no separate AM/PM comp chasing the clock (the user)
    if twelve_hour:
        return (f"{now:%I:%M}".lstrip("0") + f" {now:%p}",
                f"{now:%A} {now.day} {now:%B}", "")
    return (f"{now:%H:%M}", f"{now:%A} {now.day} {now:%B}", "")

def _hex_color(val, default="#0d1016"):
    """The user's color field: any #rgb/#rrggbb; junk falls back."""
    s = str(val or "").strip().lower()
    if re.fullmatch(r"#?[0-9a-f]{3}", s):
        s = "#" + "".join(c * 2 for c in s.lstrip("#"))
    if re.fullmatch(r"#[0-9a-f]{6}", s):
        return s
    return default


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _lighten(hex_color: str, amount: float = 0.22) -> str:
    r, g, b = _rgb(hex_color)
    f = lambda c: min(255, int(c + (255 - c) * amount))
    return f"#{f(r):02x}{f(g):02x}{f(b):02x}"


def _round_rect_png(size: tuple[int, int], fill: str, corner_fill: str,
                    radius: int = 14, out_path: str = "") -> str:
    """P514: the generated tile/page art — the user's color, the rounded
    corners blended into the page's own background color (the kit's pics
    bake the corners the same way, RGB no alpha)."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, corner_fill)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius=radius,
                        fill=fill)
    img.save(out_path, "PNG")
    return os.path.basename(out_path)


def _solid_png(size: tuple[int, int], color: str, out_path: str = "") -> str:
    from PIL import Image
    Image.new("RGB", size, color).save(out_path, "PNG")
    return os.path.basename(out_path)


def _place_tiles(tiles: list[dict]) -> list[tuple[int, int, int, int] | None]:
    """P514: the span packer — each tile may span 1..2 slots wide/tall on
    the 2x2 slot grid; the greedy scan in the tile order; the overflow
    wraps to the next free spot; nothing overlaps, nothing off-grid.
    Returns one entry per input tile (None = does not fit — the caller
    decides; window_chunks() never lets that happen)."""
    slots = [[False] * TILE_COLS for _ in range(TILE_ROWS)]
    out = []
    for tile in tiles:
        w = max(1, min(2, int(tile.get("w", 1) or 1)))
        h = max(1, min(2, int(tile.get("h", 1) or 1)))
        placed = None
        for row in range(TILE_ROWS):
            for col in range(TILE_COLS):
                if all(col + dc < TILE_COLS and row + dh < TILE_ROWS and
                       not slots[row + dh][col + dc]
                       for dh in range(h) for dc in range(w)):
                    for dh in range(h):
                        for dc in range(w):
                            slots[row + dh][col + dc] = True
                    placed = (col, row, w, h)
                    break
            if placed:
                break
        if placed is None:
            out.append(None)  # does not fit — window_chunks() carries it
            continue
        col, row, w, h = placed
        x = TILE_XS[0] + col * (TILE_W + (TILE_XS[1] - TILE_XS[0] - TILE_W))
        y = TILE_YS[0] + row * (TILE_H + (TILE_YS[1] - TILE_YS[0] - TILE_H))
        wpx = w * TILE_W + (w - 1) * (TILE_XS[1] - TILE_XS[0] - TILE_W)
        hpx = h * TILE_H + (h - 1) * (TILE_YS[1] - TILE_YS[0] - TILE_H)
        out.append((x, y, wpx, hpx))
    return out


def _popup_comps(gi: int, cap: dict, entity_id: str, friendly: str,
                 photos_dir: str, corner: str, window_w: int = 480,
                 materialize: bool = True):
    """P571 PHASE 2: THE POPUP (Rule 1) — the components for ONE complex
    card, baked HIDDEN into its dash window: press the card -> the app
    shows them IN PLACE (the firmware's vis command), the dashboard stays.
    The names: pp{gi}* — never colliding with the dash's b1..b4/t1..t4.
    Returns (components, controls, values, names)."""
    pre = f"pp{gi}"
    comps: list[str] = []
    controls: dict[int, dict] = {}
    values: dict[str, str] = {}
    names: list[str] = []
    kind = cap.get("kind")
    label = _iso(str(friendly or entity_id))[:20].replace('"', "").replace("\\", "")

    def hs(cid, x, y, w, h, action=None):
        comps.append(_ctl_hotspot(cid, x, y, w, h))
        if action:
            controls[len(comps) - 1] = action

    def tx(cid, txt, x, y, w, hgt, pco=_CTL_TEXT_CO):
        # P572b: bco = the popup's own fill (15,21,32) — an empty bco is a
        # compile error ("bco must be a colour") and the text must blend
        # into the popup, not sit on a dark box
        comps.append(_ctl_text(cid, txt, x, y, w, hgt, pco=pco, bco="#0f1520"))
        values[cid] = cid

    # the popup bg: the cyan border rect + the dark fill (the generated
    # arts; materialize=False = the map-builder pass — the same counts,
    # names and controls, no PNG writes)
    def _art(w_h, col, fname):
        if not materialize:
            return fname
        return _round_rect_png(w_h, col, corner,
                               out_path=os.path.join(photos_dir, fname))[:-4]
    comps.append(_ctl_pic(f"{pre}bg2", _art((430, 245), (57, 200, 232),
                   f"{pre}_bd.png"), 25, 40, 430, 245))
    comps.append(_ctl_pic(f"{pre}bg", _art((422, 237), (15, 21, 32),
                   f"{pre}_bf.png"), 29, 44, 422, 237))
    names += [f"{pre}bg2", f"{pre}bg"]
    # the name text + the ✕ close — P586 (the user: "remove the countdown
    # from there (again, useless text!!!!!)"): the countdown TEXT is gone;
    # the popup still closes itself after 15s (behaviour, not text)
    tx(f"{pre}nm", label, 40, 52, 280, 30)
    names.append(f"{pre}nm")
    hs(f"{pre}x", 410, 48, 36, 32, {"__close": True})
    names.append(f"{pre}x")
    # the outside strip closes too
    hs(f"{pre}out", 0, 0, 480, 36, {"__close": True})
    names.append(f"{pre}out")

    if kind == "light":
        # the power: the dual-state art
        comps.append(f'''[[component]]
name = "{pre}pw"
type = "dual-state-button"
sendkey = 3
txt = "POWER"
txt_maxl = 10
x = 40
y = 92
w = 170
h = 76
pic = "btn_off"
pic2 = "btn_on"''')
        controls[len(comps) - 1] = {"service": "light.toggle"}
        values[f"{pre}pw"] = f"{pre}pw"
        names.append(f"{pre}pw")
        if cap.get("dim"):
            comps.append(_ctl_pic(f"{pre}mnp", "btn_minus", 230, 96, 50, 50))
            hs(f"{pre}mn", 230, 96, 50, 50, {"service": "light.turn_on",
                "data": {"brightness_step_pct": -10}})
            comps.append(_ctl_text(f"{pre}br", "", 290, 96, 60, 50))
            values[f"{pre}br"] = f"{pre}br"
            comps.append(_ctl_pic(f"{pre}plp", "btn_plus", 360, 96, 50, 50))
            hs(f"{pre}pl", 360, 96, 50, 50, {"service": "light.turn_on",
                "data": {"brightness_step_pct": 10}})
            names += [f"{pre}mnp", f"{pre}mn", f"{pre}br", f"{pre}plp", f"{pre}pl"]
        rowy = 200
        swatches = list(_SWATCHES)
        if not cap.get("rgb") and cap.get("ct"):
            swatches = [("sw_warm", {"color_temp": 430}), ("sw_white", {"color_temp": 250})]
        if cap.get("rgb") or cap.get("ct"):
            sx = 40
            for k, (pic, data) in enumerate(swatches):
                if pic == "sw_warm" and not cap.get("ct"):
                    data = {"rgb_color": [255, 184, 112]}
                comps.append(_ctl_pic(f"{pre}s{k}p", pic, sx, rowy, 55, 55))
                hs(f"{pre}s{k}", sx, rowy, 55, 55, {"service": "light.turn_on", "data": dict(data)})
                names += [f"{pre}s{k}p", f"{pre}s{k}"]
                sx += 62

    elif kind == "climate":
        comps.append(_ctl_pic(f"{pre}mnp", "btn_minus", 40, 92, 60, 60))
        hs(f"{pre}mn", 40, 92, 60, 60, {"service": "climate.set_temperature",
            "relative": "temp", "step": -float(cap.get("step") or 0.5),
            "min": float(cap.get("min") or 7), "max": float(cap.get("max") or 35)})
        comps.append(_ctl_text(f"{pre}tg", "", 120, 92, 200, 60))
        values[f"{pre}tg"] = f"{pre}tg"
        comps.append(_ctl_pic(f"{pre}plp", "btn_plus", 340, 92, 60, 60))
        hs(f"{pre}pl", 340, 92, 60, 60, {"service": "climate.set_temperature",
            "relative": "temp", "step": float(cap.get("step") or 0.5),
            "min": float(cap.get("min") or 7), "max": float(cap.get("max") or 35)})
        names += [f"{pre}mnp", f"{pre}mn", f"{pre}tg", f"{pre}plp", f"{pre}pl"]
        mx = 40
        for k, m in enumerate([x for x in (cap.get("modes") or []) if x != "off"][:3]):
            comps.append(_ctl_pic(f"{pre}md{k}p", "btn_scenes", mx, 180, 100, 40))
            comps.append(_ctl_text(f"{pre}md{k}", m.upper(), mx, 186, 100, 28))
            hs(f"{pre}md{k}h", mx, 180, 100, 40, {"service": "climate.set_hvac_mode",
                "data": {"hvac_mode": m}})
            names += [f"{pre}md{k}p", f"{pre}md{k}", f"{pre}md{k}h"]
            mx += 110
        comps.append(_ctl_text(f"{pre}cu", "", 40, 60, 200, 26, pco=_CTL_DIM_CO))
        values[f"{pre}cu"] = f"{pre}cu"

    elif kind == "cover":
        mx = 40
        for k, (lbl, act) in enumerate((("OPEN", {"service": "cover.open_cover"}),
                                        ("STOP", {"service": "cover.stop_cover"}),
                                        ("CLOSE", {"service": "cover.close_cover"}))):
            comps.append(_ctl_pic(f"{pre}cv{k}p", "btn_scenes", mx, 92, 120, 44))
            comps.append(_ctl_text(f"{pre}cv{k}", lbl, mx, 100, 120, 30))
            hs(f"{pre}cv{k}h", mx, 92, 120, 44, act)
            names += [f"{pre}cv{k}p", f"{pre}cv{k}", f"{pre}cv{k}h"]
            mx += 130
        comps.append(_ctl_text(f"{pre}ps", "", 40, 150, 300, 34))
        values[f"{pre}ps"] = f"{pre}ps"
        if cap.get("position"):
            comps.append(_ctl_pic(f"{pre}mnp", "btn_minus", 100, 196, 50, 50))
            hs(f"{pre}mn", 100, 196, 50, 50, {"service": "cover.set_cover_position",
                "relative": "position", "step": -10})
            comps.append(_ctl_pic(f"{pre}plp", "btn_plus", 330, 196, 50, 50))
            hs(f"{pre}pl", 330, 196, 50, 50, {"service": "cover.set_cover_position",
                "relative": "position", "step": 10})
            names += [f"{pre}mnp", f"{pre}mn", f"{pre}plp", f"{pre}pl"]

    elif kind == "fan":
        mx = 40
        for k, (lbl, act) in enumerate((("OFF", {"service": "fan.turn_off"}),
                                        ("50%", {"service": "fan.turn_on", "data": {"percentage": 50}}),
                                        ("100%", {"service": "fan.turn_on", "data": {"percentage": 100}}))):
            comps.append(_ctl_pic(f"{pre}fn{k}p", "btn_scenes", mx, 100, 120, 44))
            comps.append(_ctl_text(f"{pre}fn{k}", lbl, mx, 108, 120, 30))
            hs(f"{pre}fn{k}h", mx, 100, 120, 44, act)
            names += [f"{pre}fn{k}p", f"{pre}fn{k}", f"{pre}fn{k}h"]
            mx += 130
        comps.append(_ctl_text(f"{pre}st", "", 40, 160, 300, 34))
        values[f"{pre}st"] = f"{pre}st"

    return comps, controls, values, names


def popup_specs(design: dict, capabilities: dict) -> list[dict]:
    """P571 PHASE 3: the popup specs for the touch map — the same
    _popup_comps the bake runs (materialize=False: no PNG writes), the
    same sorted order, so the component indices match the baked pages
    exactly. Returns [{window, gi, pre, n_comps, controls, values,
    names, entity_id, cap}] in bake order."""
    pages = design.get("pages", []) or []
    if not pages or not capabilities:
        return []
    out = []
    for (wi, gi), spec in sorted(_popup_registry(design, capabilities).items()):
        cap = spec["cap"]
        friendly = _iso(str(cap.get("name") or spec["entity_id"]))
        pcomps, pcontrols, pvalues, pnames = _popup_comps(
            gi, cap, spec["entity_id"], friendly, None, "",
            materialize=False)
        out.append({"window": wi, "gi": gi, "pre": f"pp{gi}",
                    "n_comps": len(pcomps), "controls": pcontrols,
                    "values": pvalues, "names": pnames,
                    "entity_id": spec["entity_id"], "cap": cap})
    return out


def popup_value_statements(gi: int, cap: dict, state) -> list[str]:
    """P571 PHASE 3: the popup's live values as dash statements — the
    pp{gi}-prefixed objects, ON the dashboard page while the popup is
    open."""
    pre = f"pp{gi}"
    out = []
    attrs = state.attributes if state else {}
    st = (state.state if state else "unavailable") or "unavailable"
    kind = cap.get("kind")
    if kind == "light":
        on = st == "on"
        out.append(f"{pre}pw.val=" + ("1" if on else "0"))
        bri = attrs.get("brightness")
        label = "ON" if on else "OFF"
        pct = f"{round(int(bri) * 100 / 255)}%" if bri is not None else ""
        out.append(f'{pre}br.txt="{_dash_text(" · ".join(x for x in (label, pct) if x))}"')
    elif kind == "climate":
        cur = attrs.get("current_temperature")
        tgt = attrs.get("temperature")
        out.append(f'{pre}cu.txt="{_dash_text("NOW " + str(cur) + "°" if cur is not None else "NOW --°")}"')
        out.append(f'{pre}tg.txt="{_dash_text(str(tgt) + "°" if tgt is not None else "--°")}"')
    elif kind == "cover":
        pos = attrs.get("current_position")
        pos_s = f"{round(float(pos))}" if pos not in (None, "unknown", "unavailable") else "--"
        out.append(f'{pre}ps.txt="{_dash_text("POSITION " + pos_s + "%")}"')
    elif kind == "fan":
        pct = attrs.get("percentage")
        pct_s = f"{round(float(pct))}%" if pct not in (None, "unknown", "unavailable") else ("OFF" if st != "on" else "ON")
        out.append(f'{pre}st.txt="{_dash_text(pct_s)}"')
    return out


def _popup_registry(design: dict, capabilities: dict) -> dict:
    """P571 PHASE 2: the popup registry — which windows get which popup
    comps. Pure: the generator bakes from it and the touch map rebuilds
    it, so they can never drift. Returns {(window_idx, gi): spec}."""
    pages = design.get("pages", [])
    if not pages or not capabilities:
        return {}
    out = {}
    for wi, chunk in enumerate(window_chunks(pages[0].get("tiles", []) or [])):
        for gi, tile in chunk:
            cap = capabilities.get(gi)
            if not cap:
                continue
            out[(wi, gi)] = {"gi": gi, "cap": cap, "entity_id": tile.get("entity_id", "")}
    return out


def window_chunks(tiles: list[dict]) -> list[list[tuple[int, dict]]]:
    """P549: the CARRY-AWARE windowing — the tiles flow into the windows of
    4 slots (the 2x2 grid each); a tile that does not fit the current
    window's free slots carries to the next window, so NOTHING is ever
    dropped. Returns [[(global_index, tile), ...], ...] — at least one
    (possibly empty) window."""
    windows: list[list[tuple[int, dict]]] = []
    cur: list[tuple[int, dict]] = []
    slots = [[False] * TILE_COLS for _ in range(TILE_ROWS)]
    for gi, tile in enumerate(tiles):
        w = max(1, min(2, int(tile.get("w", 1) or 1)))
        h = max(1, min(2, int(tile.get("h", 1) or 1)))
        placed = None
        for row in range(TILE_ROWS):
            for col in range(TILE_COLS):
                if all(col + dc < TILE_COLS and row + dh < TILE_ROWS and
                       not slots[row + dh][col + dc]
                       for dh in range(h) for dc in range(w)):
                    placed = (col, row)
                    break
            if placed:
                break
        if placed is None and cur:
            windows.append(cur)
            cur = []
            slots = [[False] * TILE_COLS for _ in range(TILE_ROWS)]
            placed = (0, 0)  # an empty window always fits
        for dh in range(h):
            for dc in range(w):
                slots[placed[1] + dh][placed[0] + dc] = True
        cur.append((gi, tile))
    windows.append(cur)
    return windows or [[]]


# -- P550: the CONTROL PAGES ---------------------------------------------
# A press on a card whose entity is more than on/off opens, ON THE PANEL,
# a page baked for that entity: the power, the brightness, the colour
# swatches, the temperature, the modes — depending on the entity's
# capabilities detected at Send. The pages are plain HMI (the hotspots +
# the pictures + the texts); the firmware needs nothing new (the page
# statement navigates, the touch events route back here, the object
# writes refresh the values).

_SWATCHES = [  # (kit picture, rgb or mired action)
    ("sw_red", {"rgb_color": [255, 64, 64]}),
    ("sw_green", {"rgb_color": [64, 220, 96]}),
    ("sw_blue", {"rgb_color": [64, 132, 255]}),
    ("sw_purple", {"rgb_color": [176, 64, 255]}),
    ("sw_white", {"rgb_color": [255, 255, 255]}),
    ("sw_warm", {"color_temp": 430}),
]

_CTL_TEXT_CO = "#e8ebee"
_CTL_DIM_CO = "#8b93a1"


def _ctl_text(name: str, txt: str, x: int, y: int, w: int, h: int,
              pco: str = _CTL_TEXT_CO, bco: str = "#0d1016") -> str:
    txt = _iso(txt)
    return f'''[[component]]
name = "{name}"
type = "text"
x = {x}
y = {y}
w = {w}
h = {h}
font = "NotoSans24"
bco = "{bco}"
pco = "{pco}"
xcen = 1
txt = "{txt}"
txt_maxl = 32'''


def _ctl_hotspot(name: str, x: int, y: int, w: int, h: int) -> str:
    return f'''[[component]]
name = "{name}"
type = "hotspot"
sendkey = 3
x = {x}
y = {y}
w = {w}
h = {h}'''


def _ctl_pic(name: str, pic: str, x: int, y: int, w: int, h: int) -> str:
    return f'''[[component]]
name = "{name}"
type = "picture"
x = {x}
y = {y}
w = {w}
h = {h}
pic = "{pic}"'''


def control_page(name: str, cap: dict, entity_id: str, friendly: str,
                 bg_pic: str = "bg_plain", bg_co: str = "#0d1016") -> dict:
    """The control page for ONE complex entity: the deterministic layout +
    the touch map (the component index -> the action) + the value object
    names. Pure — the generator and the map builder both run it."""
    comps: list[str] = []
    controls: dict[int, dict] = {}
    values: dict[str, str] = {}
    kind = cap.get("kind")

    comps.append(_ctl_pic("bg", bg_pic, 0, 0, 480, 320))
    comps.append(_ctl_text("t1", str(friendly or entity_id)[:20].replace('"', "").replace("\\", ""),
                           20, 12, 440, 36))

    def add_hotspot_action(cid: str, x: int, y: int, w: int, h: int, action: dict) -> None:
        comps.append(_ctl_hotspot(cid, x, y, w, h))
        controls[len(comps) - 1] = action

    if kind == "light":
        comps.append(f'''[[component]]
name = "b1"
type = "dual-state-button"
sendkey = 3
txt = "POWER"
x = 20
y = 60
w = 210
h = 96
pic = "btn_off"
pic2 = "btn_on"''')
        controls[len(comps) - 1] = {"service": "light.toggle"}
        values["power"] = "b1"
        comps.append(_ctl_text("t2", "", 250, 60, 210, 40))
        values["state"] = "t2"
        row_y = 170
        if cap.get("dim"):
            comps.append(_ctl_text("t3", "BRIGHTNESS", 250, 106, 210, 28,
                                   pco=_CTL_DIM_CO, bco=bg_co))
            comps.append(_ctl_pic("m_pic", "btn_minus", 250, 140, 60, 60))
            add_hotspot_action("b2", 250, 140, 60, 60,
                               {"service": "light.turn_on",
                                "data": {"brightness_step_pct": -10}})
            comps.append(_ctl_text("t4", "", 316, 140, 74, 60))
            values["bright"] = "t4"
            comps.append(_ctl_pic("p_pic", "btn_plus", 400, 140, 60, 60))
            add_hotspot_action("b3", 400, 140, 60, 60,
                               {"service": "light.turn_on",
                                "data": {"brightness_step_pct": 10}})
            row_y = 214
        if cap.get("rgb"):
            comps.append(_ctl_text("t5", "COLOUR", 20, row_y - 34, 440, 28,
                                   pco=_CTL_DIM_CO, bco=bg_co))
            for k, (pic, data) in enumerate(_SWATCHES):
                if pic == "sw_warm" and not cap.get("ct"):
                    data = {"rgb_color": [255, 184, 112]}
                x = 20 + k * 74
                comps.append(_ctl_pic(f"sw{k}_pic", pic, x, row_y, 64, 64))
                add_hotspot_action(f"sw{k}", x, row_y, 64, 64,
                                   {"service": "light.turn_on", "data": dict(data)})
        elif cap.get("ct"):
            comps.append(_ctl_text("t5", "WHITE TONE", 20, row_y - 34, 440, 28,
                                   pco=_CTL_DIM_CO, bco=bg_co))
            for k, (pic, data) in enumerate((("sw_warm", {"color_temp": 430}),
                                             ("sw_white", {"color_temp": 250}))):
                x = 20 + k * 84
                comps.append(_ctl_pic(f"sw{k}_pic", pic, x, row_y, 74, 64))
                add_hotspot_action(f"sw{k}", x, row_y, 74, 64,
                                   {"service": "light.turn_on", "data": dict(data)})

    elif kind == "climate":
        comps.append(_ctl_text("t2", "", 20, 60, 440, 34, pco=_CTL_DIM_CO, bco=bg_co))
        values["current"] = "t2"
        comps.append(_ctl_pic("m_pic", "btn_minus", 20, 110, 80, 80))
        add_hotspot_action("b2", 20, 110, 80, 80,
                           {"service": "climate.set_temperature", "relative": "temp",
                            "step": -float(cap.get("step") or 0.5),
                            "min": float(cap.get("min") or 7),
                            "max": float(cap.get("max") or 35)})
        comps.append(_ctl_text("t3", "", 130, 110, 220, 80))
        values["target"] = "t3"
        comps.append(_ctl_pic("p_pic", "btn_plus", 380, 110, 80, 80))
        add_hotspot_action("b3", 380, 110, 80, 80,
                           {"service": "climate.set_temperature", "relative": "temp",
                            "step": float(cap.get("step") or 0.5),
                            "min": float(cap.get("min") or 7),
                            "max": float(cap.get("max") or 35)})
        modes = [m for m in (cap.get("modes") or []) if m != "off"][:4]
        for k, m in enumerate(modes):
            x = 20 + k * 115
            comps.append(_ctl_pic(f"md{k}_pic", "btn_scenes", x, 214, 105, 50))
            comps.append(_ctl_text(f"mt{k}", m.upper(), x, 222, 105, 34))
            add_hotspot_action(f"md{k}", x, 214, 105, 50,
                               {"service": "climate.set_hvac_mode",
                                "data": {"hvac_mode": m}})

    elif kind == "cover":
        for k, (label, action) in enumerate((
                ("OPEN", {"service": "cover.open_cover"}),
                ("STOP", {"service": "cover.stop_cover"}),
                ("CLOSE", {"service": "cover.close_cover"}))):
            x = 20 + k * 150
            comps.append(_ctl_pic(f"cv{k}_pic", "btn_scenes", x, 60, 140, 60))
            comps.append(_ctl_text(f"cv{k}", label, x, 74, 140, 34))
            add_hotspot_action(f"cv{k}", x, 60, 140, 60, action)
        comps.append(_ctl_text("t2", "", 20, 140, 440, 40))
        values["position"] = "t2"
        if cap.get("position"):
            comps.append(_ctl_pic("m_pic", "btn_minus", 110, 200, 60, 60))
            add_hotspot_action("b2", 110, 200, 60, 60,
                               {"service": "cover.set_cover_position",
                                "relative": "position", "step": -10})
            comps.append(_ctl_pic("p_pic", "btn_plus", 310, 200, 60, 60))
            add_hotspot_action("b3", 310, 200, 60, 60,
                               {"service": "cover.set_cover_position",
                                "relative": "position", "step": 10})

    elif kind == "fan":
        for k, (label, action) in enumerate((
                ("OFF", {"service": "fan.turn_off"}),
                ("50%", {"service": "fan.turn_on", "data": {"percentage": 50}}),
                ("100%", {"service": "fan.turn_on", "data": {"percentage": 100}}))):
            x = 20 + k * 150
            comps.append(_ctl_pic(f"fn{k}_pic", "btn_scenes", x, 90, 140, 60))
            comps.append(_ctl_text(f"fn{k}", label, x, 104, 140, 34))
            add_hotspot_action(f"fn{k}", x, 90, 140, 60, action)
        comps.append(_ctl_text("t2", "", 20, 170, 440, 40))
        values["state"] = "t2"

    # the back: the last component — the predictable touch id
    comps.append(_ctl_hotspot("back", 0, 288, 480, 32))
    controls[len(comps) - 1] = {"__back": True}
    comps.append(_ctl_text("tback", "< BACK TO THE CARDS", 0, 290, 480, 28,
                           pco=_CTL_DIM_CO, bco=bg_co))

    header = f'''[page]
name = "{name}"
type = "page"
x = 0
y = 0
w = 480
h = 320'''
    toml = header + "\n\n" + "\n\n".join(comps) + "\n"
    return {"toml": toml, "controls": controls, "values": values}


def control_specs(design: dict, capabilities: dict) -> list[dict]:
    """The ordered control-page specs for the design: one per complex
    entity (the GLOBAL tile index keys the capabilities). Pure — the
    generator and the map builder iterate it identically."""
    specs = []
    for gi, tile in enumerate(design.get("pages", [{}])[0].get("tiles", [])
                              if design.get("pages") else []):
        cap = (capabilities or {}).get(gi)
        if not cap:
            continue
        specs.append({"name": f"ctl_{gi + 1}", "gi": gi, "cap": cap,
                      "entity_id": tile.get("entity_id", "")})
    return specs


def ctl_value_statements(cap: dict, state) -> list[str]:
    """The current values of a control page as dash statements — pushed
    right after the page navigation and on every state change."""
    out = []
    attrs = state.attributes if state else {}
    st = (state.state if state else "unavailable") or "unavailable"
    kind = cap.get("kind")
    if kind == "light":
        on = st == "on"
        out.append("b1.val=" + ("1" if on else "0"))
        bri = attrs.get("brightness")
        label = "ON" if on else "OFF"
        pct = f"{round(int(bri) * 100 / 255)}%" if bri is not None else ""
        out.append(f't2.txt="{_dash_text(" · ".join(x for x in (label, pct) if x))}"')
        if cap.get("dim"):
            out.append(f't4.txt="{_dash_text(pct or label)}"')
    elif kind == "climate":
        cur = attrs.get("current_temperature")
        tgt = attrs.get("temperature")
        out.append(f't2.txt="{_dash_text("NOW " + str(cur) + "°" if cur is not None else "NOW --°")}"')
        out.append(f't3.txt="{_dash_text(str(tgt) + "°" if tgt is not None else "--°")}"')
    elif kind == "cover":
        pos = attrs.get("current_position")
        pos_s = f"{round(float(pos))}" if pos not in (None, "unknown", "unavailable") else "--"
        out.append(f't2.txt="{_dash_text("POSITION " + pos_s + "%")}"')
    elif kind == "fan":
        pct = attrs.get("percentage")
        pct_s = f"{round(float(pct))}%" if pct not in (None, "unknown", "unavailable") else ("OFF" if st != "on" else "ON")
        out.append(f't2.txt="{_dash_text(pct_s)}"')
    return out


def _dash_text(s) -> str:
    """P555: the value text into a dash statement — a raw quote/newline in
    a sensor's state (an attacker-owned MQTT discovery entity) injects
    attributes into the panel's display. Escape, then clamp at the caller."""
    return str(s).replace("\\", "\\\\").replace('"', '\\"')


def _iso(text) -> str:
    """P555: the HMI encoding is iso-8859-1 — a char it cannot store (an
    emoji in a label, a typographic quote) failed the WHOLE compile with a
    cryptic nxwright error. The unsupported chars drop to '?'."""
    return str(text).encode("iso-8859-1", "replace").decode("iso-8859-1")


def _tile_component(index: int, tile: dict, x: int, y: int, w: int = TILE_W,
                    h: int = TILE_H) -> str:
    """One tile: the card (the art), the touch, the LABEL and the VALUE —
    the exact Studio look. P609: the Studio shows the UPPERCASE 16-char
    label at the card's top and a VALUE line under it ("ON/OFF", "21.5°",
    the sensor reading); the panel showed the as-typed label at 24px and
    the value OVERWROTE it — not 1:1. The component ORDER defines the
    touch ids — the map mirrors it exactly (the map's contract)."""
    name = f"b{index}"
    entity_id = str(tile.get("entity_id", "") or "")
    # P542: the unbound card (the "+ Add card" placeholder) — a neutral
    # text tile until the user binds an entity via the search
    kind = entity_id.split(".")[0] or "unbound"
    label = _iso(str(tile.get("label", ""))).replace("\\", "").replace('"', "")
    label_up = label.upper()[:16]          # P609: the Studio's label
    label_full = label[:24]
    parts = []
    toggle = kind in ("light", "switch", "fan")  # P609b: the fan toggles
    if toggle:
        # the button carries the ON art only — the label/value ride their
        # own comps (the Studio shows both; the button's txt never had a
        # value line)
        if tile.get("_pic"):
            pic, pic2 = tile["_pic"], tile.get("_pic_on", "btn_on")
        else:
            pic, pic2 = "btn_off", "btn_on"
        parts.append(f'''[[component]]
name = "{name}"
type = "dual-state-button"
sendkey = 3
font = "NotoSans16"
txt = ""
txt_maxl = 16
x = {x}
y = {y}
w = {w}
h = {h}
pic = "{pic}"
pic2 = "{pic2}"''')
    else:
        # P608: the card ART first (the same glasshouse card the Studio
        # previews), the touch hotspot over it
        if tile.get("_pic"):
            parts.append(f'''[[component]]
name = "{name}_card"
type = "picture"
x = {x}
y = {y}
w = {w}
h = {h}
pic = "{tile["_pic"]}"''')
        parts.append(f'''[[component]]
name = "{name}"
type = "hotspot"
sendkey = 3
x = {x}
y = {y}
w = {w}
h = {h}''')
    # P609: the LABEL (the uppercase 16 chars, the muted 16px — the
    # Studio's .t) and the VALUE line under it (the 22px semibold — the
    # Studio's .v; the runtime mirrors the entity's state into it)
    parts.append(f'''[[component]]
name = "t{index}"
type = "text"
x = {x + 12}
y = {y + 8}
w = {w - 24}
h = 20
font = "NotoSans16"
bco = "#141c26"
pco = "#7d8892"
xcen = 0
txt = "{label_up}"
txt_maxl = 16''')
    parts.append(f'''[[component]]
name = "v{index}"
type = "text"
x = {x + 12}
y = {y + h - 32}
w = {w - 24}
h = 28
font = "NotoSans22Bold"
bco = "#141c26"
pco = "#e2e9ee"
xcen = 0
txt = ""
txt_maxl = 20''')
    return "\n\n".join(parts)


def _bake_screensaver(project: str, design: dict, engine_dir: str | None = None) -> None:
    """P522/P522b: the FREE screensaver — the layout, the weather text
    colours, the text box colours and the background bake into the
    generated project's screensaver page. Positions/colours are
    compile-time (the firmware's runtime commands move nothing and never
    override the weather comps). P522b: EVERY text box hugs its text (the
    exact .zi glyph advances) and defaults to the background colour — no
    dead space, no visible bars, ALWAYS, with or without ss fields.

    The round-trip is line-level: every block keeps its original lines and
    only the touched keys are substituted — the generated toml stays the
    kit's format verbatim."""
    colors = design.get("ss_colors") if isinstance(design.get("ss_colors"), dict) else {}
    boxes = dict(design.get("ss_boxes")) if isinstance(design.get("ss_boxes"), dict) else {}
    bg = design.get("ss_bg") if isinstance(design.get("ss_bg"), dict) else {}
    # P605: what the Studio hides is ABSENT — the panel's show flags
    # (injected by the hub at Send) remove their comps at compile time;
    # before, the flags only hid them at runtime (the compiled defaults
    # showed whenever the payload lagged — the user's panel)
    shows = design.get("ss_shows") if isinstance(design.get("ss_shows"), dict) else {}
    _flag_hidden: list[str] = []
    if shows:
        if not shows.get("outside_temp", True): _flag_hidden.append("wOutTemp")
        if not shows.get("room_temp", True): _flag_hidden.append("wRoomTemp")
        if not shows.get("wind", True): _flag_hidden.append("wWind")
        if not shows.get("rain", True): _flag_hidden.append("wPrepro")
        if not shows.get("sunrise_sunset", True):
            _flag_hidden += ["wSunrise", "wSunset"]
        if not shows.get("forecast", True):
            _flag_hidden += ([f"fDay{i}" for i in range(5)] +
                             [f"fMM{i}" for i in range(5)] +
                             [f"{g}{i}" for g in ("fSun", "fCloud", "fRain", "fSnow")
                              for i in range(5)])
    style = design.get("ss_style") if isinstance(design.get("ss_style"), dict) else {}
    fams = design.get("ss_fonts") if isinstance(design.get("ss_fonts"), dict) else {}
    hidden = design.get("ss_hidden") if isinstance(design.get("ss_hidden"), dict) else {}

    path = os.path.join(project, "pages", "screensaver.page.toml")
    # parse: the header ([page] lines) + the ordered component blocks
    header: list[str] = []
    blocks: list[dict] = []  # {"lines": [...]} with the parsed name/x/y/w/h/font
    cur: dict | None = None
    for line in open(path, encoding="utf-8").read().splitlines():
        s = line.strip()
        if s == "[[component]]":
            cur = {"lines": []}
            blocks.append(cur)
            continue
        if cur is None:
            if s.startswith("[page]") or s.startswith(("name", "type", "x", "y",
                                                      "w", "h")) and "=" in s:
                header.append(line)
            continue
        cur["lines"].append(line)
        if "=" in s:
            key, _, val = s.partition("=")
            key = key.strip()
            val = val.strip().strip('"')
            if key == "name":
                cur["name"] = val
            elif key == "font":
                cur["font"] = val
            elif key in ("x", "y", "w", "h") and val.lstrip("-").isdigit():
                cur[key] = int(val)
    by_name = {b["name"]: b for b in blocks if b.get("name")}

    # P594d (the user: elements deactivated from the Studio still showed on
    # the panel): the HIDDEN groups' comps are REMOVED from the compiled
    # page — the Studio's hidden = the panel's absent (the 1:1)
    _hidden_groups = set(hidden.keys())
    if _hidden_groups:
        _hidden_names = set()
        for grp in _hidden_groups:
            _hidden_names.update(SS_GROUPS.get(grp, []))
        if _hidden_names:
            blocks = [b for b in blocks if b.get("name") not in _hidden_names]
            by_name = {b["name"]: b for b in blocks if b.get("name")}

    def _write_toml():
        out = "\n".join(header).strip() + "\n"
        for b in blocks:
            out += "\n[[component]]\n" + "\n".join(b["lines"]) + "\n"
        tmp = path + ".tmp"
        open(tmp, "w", encoding="utf-8").write(out)
        os.replace(tmp, path)

    # P524 (the user: FULL customisation — no presets, no fixed sizes): a
    # design WITH ss_sizes drives the fonts — the exact .zi generate into
    # the project (the vendored Noto Sans via nxwright) and the file is
    # written BEFORE the measurement, so the hug is exact for ANY size the
    # user typed. A design without ss_sizes keeps the legacy preset fonts.
    if design.get("ss_sizes"):
        sizes_px = ss_sizes(design)
        clock_bold = "Bold" in str(style.get("clock_font", "") or "")
        date_bold = "Bold" in str(style.get("date_font", "") or "")
        ss_generate_fonts(project, sizes_px, clock_bold, date_bold, engine_dir,
                          families=fams)
        fonts = {
            "curTime": ss_font_name(sizes_px["clock"], clock_bold, fams.get("clock", "sans")),
            "curAMPM": ss_font_name(sizes_px["clock"], clock_bold, fams.get("clock", "sans")),
            "curDay": ss_font_name(sizes_px["date"], date_bold, fams.get("date", "sans")),
            "wOutTemp": ss_font_name(sizes_px["outtemp"], False, fams.get("outtemp", "sans")),
            "wRoomTemp": ss_font_name(sizes_px["roomtemp"], False, fams.get("roomtemp", "sans")),
            "fDay0": ss_font_name(sizes_px["forecast"], False, fams.get("forecast", "sans")),
            "fMM0": ss_font_name(sizes_px["forecast"], False, fams.get("forecast", "sans")),
            "fDay1": ss_font_name(sizes_px["forecast"], False, fams.get("forecast", "sans")),
            "fMM1": ss_font_name(sizes_px["forecast"], False, fams.get("forecast", "sans")),
        }
        for name, font in fonts.items():
            b = by_name.get(name)
            if b and any(ln.strip().startswith('type = "text"') for ln in b["lines"]):
                b["font"] = font
                b["lines"] = [f'font = "{font}"' if ln.split("=")[0].strip() == "font"
                              else ln for ln in b["lines"]]
        _write_toml()
    else:
        # the legacy path: the Send-time clock/date fonts (the panel's
        # preset fields) — the kit's compiled sizes
        def _valid_font(name):
            return _valid_ss_font(name)
        clock_font = _valid_font(style.get("clock_font")) or ""
        date_font = _valid_font(style.get("date_font")) or ""
        for name, font in (("curTime", clock_font), ("curAMPM", clock_font),
                           ("curDay", date_font)):
            if font:
                b = by_name.get(name)
                if b and any(ln.strip().startswith('type = "text"') for ln in b["lines"]):
                    b["font"] = font
                    b["lines"] = [f'font = "{font}"' if ln.split("=")[0].strip() == "font"
                                  else ln for ln in b["lines"]]
        _write_toml()

    # P522e: the hugged geometry drives the layout clamp — elements reach
    # the screen margins exactly like the pictures can
    sizes = ss_measure_comps(project, style, engine_dir,
                             style_overrides=not design.get("ss_sizes"))
    layout = normalize_ss_layout(project, design.get("ss_layout"), sizes)

    # the anchors: the FIRST component of each group is the group's kit
    # position; the design stores the group's anchor (x, y) directly.
    for group, names in SS_GROUPS.items():
        pos = layout.get(group)
        if not pos or not names:
            continue
        anchor = by_name.get(names[0])
        if not anchor or "x" not in anchor:
            continue
        dx = pos["x"] - anchor["x"]
        dy = pos["y"] - anchor["y"]
        if dx == 0 and dy == 0:
            continue
        for name in names:
            b = by_name.get(name)
            if b and "x" in b:
                b["x"] += dx
                b["y"] += dy
                b["_moved"] = True

    def _paint(names: list[str], key: str, field: str) -> None:
        val = _hex_color(colors.get(key) if field == "pco" else boxes.get(key), "")
        if not val:
            return
        for name in names:
            b = by_name.get(name)
            if not b or not any(ln.strip().startswith('type = "text"')
                                for ln in b["lines"]):
                continue
            b["lines"] = [f'{field} = "{val}"' if ln.strip().startswith(field)
                          else ln for ln in b["lines"]]

    _paint(["wOutTemp"], "outtemp", "pco")
    _paint(["wRoomTemp"], "roomtemp", "pco")
    for g in ("forecast0", "forecast1", "forecast2", "forecast3", "forecast4"):
        _paint([n for n in SS_GROUPS[g] if n.startswith(("fDay", "fMM"))],
               "forecast", "pco")
    _paint(["wWind", "wPrepro", "wSunrise", "wSunset"], "forecast", "pco")
    # P522b: with no explicit box colour the box takes the BACKGROUND
    # colour — the boxes become invisible (no bars, no borders on the panel)
    for g in SS_BOX_KEYS:
        if not boxes.get(g) and bg.get("color") and not bg.get("photo"):
            boxes[g] = bg["color"]
    # P602b: the extras' KEYS now match the group map's keys (they were
    # "wWind" vs the map's "wind" — the lookup returned nothing and the
    # four kept their dark boxes in every compile since P527); the ampm
    # joins so the 12-hour AM/PM is not a dark box over the photo
    SS_BOX_KEYS_P527 = SS_BOX_KEYS + ("wind", "prepro", "sunrise", "sunset")
    SS_BOX_GROUPS_P527 = dict(SS_GROUPS)
    SS_BOX_GROUPS_P527.update({"wind": ["wWind"], "prepro": ["wPrepro"],
                               "sunrise": ["wSunrise"], "sunset": ["wSunset"]})
    for g in SS_BOX_KEYS_P527:
        _paint([n for n in SS_BOX_GROUPS_P527.get(g, [])
                if n.startswith(("cur", "w", "fDay", "fMM"))],
               g, "bco")

    # P577 (the user: "graphics in screensaver should have transparent
    # background"): over a PHOTO the texts with NO explicit box colour go
    # TRANSPARENT — sta 3, the Editor's "no background": the photo shows
    # through behind every text. The explicit ss_boxes stay solid (the
    # user's choice). Without a photo the boxes behave exactly as before.
    # P578: the gate — the photo must have LANDED in the project (a stale
    # design photo name — the live box's "images" — never copied: the
    # ungated picc killed the compile: "no picture is named images")
    _ss_photo_landed = bool(bg.get("photo")) and os.path.isfile(
        os.path.join(project, "pictures", str(bg.get("photo")) + ".jpg"))
    if _ss_photo_landed:
        _sta_names: set[str] = set()
        for g in SS_BOX_KEYS_P527:
            if boxes.get(g):
                continue
            _sta_names.update(SS_BOX_GROUPS_P527.get(g, []))
        for name in sorted(_sta_names):
            b = by_name.get(name)
            if not b or not any(ln.strip().startswith('type = "text"')
                                for ln in b["lines"]):
                continue
            # sta 3 is REFUSED on the NX4832F035 (the Editor: "Out of
            # range") — the Editor's crop trick instead: sta 0 = the part
            # of the picture picc under the text = the photo's own pixels,
            # indistinguishable from transparency
            if any(ln.strip().startswith("sta") for ln in b["lines"]):
                b["lines"] = ["sta = 0" if ln.strip().startswith("sta")
                              else ln for ln in b["lines"]]
            else:
                b["lines"].append("sta = 0")
            if not any(ln.strip().startswith("picc") for ln in b["lines"]):
                b["lines"].append(f'picc = "{bg.get("photo")}"')

        # P577: the weather glyph arts — the kit's are RGB with the dark
        # background baked in (13,16,22); over a photo they would draw as
        # dark squares. The F-series screen stores pictures RAW (no alpha:
        # nxwright's screen_copy — the transparent pixels would blend
        # against WHITE), so the honest fix bakes the PHOTO'S OWN PIXELS
        # under each glyph: every picture comp gets a photo-backed art
        # (wxb_<comp>) = the photo's crop at the comp's box + the kit art
        # keyed over it. The firmware's glyph swap is VIS-only (it never
        # writes pic=), so the per-comp names are safe. No alpha anywhere:
        # the result is pixel-identical transparency on any screen.
        photo_path = os.path.join(project, "pictures", str(bg.get("photo")) + ".jpg")
        if os.path.isfile(photo_path):
            from PIL import Image as _Img
            photo = _Img.open(photo_path).convert("RGB")
            _key = (13, 16, 22)

            def _keyed(art):
                """The kit art with its dark background keyed to alpha."""
                im = art.convert("RGBA")
                pxl = im.load()
                for yy in range(im.height):
                    for xx in range(im.width):
                        r, gg, b, _a = pxl[xx, yy]
                        d = max(abs(r - _key[0]), abs(gg - _key[1]),
                                abs(b - _key[2]))
                        if d <= 10:
                            a2 = 0
                        elif d >= 48:
                            a2 = 255
                        else:
                            a2 = (d - 10) * 255 // 38
                        pxl[xx, yy] = (r, gg, b, a2)
                return im

            new_pics = []
            for b in blocks:
                if not any(ln.strip().startswith('type = "picture"')
                           for ln in b["lines"]):
                    continue
                nm = b.get("name", "")
                if nm == "bg" or nm.startswith("cust"):
                    continue  # the bg IS the photo; the customs own theirs
                def _attr(key):
                    for ln in b["lines"]:
                        s = ln.strip()
                        if s.startswith(key + " ="):
                            v = s.split("=", 1)[1].strip().strip('"')
                            return int(v) if v.lstrip("-").isdigit() else v
                    return None
                pic_name, x, y, w, h = (_attr("pic"), _attr("x"), _attr("y"),
                                        _attr("w"), _attr("h"))
                art_path = os.path.join(project, "pictures", str(pic_name) + ".png")
                if not pic_name or not os.path.isfile(art_path) \
                        or None in (x, y, w, h) or w <= 0 or h <= 0:
                    continue
                art = _Img.open(art_path)
                if art.size != (w, h):
                    art = art.resize((w, h))
                crop = photo.crop((max(0, min(x, SS_PAGE_W - 1)),
                                   max(0, min(y, SS_PAGE_H - 1)),
                                   max(1, min(x + w, SS_PAGE_W)),
                                   max(1, min(y + h, SS_PAGE_H)))).resize((w, h))
                crop.paste(_keyed(art), (0, 0), _keyed(art))
                out_name = f"wxb_{nm}"
                crop.save(os.path.join(project, "pictures", out_name + ".png"), "PNG")
                b["lines"] = [f'pic = "{out_name}"'
                              if ln.strip().startswith("pic") else ln
                              for ln in b["lines"]]
                new_pics.append(out_name)
            if new_pics:
                _register_pictures(project, new_pics)

    # P526: the CUSTOM elements — the free text and the emoji (the user:
    # "from screensaver menu to be able to add custom text, customisable,
    # and emoji"). The text compiles with ITS OWN generated font (any px,
    # the box hugs its text); the emoji compiles as a COLOUR picture (the
    # Nextion .zi fonts are Latin-1 — an emoji glyph cannot live in them).
    layout = layout  # (the clamp ran above)
    for item in (design.get("ss_custom") if isinstance(design.get("ss_custom"), list) else []):
        if not isinstance(item, dict) or not str(item.get("id", "")).startswith("c"):
            continue
        idx = len([b for b in blocks if str(b.get("name", "")).startswith("cust")])
        name = f"cust{idx}"
        pos = (layout or {}).get(item["id"]) or {"x": int(item.get("x", 100) or 100),
                                                 "y": int(item.get("y", 100) or 100)}
        if item.get("kind") == "emoji":
            from PIL import Image, ImageDraw, ImageFont
            px = max(16, min(200, int(item.get("px", 48) or 48)))
            efont_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      "www", "emoji", "NotoColorEmoji.ttf")
            if os.path.isfile(efont_path):
                try:
                    # P577: with a photo and no explicit box the emoji
                    # compiles over THE PHOTO'S OWN PIXELS (the crop at
                    # the emoji's box) — no alpha: the F-series stores
                    # pictures raw, the transparent pixels would blend
                    # against white on it
                    _transparent_box = bool(bg.get("photo") and
                                            not _hex_color(item.get("box"), ""))
                    photo_path = os.path.join(project, "pictures",
                                              str(bg.get("photo")) + ".jpg")
                    box_col = _hex_color(item.get("box"), "") or                               (_hex_color(bg.get("color"), "") if not bg.get("photo") else "#0d1016")                               or "#0d1016"
                    strike = 109
                    efont = ImageFont.truetype(efont_path, strike)
                    _side = px + 8
                    if _transparent_box and os.path.isfile(photo_path):
                        # the emoji font is a bitmap-strike font (only the
                        # 109px strike) — draw on a transparent canvas at
                        # 109, scale to the box, then paste over THE
                        # PHOTO'S OWN PIXELS: no alpha in the result file,
                        # the F-series shows it right
                        ink = Image.new("RGBA", (strike + 20, strike + 20), (0, 0, 0, 0))
                        d = ImageDraw.Draw(ink)
                        d.text((ink.width // 2, ink.height // 2),
                               str(item.get("emoji", "😀")), font=efont,
                               embedded_color=True, anchor="mm")
                        ink = ink.resize((_side, _side))
                        canvas = Image.open(photo_path).convert("RGB").crop(
                            (max(0, min(pos["x"], SS_PAGE_W - _side)),
                             max(0, min(pos["y"], SS_PAGE_H - _side)),
                             max(_side, min(pos["x"] + _side, SS_PAGE_W)),
                             max(_side, min(pos["y"] + _side, SS_PAGE_H)))
                        ).resize((_side, _side))
                        canvas.paste(ink, (0, 0), ink)
                    else:
                        canvas = Image.new("RGB", (_side, _side), box_col)
                        d = ImageDraw.Draw(canvas)
                        d.text((canvas.width // 2, canvas.height // 2),
                               str(item.get("emoji", "😀")), font=efont,
                               embedded_color=True, anchor="mm")
                    fname = name + ".png"
                    canvas.save(os.path.join(project, "pictures", fname), "PNG")
                    blocks.append({"name": name, "lines": [
                        f'name = "{name}"', 'type = "picture"',
                        f'pic = "{fname[:-4]}"',
                        f'x = {max(0, min(pos["x"], SS_PAGE_W - px))}',
                        f'y = {max(0, min(pos["y"], SS_PAGE_H - px))}',
                        f'w = {px + 8}', f'h = {px + 8}']})
                    _register_pictures(project, [fname[:-4]])
                except Exception as _err:
                    _LOGGER.warning("the emoji element %s skipped: %s", name, _err)
            continue
        # the TEXT: the free px, the generated font, the hugged box
        px = max(8, min(200, int(item.get("px", 24) or 24)))
        bold = bool(item.get("bold"))
        fname = ss_font_name(px, bold, item.get("family") or "sans")
        if fname not in KIT_FONT_NAMES:
            ss_generate_fonts(project, {**SS_SIZE_DEFAULTS, "clock": px},
                              bold, False, engine_dir,
                              extra_specs=[(fname, px, bold,
                                            item.get("family") or "sans")])
            src = os.path.join(project, "fonts", "NotoSans%d%s.zi" % (px, "Bold" if bold else ""))
            if not os.path.isfile(src):
                _LOGGER.warning("the custom font %s did not generate", fname)
        text = str(item.get("text", "Text"))[:24]
        # P555: iso-8859-1 — the exotic chars would fail the compile
        text = _iso(text)
        w, ink_top, ink_bot = _zi_measure(project, fname, [text], engine_dir)
        if w <= 0:
            w, ink_top, ink_bot = px * 4, 0, px - 1
        bw = min(w, SS_PAGE_W)
        bh = ink_bot - ink_top + 1
        color = _hex_color(item.get("color"), "#c8cbce")
        # P577: with a photo and no explicit box the custom text goes
        # TRANSPARENT (sta 3) — the photo shows through, like the kit texts
        _transparent_box = bool(bg.get("photo") and
                                not _hex_color(item.get("box"), ""))
        box_col = _hex_color(item.get("box"), "") or                   (_hex_color(bg.get("color"), "") if not bg.get("photo") else "#0d1016")
        x = max(0, min(pos["x"], SS_PAGE_W - bw))
        y = max(0, min(pos["y"], SS_PAGE_H - bh))
        lines = [
            f'name = "{name}"', 'type = "text"', f'font = "{fname}"',
            f'x = {x}', f'y = {y + ink_top}', f'w = {bw}', f'h = {bh}',
            f'pco = "{color}"', f'bco = "{box_col}"',
            'xcen = 0', f'txt = "{text.replace(chr(34), "")}"']
        if _transparent_box:
            # sta 3 is refused on the screen — the crop trick (sta 0 +
            # picc = the photo)
            lines.append('sta = 0')
            lines.append(f'picc = "{bg.get("photo")}"')
        blocks.append({"name": name, "lines": lines})

    # P522b: THE BOXES HUG THE TEXT — every text comp's w/h = the EXACT
    # drawn extents of its longest realistic string in its own compiled
    # .zi font (the glyphs' own advances — what the panel draws). No dead
    # space around any element, on the panel or in the preview. The
    # measurement already ran for the layout clamp — reuse it.
    for name, m in sizes.items():
        b = by_name.get(name)
        if not b or not any(ln.strip().startswith('type = "text"') for ln in b["lines"]):
            continue
        w = m["w"]
        if w > SS_PAGE_W:
            continue  # an impossible hug (e.g. a 64px date) keeps the kit box
        ink_top, ink_bot = m["ink_top"], m["ink_bot"]
        # P594c: THE BOX IS THE FULL CELL — the panel's text rendering draws
        # the glyphs from the BOX'S TOP (the full font cell), so an ink-band
        # box clipped the glyphs' lower half (the user's "just the upper
        # part is showing"). The height = the font's FULL cell height; the
        # width = the ink's width; the y = the design's y UNCHANGED (the
        # glyphs' ink lands at y+ink_top inside it — the same pixels the
        # Studio's preview places at y)
        h = m.get("cell", ink_bot - ink_top + 1)
        if "x" in b:
            b["x"] = max(0, min(b["x"], SS_PAGE_W - w))
            b["y"] = max(0, min(b["y"], SS_PAGE_H - h))
            b["_moved"] = True
        b["w"], b["h"] = w, h
        b["_resized"] = True

    # P603d: THE AM/PM GLUES TO THE CLOCK — the kit parked it at 205/260
    # (the screen's middle-bottom) no matter where the user's clock is
    # (the user: "why is 'PM' not staying near the clock?!?!?"). The ampm
    # = the clock's right edge + the gap, the SAME cell top (the same
    # compiled font — the glyphs align). Clamped into the page.
    # P613b: THE COMPILED DEFAULTS ARE EMPTY — the kit's "00:00"/"date"
    # showed on every screensaver entry (the cross-page writes are dead on
    # this display: the P364 proof; the firmware fills the real values in
    # the same burst as the page switch — within one frame)
    for name in ("curTime", "curDay"):
        b = by_name.get(name)
        if b:
            b["lines"] = ['txt = ""' if ln.strip().startswith("txt = ")
                          else ln for ln in b["lines"]]
    ct, ca = by_name.get("curTime"), by_name.get("curAMPM")
    if ca:
        # P604: the separate AM/PM comp is RETIRED — the 12-hour time
        # string carries its own " PM" in the clock's box; the compile
        # removes the element (the runtime's empty ampm topic already
        # hides it on the panels that still carry the block)
        if ca:
            blocks[:] = [b for b in blocks if b is not ca]

    # the background: a photo (the uploaded gallery name) or any colour
    # (the generated solid). The bg component is the page's picture.
    bg_pic = ""
    photo = str(bg.get("photo", "") or "")
    color = "" if photo else _hex_color(bg.get("color"), "")
    if photo and os.path.isfile(os.path.join(project, "pictures", photo + ".jpg")):
        bg_pic = photo
    elif color:
        fname = _solid_png((SS_PAGE_W, SS_PAGE_H), color,
                           os.path.join(project, "pictures", "ss_bg.png"))
        bg_pic = fname[:-4]
    if not bg_pic and not photo:
        # P609b: the Studio's default screensaver bg is #0f1921 — the kit's
        # bg_plain is (14,21,28), DIFFERENT pixels (not 1:1)
        fname = _solid_png((SS_PAGE_W, SS_PAGE_H), "#0f1921",
                           os.path.join(project, "pictures", "ss_default_bg.png"))
        bg_pic = "ss_default_bg"
        _register_pictures(project, ["ss_default_bg"])
    if bg_pic:
        b = by_name.get("bg")
        if b and any(ln.strip().startswith("type = \"picture\"") for ln in b["lines"]):
            b["lines"] = [f'pic = "{bg_pic}"' if ln.strip().startswith("pic")
                          else ln for ln in b["lines"]]

    # P526b: the HIDDEN groups (the user: "no way to remove... the SUN icon")
    # — the comps leave the page entirely; the firmware's runtime .vis for a
    # missing comp is ignored, so the element stays gone for good
    hidden_names = set()
    for g, is_hidden in hidden.items():
        if is_hidden and g in SS_GROUPS:
            hidden_names.update(SS_GROUPS[g])
    if hidden_names or _flag_hidden:
        gone = set(hidden_names) | set(_flag_hidden)
        blocks = [b for b in blocks if b.get("name") not in gone]

    # write back: the header, then every block's (mutated) lines verbatim —
    # moved blocks substitute their x/y, resized blocks their w/h
    for b in blocks:
        lines = b["lines"]
        if b.get("_moved") and "x" in b:
            lines = [f"x = {b['x']}" if ln.split("=")[0].strip() == "x"
                     else f"y = {b['y']}" if ln.split("=")[0].strip() == "y"
                     else ln for ln in lines]
        if b.get("_resized") and "w" in b:
            lines = [f"w = {b['w']}" if ln.split("=")[0].strip() == "w"
                     else f"h = {b['h']}" if ln.split("=")[0].strip() == "h"
                     else ln for ln in lines]
        b["lines"] = lines
    _write_toml()
    if bg_pic.startswith("ss_bg"):
        _register_pictures(project, ["ss_bg"])


def _register_pictures(project: str, names: list[str]) -> None:
    """Append generated pictures to the project's app.toml registry (after
    the wx_snow marker, the same convention the generator uses)."""
    app_toml = os.path.join(project, "app.toml")
    text = open(app_toml, encoding="utf-8").read()
    add = "".join(f'    "{n}",\n' for n in names
                  if f'    "{n}",' not in text)
    if add and '    "wx_snow",' in text:
        text = text.replace('    "wx_snow",', '    "wx_snow",\n' + add.rstrip("\n"), 1)
        open(app_toml, "w", encoding="utf-8").write(text)


def generate_project(design: dict, photos: dict, kit: str, out: str,
                     pages_dir_out: str | None = None,
                     ss_style: dict | None = None,
                     engine_dir: str | None = None,
                     capabilities: dict | None = None) -> list[str]:
    """Generate the HMI project for the design into |out| (a copy of the
    kit + the generated dash pages + the user's photos + the generated
    art). Returns the list of the generated page names (in the TFT order).

    P514: the user's colors/sizes flow through: the page bg color -> the
    generated solid art; the tile bg color -> the generated rounded art
    (the off + the lighter on); the tile spans -> the packed geometry;
    the text colors -> the pco. Nothing fixed."""
    if os.path.isdir(out):
        shutil.rmtree(out)
    shutil.copytree(kit, out)

    # the user's photos -> the project's pictures dir (the resized by the
    # upload path; here they are copied as-is)
    photos_dir = os.path.join(out, "pictures")
    os.makedirs(photos_dir, exist_ok=True)
    photo_names = []
    for photo_name, src_path in (photos or {}).items():
        if os.path.isfile(src_path):
            shutil.copyfile(src_path, os.path.join(photos_dir, photo_name + ".jpg"))
            photo_names.append(photo_name)

    pages = design.get("pages", [])
    # P549: the CARRY-AWARE windowing — window_chunks() never drops a tile
    # (the oversized spans carry to the next window); the global tile
    # indexes survive for the control-page routing
    windows = window_chunks(pages[0].get("tiles", []) or []) if pages else []
    # P594b: the design with NO tiles still compiles ONE empty dash window —
    # the panel's dash swipe target is the COMPILED page (the kit's stock
    # home is never what the studio shows)
    names = [f"dash_{n + 1}" for n in range(len(windows))]
    # P594b: the pages EXIST but hold no tiles: the one empty dash window
    # (the panel's dash = the compiled page, not the kit's stock home).
    # A design without pages at all compiles nothing.
    if pages and not names:
        names, windows = ["dash_1"], [[]]
    popup_reg = _popup_registry(design, capabilities) if capabilities else {}
    popups = {}
    # P571: the ctl pages are GONE — Rule 1: the popup lives on the
    # dashboard (the popup comps baked into the dash windows above)
    page_bg_co = _hex_color(pages[0].get("bg"), "") if pages else ""
    bg_pic0 = "bg_plain"

    # the art pass: every custom color becomes a generated picture; every
    # picture lands in the registry
    extra_pics = list(photo_names)
    page_pics = {}
    tile_pics = {}
    for i, page in enumerate(pages):
        page_bg = _hex_color(page.get("bg"), "")
        if page_bg:
            fname = _solid_png((PAGE_W, PAGE_H), page_bg,
                               os.path.join(photos_dir, f"page_{i + 1}_bg.png"))
            page_pics[i] = fname[:-4]
            extra_pics.append(fname[:-4])
    for wi, chunk in enumerate(windows):
        wtiles = [t for gi, t in chunk]
        placements = _place_tiles(wtiles)
        for ti, tile in enumerate(wtiles):
            if ti >= len(placements) or placements[ti] is None:
                continue
            _, _, wpx, hpx = placements[ti]
            tile_bg = _hex_color(tile.get("bg"), "")
            # P608: EVERY tile kind gets the card — the Studio previews a
            # default glasshouse card for every tile ("#141c26" when the
            # user set no colour); before, the climate/sensor tiles fell to
            # the kit's generic icons (the user's Dressing dashboard)
            if tile.get("kind") in ("light", "switch", "climate", "cover",
                                    "sensor", "fan", "media_player",
                                    "humidifier") and not tile_bg:
                tile_bg = "#141c26"
            if tile_bg:
                corner = _hex_color(pages[0].get("bg"), "") or "#0d1016"
                base = f"tile_{wi + 1}_{ti + 1}"
                off = _round_rect_png((wpx, hpx), tile_bg, corner,
                                      out_path=os.path.join(photos_dir, base + "_off.png"))
                on = _round_rect_png((wpx, hpx), _lighten(tile_bg), corner,
                                     out_path=os.path.join(photos_dir, base + "_on.png"))
                tile_pics[(wi, ti)] = (off[:-4], on[:-4])
                extra_pics.extend([off[:-4], on[:-4]])

    # P550: the CONTROL pages — one per complex entity, appended after the
    # dash windows in app.toml (the ids 7 + nWin + k); the touch map and
    # the values mirror what the panel shows
    # the app.toml: the pages list + the picture registry
    app_toml = open(os.path.join(kit, "app.toml")).read()
    lines = "\n".join(f'    "{n}",' for n in names)
    marker = '    "scenes",'
    if marker in app_toml and names:
        # P590: the update page is GONE (the progress bar lives in the
        # Studio's live preview, not on the panel)
        app_toml = app_toml.replace(marker, marker + "\n" + lines, 1)
    # P572b: the picture registry lands AFTER the dash-pages loop below —
    # the popups' arts are discovered THERE (the premature write saw an
    # empty popups dict and registered nothing: "no picture is named
    # pp1_bd" at compile)

    # the dash pages: the generated tomls (the SAME geometry the studio
    # preview renders: the packer's placements per WINDOW)
    for wi, chunk in enumerate(windows):
        tiles = [t for gi, t in chunk]
        name = names[wi]
        photo = str(pages[0].get("photo", "") or "")
        if photo in (photo_names or []):
            bg = photo
        elif 0 in page_pics:
            bg = page_pics[0]
        else:
            # P609b: the Studio's default page bg is #0f1921 — the kit's
            # bg_plain is (14,21,28), DIFFERENT pixels (not 1:1)
            fname = _solid_png((PAGE_W, PAGE_H), "#0f1921",
                               os.path.join(photos_dir, "page_default_bg.png"))
            if "page_default_bg" not in extra_pics:
                extra_pics.append("page_default_bg")
            bg = "page_default_bg"
        placements = _place_tiles(tiles)
        components = [f'''[page]
name = "{name}"
type = "page"
x = 0
y = 0
w = {PAGE_W}
h = {PAGE_H}

[[component]]
name = "bg"
type = "picture"
x = 0
y = 0
w = {PAGE_W}
h = {PAGE_H}
pic = "{bg}"''']
        for ti, tile in enumerate(tiles):
            if ti >= len(placements) or placements[ti] is None:
                continue
            x, y, wpx, hpx = placements[ti]
            if (wi, ti) in tile_pics:
                tile = dict(tile)
                tile["_pic"], tile["_pic_on"] = tile_pics[(wi, ti)]
            components.append(_tile_component(ti + 1, tile, x, y, wpx, hpx))
        # the back hotspot (the last of the DASH's components: the
        # predictable touch id)
        components.append(f'''[[component]]
name = "back"
type = "hotspot"
sendkey = 3
x = 20
y = 268
w = 210
h = 40''')
        # P571 PHASE 2: THE POPUP (Rule 1) — the hidden popup sets for the
        # window's complex cards, baked AFTER the back hotspot (the touch
        # ids continue; the app shows/hides them with the vis commands)
        if capabilities:
            for (reg_wi, reg_gi), spec in sorted(popup_reg.items()):
                if reg_wi != wi:
                    continue
                lgi = spec["gi"]
                friendly = _iso(str(spec["cap"].get("name") or spec["entity_id"]))
                pcomps, pcontrols, pvalues, pnames = _popup_comps(
                    lgi, spec["cap"], spec["entity_id"], friendly,
                    photos_dir, _hex_color(pages[0].get("bg"), "") or "#0d1016")
                components += pcomps
                # P572b: the registry needs the ART file names — ONLY the
                # generated ones (pp{gi}_bd/pp{gi}_bf); the kit's stock
                # art (btn_minus, btn_scenes...) is already registered and
                # a re-entry is a compile error ("are the same name")
                arts = [m.group(1) for c in pcomps
                        for m in [re.search(r'pic = "([^"]+)"', c)] if m
                        and m.group(1).startswith(f"pp{lgi}_")]
                popups[f"pp{lgi}"] = {"names": pnames, "controls": pcontrols,
                                      "values": pvalues, "gi": lgi,
                                      "entity_id": spec["entity_id"],
                                      "capabilities": spec["cap"],
                                      "arts": arts}
        toml = "\n\n".join(components) + "\n"
        with open(os.path.join(out, "pages", f"{name}.page.toml"), "w") as f:
            f.write(toml)
        open(os.path.join(out, "pages", f"{name}.nx"), "w").close()

    # the picture registry + the app.toml write (AFTER the popups)
    for pop in popups.values():
        extra_pics.extend(pop.get("arts", []))
    dedup = []
    for pic in extra_pics:
        if pic and pic not in dedup:
            dedup.append(pic)
    if dedup:
        pic_lines = "\n".join(f'    "{p}",' for p in dedup)
        m = '    "wx_snow",'
        if m in app_toml:
            app_toml = app_toml.replace(m, m + "\n" + pic_lines, 1)
    open(os.path.join(out, "app.toml"), "w").write(app_toml)

    # P609: the dash's label/value fonts (the Studio's .t/.v sizes) —
    # AFTER the app.toml write (the whole file is rebuilt from the KIT's
    # text above: a registration before it was silently wiped — the
    # compile failed "no font is named NotoSans16")
    if any((pg.get("tiles") for pg in (design.get("pages") or []))):
        try:
            ss_generate_fonts(out, dict(SS_SIZE_DEFAULTS), False, False,
                              engine_dir,
                              extra_specs=[("NotoSans16", 16, False, "sans"),
                                           ("NotoSans22Bold", 22, True, "sans")])
        except Exception as _err:
            _LOGGER.warning("the dash fonts did not generate: %s", _err)

    # P613b: the mini page's clock/date defaults empty too
    mini_path = os.path.join(out, "pages", "mini.page.toml")
    if os.path.isfile(mini_path):
        mini = open(mini_path).read()
        mini = re.sub(r'(name = "curTime"\n[^[]*?txt = ")[^"]*(")', r'\1\2', mini, flags=re.S)
        mini = re.sub(r'(name = "curDay"\n[^[]*?txt = ")[^"]*(")', r'\1\2', mini, flags=re.S)
        open(mini_path, "w").write(mini)

    # P522: the free screensaver — the layout, the colours, the boxes and
    # the background bake into the kit's screensaver page (the last step:
    # it may register its own generated picture in the app.toml). The
    # Send-time style (the panel's clock/date sizes) rides ss_style.
    if ss_style:
        design = {**design, "ss_style": ss_style}
    if engine_dir is None:
        # the source layout: custom_components/nspanel_core/app/display.py
        # -> the repo's engine/ (the deployed Send passes the real one)
        candidate = pathlib.Path(__file__).resolve().parents[3] / "engine"
        if (candidate / "nxwright").is_dir():
            engine_dir = str(candidate)
    _bake_screensaver(out, design, engine_dir)
    return names


# ---------------------------------------------------------------------------
# the compile: nxwright, the subprocess
# ---------------------------------------------------------------------------

def compile_project(hass, project_dir: str, out_tft: str) -> None:
    """The nxwright compile: the project -> the TFT. The vendored engine
    runtime (NXWRIGHT_CACHE) + the vendored package on the path."""
    engine = engine_dir(hass)
    cache = os.path.join(engine, "nxwright_firmware")
    env = dict(os.environ)
    env["PYTHONPATH"] = engine + os.pathsep + env.get("PYTHONPATH", "")
    env["NXWRIGHT_CACHE"] = cache
    proc = subprocess.run(
        [sys.executable, "-m", "nxwright", "compile", "--overwrite",
         project_dir, out_tft],
        capture_output=True, text=True, timeout=300, env=env)
    if proc.returncode != 0 or not os.path.isfile(out_tft):
        raise RuntimeError("the nxwright compile failed: " +
                           (proc.stderr or proc.stdout)[-400:])


# ---------------------------------------------------------------------------
# the component map: the generated project -> the touch/statement addressing
# ---------------------------------------------------------------------------

def build_component_map(project_dir: str, page_names: list[str]) -> dict:
    """The map: the dash page name -> {the page id in the TFT, the tile
    index -> the component index (the ORDER in the toml)}. The touch
    frames carry the page + the component index; the statements address
    the components by name."""
    kit_pages = 7  # page0, screensaver, home, mini, room, spare, scenes
    the_map = {}
    for i, name in enumerate(page_names):
        toml_path = os.path.join(project_dir, "pages", f"{name}.page.toml")
        comps = []
        cur = None
        for line in open(toml_path):
            line = line.strip()
            if line.startswith("[[component]]"):
                if cur:
                    comps.append(cur)
                cur = {}
            elif line.startswith("name = ") and cur is not None:
                cur["name"] = line.split('"')[1]
        if cur:
            comps.append(cur)
        tile_map = {}
        for ci, comp in enumerate(comps):
            nm = comp.get("name", "")
            if nm.startswith("b") and nm[1:].isdigit():
                tile_map[f"b{nm[1:]}"] = ci
        the_map[name] = {"page_id": kit_pages + i, "components": comps,
                         "tile_components": tile_map}
    return the_map
