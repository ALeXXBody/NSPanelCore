# AUDIT CHECKPOINT — paused 2026-12-21 (model maintenance)

Reload point for the full fresh-eyes audit. Nothing here is released; the
working tree has TWO uncommitted test-harness edits (listed below) and no
app-code changes.

## DONE (verified, with evidence)

1. **Test suite is GREEN again: 70 passed** (`tests/`, 12 files).
   - Root cause of the 34 old ERRORs: Python 3.13 removed the implicit
     main-thread event loop; the HA pytest plugin's fixtures still call
     `asyncio.get_event_loop()`.
   - Fix (UNCOMMITTED, `conftest.py`): a `pytest_runtest_setup` hook that
     guarantees a loop via `asyncio.get_running_loop()` / `set_event_loop`.
   - Fix (UNCOMMITTED, `tests/test_p616e_rooms_ws_flow.py`): FakeConnection
     got `async_handle_exception` (handler crashes now surface as
     `handler_crash` instead of a silent missing reply); the fake app got
     `_subscribers = {}`, a `discovery.found` stub, a fresh `_engine_probe`
     cache, and `_Cfg.config_dir`.
2. **Test venv recipe** (`/tmp/opencode/ha-venv`, recreate if wiped):
   `python3 -m venv` → pip install `pytest-homeassistant-custom-component`
   (pulls HA 2026.2.3, pytest 9.0.0, pytest-asyncio 1.3.0) → then
   `tomli tomli_w freetype-py==2.5.1 resvg-py==0.5.0 "Pillow>=10.0.0"`
   (the manifest's own requirements — without them the font-compile tests
   fail).
3. **Release gate re-verified on the ACTUALLY SHIPPED asset of v1.0.0b36:**
   `release_gate.py v1.0.0b36 <asset zip> <notes>` → **THE GATE PASSES**
   (tests green, zip byte-matches the tree, tag = HEAD 2794d7b).
   - The asset `nspanel_core.zip` has `nspanel_core/` at the zip ROOT
     (strip `custom_components/`); a raw `git archive custom_components/...`
     zip FAILS the gate on the path convention. Rebuild: `gh release
     download v1.0.0b36 --pattern nspanel_core.zip`, or stage with
     `git archive --format=tar … | tar -x --strip-components=1` + zip.
   - Asset md5s verified = repo = test-box-served: app.js
     `e35e01f99b106dc8ba93119b08a2eec4`, display.py
     `37d1a2d291b4d9d553ee8fba9d309cfd`, hub.py
     `ec9ebf9c8f9ebe9a8d1a0b8380ff297b`, manifest.json
     `c78a1ca4d38024a9465caf89d88fc1c3`.

## NOT DONE (the audit's remaining work)

- **Backend Python audit report** — subagent sessions
  `ses_d66e236f0ffevwGZKRgtjkuzU7` (cancelled mid-work; can be resumed with
  a follow-up prompt). Target: app/ws.py handlers, app/updates.py version
  compare (1.1 vs 1.10, b36 vs b4), rooms persistence, blocking calls,
  path traversal, secrets in logs.
- **app.js Studio audit report** — session `ses_d66e236e9ffe1kdplfAt9PK18c`
  (completed twice WITHOUT emitting the report text; relaunch or demand the
  report as the final text response). Must root-cause: refresh/save loop,
  picker all-entities source, 12H preview rendering 24H, progress
  0→95→100 jump, Rooms tab flow.
- **Firmware/security audit report** — session
  `ses_d67135410ffe2NCMIKr033eXvP` (finished with no text output). Target:
  firmware-native/src (ota.cpp, websocket client, frame parsing),
  downgrade guard, manifests.
- **Render harness is GONE** (`/tmp/opencode/p594_render.py` was wiped).
  Must be rebuilt before render-verification of user-visible claims
  (system python3 has PIL 13.0.0).
- **ss_hidden wx bug** still un-root-caused: `ss_hidden {"wx": true}`
  compiles a screensaver that still contains the wx icon; forecast rows
  2–4 transparency gap (SS_BOX_KEYS covers only forecast0/1).
- Open user-visible items (unchanged): dashboard 1:1 on the physical
  panels, screensaver timeout placeholders, picker all-entities, Studio
  save loop, progress-bar jump.

## Housekeeping

- The two uncommitted test-harness edits should be committed with the next
  release (gate re-run then, with a NEW version — tag=HEAD check).
- `/tmp/opencode/test_token.txt` (live-HA token) — revoke after this work.
- Live box 192.168.50.20 remains READ-ONLY; every write needs per-action
  permission.
