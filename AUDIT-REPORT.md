# FULL FRESH-EYES AUDIT — 2026-12-21 (complete)

Three independent deep reviews (backend Python / Studio app.js / firmware+security)
plus direct verification against the user's LIVE data (read-only) and the render
harness (rebuilt: `/tmp/opencode/p594_render.py`).

## 1. VERIFIED WORKING (evidence, not claims)

| Claim | Evidence |
|---|---|
| Test suite green | 70/70 passed (`tests/`, ha-venv HA 2026.2.3) |
| b36 release integrity | `release_gate.py` re-run against the ACTUAL shipped asset `nspanel_core.zip` → THE GATE PASSES; asset md5s = repo = test-box-served bytes |
| `ss_hidden` removal | Live Kitchen design `{"wx": true}` → baked page has ZERO `wx_*` comps (render-verified) |
| Forecast deactivation | Live panel fields `ss_forecast=False, show_weather=False` → the real Send merge (`display_service.py:237-244`) removes ALL 25 forecast comps (render-verified) |
| Photo background | Live gallery HAS `home` + `images`; baked screensaver carries the photo (render-verified) |
| Version compare | `version_key` semver-correct: 1.1<1.10, b36>b4, final>betas (verified by the backend audit against installed HA) |
| ws admin gating | All 10 mutating handlers `_admin`-gated (verified line by line) |
| Path traversal | Clean Python-side AND firmware-side (upload names, photo names, region whitelist, no user-named fopen in firmware) |

## 2. THE PANELS' TFT STATE — CORRECTED CONCLUSION (live evidence, 2026-12-21)

Earlier in this audit I concluded the stored TFTs were stale because my LOCAL
compile of the live designs produced different md5s than the live box serves.
That comparison was invalid: the compile embeds PIL/freetype-generated art, and
my local Pillow/font environment differs from the live box's — byte-identity
across machines is NOT expected.

The live evidence after the user's b37 update + Send:
- DressingRoom log: `TFT: all blocks written` → `display rebooted into the new
  TFT` → `delivered md5 recorded (168df78b…)` → `display back, handshake OK`.
- The delivered md5 EQUALS the stored file from BEFORE the Send — the live
  compile of the current design is deterministic and reproduces it. The stored
  TFTs are current, not stale.
- KitchenPanel log: `OTA: task spawn FAILED (memory?)` x2 with
  `heap_used_pct = 93` — the panel could not spawn the update task (heap
  exhaustion). Its installed md5 (10dbc748…) already equals the stored file,
  but the failed-spawn is a real firmware finding (heap headroom).

The Send pipeline is proven correct end to end by the Dressing flash.

## 3. CRITICAL FINDINGS (fix before anything else)

1. **mqtt.py:205,260 — `HomeAssistantError` never imported.** The except clause
   itself raises NameError on the exact broker-dropped-mid-boot path it guards;
   startup is fire-and-forget so the entry reports "loaded" half-started.
   Fix: one import line + a regression test.
2. **panel_protocol.py:135 — blocking `urlopen(timeout=20)` in an async handler**
   (`/checksum_firmware`, hit by EVERY panel at EVERY boot). GitHub slow/offline =
   HA's whole event loop frozen up to 20 s per boot. The sibling view at :174
   already offloads correctly. Fix: `await hass.async_add_executor_job(...)`.
3. **Firmware: unauthenticated MQTT command plane → full panel takeover chain.**
   Plain `mqtt://`, plaintext NVS creds, forged `register_accept` adopts an
   attacker-chosen manager IP, then OTA runs over plain HTTP. Any LAN device can
   reboot/relay-control/reflash every panel.
4. **Firmware: OTA integrity claimed but not enforced.** `ota.cpp:280` discards
   the checksum (`(void)checksum;`); the downgrade guard is a `strstr("0.")` sniff
   of the first 80 bytes. Fix: actually hash the stream; parse x.y.z from the
   manifest; long-term: app signing.

## 4. HIGH FINDINGS

- **Engine update can downgrade** (`updates.py:102,140`): string equality only;
  nothing compares the bundle against the INSTALLED version; `update_available`
  uses `!=` (a lower published version is offered). Fix: `version_key` gate + `>`.
- **Non-atomic engine swap** (`updates.py:146-153`): failure between the two
  renames destroys the engine dir (rollback only removes staging).
- **mDNS thread → shared state + ws sends from a foreign thread**
  (`discovery.py:40-82` → `hub.emit` → `connection.send_message`); the browser is
  also never cancelled (`stop()` calls a Thread object; TypeError swallowed) —
  reloads accumulate browsers.
- **`generate_project` runs on the event loop** (`display_service.py:265`):
  copytree + PIL art + font subprocesses, seconds of CPU per Send. Only the
  compile is offloaded.
- **app.js stored XSS**: panel log lines / node names interpolated unescaped into
  innerHTML (`app.js:2893-2900`); attribute-injection via unescaped design values
  in `value=`/`title=` (2516, 2671, 2612).
- **app.js save→push→refresh→repaint loop** (Symptom A): save triggers BOTH its
  own `_refresh()` AND the backend's `panels_changed` → second `_refresh()` →
  full `_paint()` → re-bound handlers can re-save. The P610 list-only fix was
  applied only to the room picker; tile/button pickers still full-repaint per
  keystroke.
- **release_gate.py is weak**: `_vkey` compares prerelease suffixes as strings
  (`b100 < b36 < b4`); the test check is a `"failed" not in output` substring;
  the zip-vs-tree check covers only 4 files; tag==HEAD checked locally only.

## 5. SYMPTOM ROOT-CAUSES (the user's reports)

- **Pickers show all entities**: tile/button pickers call `_entities(query)` with
  NO domain filter (app.js:2784, 2832); the button picker pre-fills the input
  with the bound entity's name while the actual query state is empty — visible
  query ≠ real query.
- **12H saves but preview stays 24H**: preview clock is a static sample
  (`app.js:748`); the optimistic in-place write is clobbered by a `panels_changed`
  refresh that lands before the save is applied; type-gate drops are silent
  (`store.py:159` bool-only, UI says "saved").
- **Progress 0→95→100**: the backend emits only 2 stages and NO progress; the
  only percent source is the firmware's coarse `update_progress` (jumps to 95).
  Frontend renders faithfully what it gets.
- **Forecast "deactivated but shown"**: the deactivation DOES work in the real
  Send (proven, §1-§2). The first audit render that showed it was a HARNESS
  artifact (it skipped the `ss_shows` merge) — harness fixed, re-verified.

## 6. MEDIUM (condensed)

- Kit copy leak: every free-size design save leaks a full kit copy into
  `/tmp/nsp_ss_clamp_*` (6 leaked dirs confirmed on this host).
- Unload calls `hass.async_remove_frontend_panel` — does not exist on HA 2026.2.3;
  the real `async_unregister_panel` is dead code.
- Startup fire-and-forget: entry marked loaded even if `async_start` fails.
- `set_panel` echoes the REQUESTED fields as "applied" (silent rejections hidden).
- `ws_update_status` is the only handler without `_admin` (triggers 2 GitHub
  fetches per call).
- Corrupt `.storage` kills startup (`Room(**x)` not defensive).
- Unauthenticated `/download_tft_*` can flip a panel's stored `model` (region).
- 5 fire-and-forget `async_save()` calls with no error handling.
- 13 unclosed file handles in display.py; late-binding closure at display.py:1552
  (weather-glyph bake region).
- app.js: `_unsubStates` leak on disconnect; delete-room guard lives in the
  binding, not `_delRoom`; `_SS_KIT`/`_SS_ZI_ADV` hardcoded mirrors of backend
  compiler constants (silent preview desync risk).
- Firmware: MD5-only integrity chain; unbounded MQTT fragment reassembly (heap
  DoS); evergreen manifest `url` not host-pinned; coredump endpoint unauth
  (can contain NVS secrets).

## 7. RECOMMENDED FIX ORDER

1. mqtt.py import (1 line, Critical crash class) + gate the urlopen (1 line).
2. Studio loop fix (C1) + XSS/attribute escaping (C2/H1) + picker filters (H2)
   + 12H race (H3) — one app.js release, each claim pinned by a test (RULE-R1).
3. updates.py version gate + atomic swap rollback.
4. discovery thread marshalling + browser.cancel; generate_project offload.
5. release_gate.py hardening (numeric ladder key, returncode check, full zip
   hash, `git ls-remote` tag check).
6. Firmware security program (mqtts, checksum enforcement, manifest host pin,
   fragment cap) — biggest work, plan separately.
7. Hygiene sweep (ruff 181 findings) + TemporaryDirectory + unload fixes.

## Audit artifacts

- Renders: `/tmp/opencode/audit_<mac>_screensaver.png`, `audit_<mac>_dash_1.png`
- Live fetches (read-only): `/tmp/opencode/live_designs.json`, `live_photos/`,
  `live_tft_<mac>.tft`, served-vs-local TFT md5s in this session's record
- Harness: `/tmp/opencode/p594_render.py` (rebuilt)
- Read-only live gateway: `/tmp/opencode/nsp_live_read.py` (whitelist-enforced)
- Uncommitted harness edits: `conftest.py` (event-loop hook),
  `tests/test_p616e_rooms_ws_flow.py` — commit with the next gated release.
