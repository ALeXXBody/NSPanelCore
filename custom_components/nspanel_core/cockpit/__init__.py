"""NSPanel Cockpit — the rewrite (P500).

The whole app, from zero, on the Home Climate architecture:

- the UI = a panel_custom web component INSIDE Home Assistant (HA hands it
  the live hass object — zero auth, zero tokens, zero own servers);
- the data = HA's own websocket API (callWS + the subscriptions);
- the MQTT = HA's mqtt integration (the broker from HA's config);
- the panel OTA = the safe serving rules carried from the ledger (N3).

The old app's store migrates once (the panels/rooms/settings).
"""
