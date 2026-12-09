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


def _place_tiles(tiles: list[dict]) -> list[tuple[int, int, int, int]]:
    """P514: the span packer — each tile may span 1..2 slots wide/tall on
    the 2x2 slot grid; the greedy scan in the tile order; the overflow
    wraps to the next free spot; nothing overlaps, nothing off-grid."""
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
            continue  # the grid full — the tile beyond 4 slots is not placed
        col, row, w, h = placed
        x = TILE_XS[0] + col * (TILE_W + (TILE_XS[1] - TILE_XS[0] - TILE_W))
        y = TILE_YS[0] + row * (TILE_H + (TILE_YS[1] - TILE_YS[0] - TILE_H))
        wpx = w * TILE_W + (w - 1) * (TILE_XS[1] - TILE_XS[0] - TILE_W)
        hpx = h * TILE_H + (h - 1) * (TILE_YS[1] - TILE_YS[0] - TILE_H)
        out.append((x, y, wpx, hpx))
    return out


def _tile_component(index: int, tile: dict, x: int, y: int, w: int = TILE_W,
                    h: int = TILE_H) -> str:
    """One tile: the dual-state button (the light/switch) or the text tile
    (the sensor/climate), + the label. The component ORDER defines the
    touch ids — the generator keeps the strict order."""
    name = f"b{index}"
    kind = str(tile.get("kind", "light"))
    label = str(tile.get("label", ""))[:24].replace('"', "")
    parts = []
    if kind in ("light", "switch"):
        # P514: the custom tile art when the user set a color — the
        # generated rounded rect (the off + the lighter on); the kit's
        # art when not set
        bg = _hex_color(tile.get("bg"), "")
        if bg:
            pic = tile.get("_pic", "btn_off")
            pic2 = tile.get("_pic_on", "btn_on")
        else:
            pic, pic2 = "btn_off", "btn_on"
        parts.append(f'''[[component]]
name = "{name}"
type = "dual-state-button"
sendkey = 3
txt = "{label}"
x = {x}
y = {y}
w = {w}
h = {h}
pic = "{pic}"
pic2 = "{pic2}"''')
    else:
        parts.append(f'''[[component]]
name = "{name}"
type = "hotspot"
sendkey = 3
x = {x}
y = {y}
w = {TILE_W}
h = {TILE_H}''')
        fg = _hex_color(tile.get("fg"), "#c8cbce")
        bg = _hex_color(tile.get("bg"), "#0d1016")
        parts.append(f'''[[component]]
name = "t{index}"
type = "text"
x = {x + 10}
y = {y + 8}
w = {w - 20}
h = 30
font = "NotoSans24"
bco = "{bg}"
pco = "{fg}"
xcen = 1
txt = "{label}"''')
    return "\n\n".join(parts)


def generate_project(design: dict, photos: dict, kit: str, out: str,
                     pages_dir_out: str | None = None) -> list[str]:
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
    names = [f"dash_{i + 1}" for i in range(len(pages))]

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
        tiles = page.get("tiles", [])[:TILES_PER_PAGE]
        placements = _place_tiles(tiles)
        for ti, tile in enumerate(tiles):
            if ti >= len(placements):
                break
            _, _, wpx, hpx = placements[ti]
            tile_bg = _hex_color(tile.get("bg"), "")
            if tile_bg and tile.get("kind") in ("light", "switch"):
                corner = page_bg if page_bg else "#0d1016"
                base = f"tile_{i + 1}_{ti + 1}"
                off = _round_rect_png((wpx, hpx), tile_bg, corner,
                                      out_path=os.path.join(photos_dir, base + "_off.png"))
                on = _round_rect_png((wpx, hpx), _lighten(tile_bg), corner,
                                     out_path=os.path.join(photos_dir, base + "_on.png"))
                tile_pics[(i, ti)] = (off[:-4], on[:-4])
                extra_pics.extend([off[:-4], on[:-4]])

    # the app.toml: the pages list + the picture registry
    app_toml = open(os.path.join(kit, "app.toml")).read()
    lines = "\n".join(f'    "{n}",' for n in names)
    marker = '    "scenes",'
    if marker in app_toml and names:
        app_toml = app_toml.replace(marker, marker + "\n" + lines, 1)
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

    # the dash pages: the generated tomls (the SAME geometry the studio
    # preview renders: the packer's placements)
    for i, page in enumerate(pages):
        name = names[i]
        photo = str(page.get("photo", "") or "")
        if photo in (photo_names or []):
            bg = photo
        elif i in page_pics:
            bg = page_pics[i]
        else:
            bg = "bg_plain"
        tiles = page.get("tiles", [])[:TILES_PER_PAGE]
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
            if ti >= len(placements):
                break
            x, y, wpx, hpx = placements[ti]
            if (i, ti) in tile_pics:
                tile = dict(tile)
                tile["_pic"], tile["_pic_on"] = tile_pics[(i, ti)]
            components.append(_tile_component(ti + 1, tile, x, y, wpx, hpx))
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
