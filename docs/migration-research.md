# NSPanel (original) firmware ecosystem — the migration research (P387)

The migration goal (user order): a migration mechanism for ALL the major
NSPanel firmwares. The minimum: keep the WiFi and MQTT connection; NSPanel
Core recognizes the panel, adds it, indicates what firmware it has, and
offers the migration firmware; after the flash the panel accepts the normal
NSPanel Core update process.

## The ecosystem matrix

| Firmware | Base | Update mechanism | Recognition signal | Migration bridge |
|---|---|---|---|---|
| NSPanel Manager (NSPManager/NSPanelManager) | ESP-IDF app, protobuf-c over MQTT | The panel POLLS its manager's HTTP: `checksum_firmware`, `checksum_data_file`, `download_firmware`, `download_data_file` (the identical names to NSPanel Core's own endpoints - the Core's HTTP surface was born from this project). The manager's accept reply carries address+port and the panel re-points its polls. | The protobuf register/status (the legacy parser) | DONE-class: the commands are IDENTICAL ("firmware_update"/"tft_update"); the bridge = publish on the MAC topic (`nspanel/<MAC>/command`) + the accept re-point |
| joBr99 nspanel-lovelace-ui (the largest Tasmota community) | Tasmota | Tasmota OTA: `OtaUrl <url>` + `Upgrade 1` on `cmnd/<topic>/...`; the telemetry on `tele/<topic>/...` | The Tasmota MQTT signatures: the LWT (the retained birth/death on tele/<topic>/LWT), the STATUS payloads | Bridge: the Core publishes the Tasmota OTA commands pointing at the Core's served binary. The WiFi lives in the standard NVS WiFi storage - the adoption mechanism works |
| Blackymas NSPanel_HA_Blueprint / NSPanel Easy | ESPHome | The ESPHome native API/OTA (port 6053) + the optional web upload | The mDNS `_esphomelib._tcp` advertisement (the zeroconf browser) | Phase 2: an ESPHome OTA client (the protocol implementation). The recognition is easy |
| sairon esphome-nspanel-lovelace-ui | ESPHome | As above | As above | Phase 2 |
| Sonoff stock (eWeLink) | The Sonoff cloud | The cloud OTA only | Not visible on the local broker | NO local bridge - the serial (USB) flash is required (the honest limitation) |

## Why the WiFi survives every flashable family

All of them are ESP-IDF apps storing the WiFi credentials in the standard
NVS WiFi storage (`nvs.net80211`). The app-slot (and even the data-file)
OTA never touches the NVS partition. The NSPanel Core migration build
adopts them on first boot: the config empty + the NVS WiFi present ->
adopt -> fetch the broker/panel config from the Core over HTTP -> reboot
into the fully configured Core.

## The migration flow per family (the designed end-state)

1. The panel appears on the shared MQTT broker (its own telemetry) or
   mDNS (ESPHome) - the Core recognizes the FAMILY and shows the distinct
   status ("NSPanel Manager firmware", "Tasmota firmware", ...).
2. The user starts the migration: the Core serves the migration build at
   the family's own update path (the NSPanel Manager: the panel pulls it
   itself; the Tasmota: the OtaUrl+Upgrade publish; the ESPHome: phase 2).
3. The migration build boots on the panel: the NVS WiFi adoption -> the
   broker/panel config fetched from the Core -> reboot into the
   configured Core.
4. The normal NSPanel Core update process takes over (the same OTA the
   Core panels use).
