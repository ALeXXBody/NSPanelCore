"""NSPanel Cockpit — the constants."""
DOMAIN = "nspanel_cockpit"

# the websocket command prefix: cockpit/...
WS_PREFIX = DOMAIN

# the MQTT topics (the same wire protocol the panels speak — carried from
# the NSPanel ecosystem, unchanged on the wire)
TOPIC_PANEL_COMMAND = "nspanel/{mac}/command"
TOPIC_PANEL_STATUS = "nspanel/{mac}/status"
TOPIC_PANEL_LOG = "nspanel/{mac}/log"
TOPIC_MANAGER_STATUS = "nspanel/mqttmanager_{addr}/status"

# the discovery
MDNS_ESPHOME = "_esphomelib._tcp.local."
NSPANEL_PROJECT_TOKENS = ("nspanel", "nspanel_ha_blueprint", "nspanel-easy")

# the OTA
SPECIAL_APP_MD5 = None  # computed at serving time
