# NSPanel Cockpit — the rewrite from zero (P500)

The user's order: "A REWRITE! FROM 0!!!! THE WHOLE APP!!! LATEST
TECHNOLOGIES!!! NEW GUI, NEW STYLE, NEW GRAPHICS, NEW EVERYTHING!!!!
GLASSHOUSE /COCKPIT STYLE, SAME AS HOME CLIMATE CONTROL!"

## The architecture — the Home Climate pattern, nothing else

1. **panel_custom web component** — the UI runs INSIDE Home Assistant's
   frontend. HA hands it the live `hass` object. No standalone pages, no
   iframes, no token chases, no session cookies, no auth layer. EVER.
2. **HA's own websocket API for ALL data** — `hass.callWS` for the
   commands, `hass.connection.subscribe` for the live pushes. Zero private
   servers. (The STOMP era is dead and stays dead.)
3. **MQTT via HA's mqtt integration only** — the broker comes from HA's
   own config. The app never holds broker credentials.
4. **Zero auth, everywhere, forever.** The HA frontend authenticates; the
   websocket commands inherit it. `_nspanel_auth_ok`-style code is
   FORBIDDEN in the rewrite.
5. **The setup portal on the panel** (the AP → 192.168.1.1) — the panel's
   own provisioning, untouched.

## The ledger-derived non-negotiables (the mistakes that must not repeat)

| # | The rule | The ledger origin |
|---|---|---|
| N1 | The discovery NEVER offers an accepted panel; the accept removes the entry | P412 (the accept loop) |
| N2 | The manager never flashes a panel on its own — the updates are explicit actions only | P409 (the Kitchen panel) |
| N3 | The OTA serving: the Special (migration) build is the DEFAULT for any requester not positively identified as a Core-family panel | P405 (the Dressing wedge) |
| N4 | No push without a complete config — an empty broker config is refused with 409 | P413 (the wiped MQTT) |
| N5 | The engine/data lives OUTSIDE the component dir — HACS's backup never copies it | P407 (the 2-minute updates) |
| N6 | The release assets: the version probes + the stable aliases + the cache-busted fetches | P407/P410b (the stale CDN) |
| N7 | The version-equal content drift: the fingerprint, not the version string | P410 (the stale runtime engine) |
| N8 | No feature ships without its test in the same commit | Every "done but not delivered" |
| N9 | The UI files ship with the version probe so the stale-UI trap cannot recur | P410 (the studio button) |
| N10 | The family-aware identity: the manager-family panels are FIRST-CLASS (the bridge, not the afterthought) | P388/P412 |

## The build phases

- **P1 (this session): the foundation** — the integration skeleton, the
  websocket API (the panels, the live status, the commands), the
  panel_custom cockpit UI (the glasshouse style), the MQTT, the discovery
  with N1, the OTA serving with N3, the store migration from the old app.
- **P2: the panel management depth** — the settings, the per-panel config,
  the room editor, the OTA progress UI.
- **P3: the dashboards/studio** — the glasshouse studio, the HMI kit
  integration (the engine, outside the component per N5).
- **P4: the migration tools** — the Special build, the topic bridge, the
  Tasmota/ESPHome families.

## The style (extracted from the user's Home Climate app)

- The surfaces: `linear-gradient(160deg, rgba(255,255,255,.05),
  rgba(255,255,255,.02) 55%, rgba(0,0,0,.12))` — the layered glass
- The accents: `#67e1f7` cyan, `#3ecf8e` green, `#ffb469` amber,
  `#ef5350` red
- The text: `#e8ecf1` primary, `#9aa7b5` muted
- The radii: 14px cards, 12px controls, 999px pills
- The font: system-ui stack
