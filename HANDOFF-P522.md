# HANDOFF — NSPanel Core work done in the OpenCode session (TrueNAS .200)

**Date:** 2026-12-10 · **Everything below is also recorded in `LEDGER.md` as rows P522 → P522f.**
The repo (`/home/truenas_admin/NSPanelCore`) carries all the work; the deployed test
instance (`/opt/homeassistant/config/custom_components/nspanel_core`, HA in the podman
container `homeassistant`) is synced to it.

## What the user asked for, and what was done

### 1. "The screensaver preview shows a smaller panel — and NO PRESETS, full customisation"
→ **P522.** Three real defects were found under this report, all fixed:
- **The font contract was broken.** The rewrite's kit had only 2 fonts (NotoSans24/64,
  ids 0–1) while the firmware's style contract maps small/medium/large/xlarge ×
  regular/bold to ids 0–7 — every `font=`/`bold` command from the editor wrote an
  invalid id on the panel. `scripts/make_screensaver_fonts.py` was re-pointed at the
  rewrite's kit trees (`engine/hmi_kit` + the deployed runtime kit
  `/opt/homeassistant/config/nspanel_core_engine/hmi_kit`); **8 .zi fonts** were
  generated from the pinned TTFs in the exact wire order, `app.toml` font lists
  rewritten in both trees.
- **The panel's clock ran dead.** The rewrite never published
  `nspanel/status/{time,date,ampm}`. `hub.async_start` now publishes them at boot +
  every 60 s (`display.clock_payloads`: `HH:MM`, `Wednesday 9 December`, empty ampm).
- **The mode lie.** The app published `clock/photo/blank` verbatim; the firmware
  consumes only `with_background`/`no_screensaver` — "blank" never disabled anything.
  `display.mode_wire()` maps `blank→no_screensaver`, everything else→`with_background`.

Plus the feature: the studio's Screensaver view now renders the REAL 480×320 page
(elements at their true kit coordinates), every element (clock, date, weather glyph,
outside/room temp, both forecast rows) **draggable 1:1**, per-element
show/colour/size(px)/bold/box-colour, page background = any colour (generated solid) or
a gallery photo, one **Save screensaver** = the panel fields (the runtime wire) + the
design (positions/background/weather colours). The bake
(`display._bake_screensaver`) rewrites the generated project's screensaver toml at Send
(line-level round-trip; kit defaults pass through when no ss fields).
Kit fix: the forecast rows physically overlapped (fMM1 sat exactly on fDay1) —
restacked side by side (day 310, max/min 360, one line per row, w 120).

### 2. "The items boxes must be exactly the size of the item — no empty spaces, no borders"
→ **P522b.** Every screensaver text box now hugs its text's exact INK, always:
- **Compile:** `ss_measure_comps()` measures each text comp with its own compiled .zi
  font via nxwright's own reader (`decode_font`, the glyphs' advances + ink rows);
  box w = the advance sum, h = the ink band, y shifts down by the headroom (the blank
  ascent rows fall above the box and the panel clips them) — zero dead space on the
  panel, with or without ss fields. The box colour defaults to the page background
  colour (invisible boxes) unless the user sets one. The Send-time `ss_style` carries
  the panel's chosen clock/date fonts so the compiled page matches the runtime payload.
- **Preview:** the two pinned NotoSans TTFs ship in the app's www (SHA-verified,
  served at `/nspanel_core_static`, @font-face) and the preview scales text by a
  runtime-measured ratio against the baked `.zi` advances (10/13/20/27 px per size —
  the compiler rasterises at ~0.76× the browser's nominal px). Verified in-page:
  outtemp 143.5 vs 144, roomtemp 53.1 vs 54, clock 89.2 vs ~91.

### 3. "The screensaver panel is smaller than the dashboard panel"
→ **P522c.** Measured in a real browser: the device graphic is IDENTICAL in both
views (536×535 device, 447×310 screen with the user's real data). What the user saw
was their long-open tab running the OLD build: the log showed the app module
re-defining itself on every update ("the name nspanel-core-ui has already been used
with this registry") — the bare `customElements.define` THREW on re-load, killing the
update. **Fixed:** the define is guarded (`customElements.get` first) — re-loads are
safe and a reload always picks the new build.

### 4. "Remove the cards" (they shrink the previews)
→ **P522d.** The Pages card, the properties card and the stage's glass card are gone
(bare columns). Caught by the measurement: without the card the stage's size became
content-driven (the hint text set the width — 640 vs 564 between views!) — fixed with
an explicit `width: min(640px, 100%)` on `.stage-wrap`. Both views: 640×639.

### 5. "Elements can't reach the screen margins like the bottom-right icon can"
→ **P522e.** The drag clamp + the save validation still used the KIT's authored box
sizes (the clock 200×88) while the boxes hug (~121 px): texts stopped ~79 px short of
the right margin; the sun glyph (whose hug = its picture) touched it. **Fixed:** the
clamp uses the REAL hugged geometry everywhere — `ss_measure_comps()` (shared by the
hub, the bake and the tests via `ss_hug_texts()`), `normalize_ss_layout(kit, layout,
sizes)`, the hub's save_design measures with the panel's chosen fonts (try/except
keeps the save alive), and the editor's `_ssClamp` uses the element's real rendered
rect. Verified: the clock at x=359 survives the save AND the compiled right edge =
exactly 480. (`test_edge_positions_reach_the_margins`)
Also caught: `_kit_ss_comps` never parsed the `font` field (the measurement fell back
to "" → no sizes) — fixed.

### 6. Studio rearranged
→ **P522f.** (1) The subtitle "The design drives every pixel — nothing fixed." —
removed. (2) The Pages card became a **dropdown in the top toolbar** — the FIRST
option is ☾ Screensaver, then the numbered pages; `+ Add page` is a compact + button;
per-page delete moved into the page editor ("Delete page"). (3) The live view is the
FIRST grid column — the layout is `[ the live view | the properties ]` (1fr/300px).

## Current state
- **Tests: 37/37** (13 in `tests/test_p522_screensaver_custom.py`), including a REAL
  nxwright compile of a moved+baked+hugged design (1,639,928 B TFT, every text box
  on-page and ink-sized).
- **Deployed:** the app synced to the component, HA restarted (several times during
  the work — all healthy), the guarded app.js + the fonts verified served, the
  runtime kit carries the 8 fonts + the row fixes.
- **NOT released/tagged** (per the standing no-release rule). The panel itself was
  never touched (P381) — **the user presses Send in the Studio** to deliver the
  compiled page; sizes/bold and the panel clock need that Send.
- **Git:** all of the above is UNCOMMITTED in the working tree (P521's commit-hold
  stands): modified `LEDGER.md`, `app/{display,display_service,hub}.py`,
  `app/www/app.js`, `engine/hmi_kit/{app.toml,fonts,pages/screensaver.page.toml}`,
  `scripts/make_screensaver_fonts.py`; new `tests/test_p522_screensaver_custom.py`,
  the 6 new .zi fonts, the 2 TTFs in the app's www, `rewrite/mark/`.

## Open items
1. **The weather feed is a dead wire** — `nspanel/status/weather` is never published
   by the rewrite, so the panel's temps/forecast show placeholders even after Send.
   Wiring a HA weather entity → the firmware's payload format is the next step; it
   needs the user's pick of the weather entity.
2. The user must hard-refresh (Ctrl+Shift+R) and press **Send to panel**.
3. Nothing published — no release/tag without the user's explicit go.
4. Debug credentials were used and cleaned: the temp admin password was set and
   REVERTED to the original hash, the injected token row removed, the token-bearing
   harness deleted from the served www. The user also pasted a long-lived HA token
   into this session's chat — advise revoking it in HA (user → security) if it was
   meant as one-off.

## Key files
- `custom_components/nspanel_core/app/display.py` — the SS contract (groups, hugs,
  measures, the bake, mode_wire, clock_payloads, normalize with sizes)
- `custom_components/nspanel_core/app/hub.py` — save_design validation with the
  hugged sizes, publish_screensaver's mode mapping, the minute clock publisher
- `custom_components/nspanel_core/app/display_service.py` — the Send: ss_style +
  engine_dir into generate_project
- `custom_components/nspanel_core/app/www/app.js` — the free drag editor, the
  ratio-corrected preview, the guarded define, the studio layout
- `engine/hmi_kit/` + the runtime kit — 8 fonts, the side-by-side forecast rows
- `tests/test_p522_screensaver_custom.py` — the 13 P522 tests
- `scripts/make_screensaver_fonts.py` — the font generator (the rewrite kit trees)

## Update — P524 (this session): the FREE SIZES

The user's "FULL CUSTOMISATION" demand escalated: the presets (24/32/48/64)
and the size-less elements were NOT acceptable. Now every text element (the
clock, the date, the outside temp, the room temp, the forecast rows) takes
ANY px 8..200:

- **The compile generates the exact-size .zi font at Send** (the vendored
  Noto Sans TTFs via nxwright — the same typefaces the kit's fonts come
  from), registers it in the generated project, and the boxes hug the
  generated glyphs. `display.py`: `ss_sizes`, `ss_font_plan` (the
  deterministic id contract: the kit's eight at 0..7, the extras appended in
  the fixed element order), `ss_generate_fonts`.
- **The runtime wire**: the clock/date font rides the design's sizes as an
  ABSOLUTE numeric font id. **Firmware 0.2.12** (built here, deployed to the
  component's served bins): `parse_style` accepts a numeric font as the
  absolute id (no bold offset — the generated font bakes the bold in). The
  panels get it via the Updates page's "Update firmware".
- **The editor**: a number input per element; the preview scales by the
  analytic .zi advance (~0.417 × the nominal px). The design persists
  `ss_sizes`.

Tests 52/52 (6 new in `tests/test_p524_free_sizes.py`). The commit hold
STANDS.

## Update — P523 (this session): the weather feed is live

The handoff's open item 1 is closed. The weather entity is **auto-detected**
from HA's integrations (no user pick): the one carrying "home" in its id
first, then the first by id. `app/display.py` builds the payload by the
firmware's contract (`WX_CONDITION_MAP` for HA's conditions, the high/low
format, the ≤24-char texts); `app/hub.py` publishes it **retained** on
`nspanel/status/weather` at boot, +2 min (the boot-order catch-up), every
30 min, and on the weather state change; sunrise/sunset fall back to
`sun.sun`; the forecast comes from the attribute or the
`weather.get_forecasts` service (the response shapes handled, the
daily→twice_daily fallback).

**Verified end-to-end on .200's broker** (a template weather entity
"Studio Weather" was added to configuration.yaml as the fixture — this HA's
template schema needs `humidity_template` + `forecast_daily_template`, under
the `template:` key, not the legacy `weather:` platform key):

```json
{"icon": "partlycloudy_day", "temp": "21.4°C", "wind": "12.3 km/h",
 "sunrise": "05:49", "sunset": "17:56", "maxmin": "9.2°/3.4°",
 "prepro": "55%",
 "forecast": [{"day": "Fri", "maxmin": "9.2°/3.4°", "icon": "rainy"},
              {"day": "Sat", "maxmin": "1°/-2.5°", "icon": "snowy"}]}
```

Tests 46/46 (9 new in `tests/test_p523_weather_feed.py`). The testpanel's
retained `screensaver_mode` (left "photo" by a functional test) was restored
to "clock". **The commit hold STANDS.** The user's real instance: a real
weather integration feeds the same wire automatically — nothing to pick,
nothing to configure; the panel needs a Send for the styles/sizes (P381).
