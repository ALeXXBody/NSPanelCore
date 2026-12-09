"""NSPanel Core — the constants (the single source, the whole integration)."""
DOMAIN = "nspanel_core"

# the websocket command prefix: nspanel_core/...
WS_PREFIX = DOMAIN

# the MQTT topics (the same wire protocol the panels speak — unchanged on
# the wire, carried from the ecosystem)
TOPIC_PANEL_COMMAND = "nspanel/{mac}/command"
TOPIC_PANEL_STATUS = "nspanel/{mac}/status"
TOPIC_PANEL_LOG = "nspanel/{mac}/log"

# the discovery (N1: the device's OWN declared project — never a name guess)
MDNS_ESPHOME = "_esphomelib._tcp.local."
NSPANEL_PROJECT_TOKENS = ("nspanel", "nspanel_ha_blueprint", "nspanel-easy")
