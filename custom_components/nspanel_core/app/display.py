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

def _tile_component(index: int, tile: dict, x: int, y: int) -> str:
    """One tile: the dual-state button (the light/switch) or the text tile
    (the sensor/climate), + the label. The component ORDER defines the
    touch ids — the generator keeps the strict order."""
    name = f"b{index}"
    kind = str(tile.get("kind", "light"))
    label = str(tile.get("label", ""))[:24].replace('"', "")
    parts = []
    if kind in ("light", "switch"):
        parts.append(f'''[[component]]
name = "{name}"
type = "dual-state-button"
sendkey = 3
txt = "{label}"
x = {x}
y = {y}
w = {TILE_W}
h = {TILE_H}
pic = "btn_off"
pic2 = "btn_on"''')
    else:
        parts.append(f'''[[component]]
name = "{name}"
type = "hotspot"
sendkey = 3
x = {x}
y = {y}
w = {TILE_W}
h = {TILE_H}''')
        parts.append(f'''[[component]]
name = "t{index}"
type = "text"
x = {x + 10}
y = {y + 8}
w = {TILE_W - 20}
h = 30
font = "NotoSans24"
bco = "#0d1016"
pco = "#c8cbce"
xcen = 1
txt = "{label}"''')
    return "\n\n".join(parts)


def generate_project(design: dict, photos: dict, kit: str, out: str,
                     pages_dir_out: str | None = None) -> list[str]:
    """Generate the HMI project for the design into |out| (a copy of the
    kit + the generated dash pages + the user's photos). Returns the list
    of the generated page names (in the TFT page order)."""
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

    # the app.toml: the pages list = the kit's 7 + the design's dash pages
    app_toml = open(os.path.join(kit, "app.toml")).read()
    pages = design.get("pages", [])
    names = []
    lines = []
    for i, page in enumerate(pages):
        name = f"dash_{i + 1}"
        names.append(name)
        lines.append(f'    "{name}",')

    # the pages entry: after the last kit page ("scenes",)
    marker = '    "scenes",'
    if marker in app_toml:
        app_toml = app_toml.replace(
            marker, marker + "\n" + "\n".join(lines), 1)
        # the pictures: the user's photos appended
        if photo_names:
            pic_lines = "\n".join(f'    "{p}",' for p in photo_names)
            m = '    "wx_snow",'
            if m in app_toml:
                app_toml = app_toml.replace(m, m + "\n" + pic_lines, 1)
        open(os.path.join(out, "app.toml"), "w").write(app_toml)

    # the dash pages: the generated tomls
    for i, page in enumerate(pages):
        name = f"dash_{i + 1}"
        photo = str(page.get("photo", "") or "")
        bg = photo if photo in (photo_names or []) else "bg_plain"
        tiles = page.get("tiles", [])[:TILES_PER_PAGE]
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
            col, row = ti % TILE_COLS, ti // TILE_COLS
            x, y = TILE_XS[col], TILE_YS[row]
            components.append(_tile_component(ti + 1, tile, x, y))
        # the back hotspot (the last component: the predictable touch id)
        components.append(f'''[[component]]
name = "back"
type = "hotspot"
sendkey = 3
x = 20
y = 250
w = 210
h = 50''')
        toml = "\n\n".join(components) + "\n"
        with open(os.path.join(out, "pages", f"{name}.page.toml"), "w") as f:
            f.write(toml)
        # the .nx stub (the kit's convention: the empty .nx next to the toml)
        open(os.path.join(out, "pages", f"{name}.nx"), "w").close()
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
