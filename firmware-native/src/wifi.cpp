/* NSPanel Core — WiFi station + config AP fallback. */

#include "esp_wifi.h"
#include "mdns.h"
#include <cstring>
#include <string>
#include "esp_event.h"
#include "protocol.h"
#include "config.h"

static bool s_connected = false;
static int s_rssi = 0;
static char s_ip[16] = "";
static bool s_ap_up = false;
static bool s_ap_mode_flag = false;
bool nsp_wifi_is_ap_mode(void) { return s_ap_mode_flag; }
void nsp_wifi_set_ap_mode(bool v) { s_ap_mode_flag = v; }

bool nsp_wifi_connected(void) { return s_connected; }
int nsp_wifi_rssi(void) {
    /* P361 (audit M10): the RSSI was read once at GOT_IP and carried the
     * connect-time value for the whole uptime — a degrading link looked
     * perfect. Refresh on every read (the status report polls every 30 s). */
    if (s_connected) {
        wifi_ap_record_t ap;
        if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) s_rssi = ap.rssi;
    }
    return s_rssi;
}
std::string nsp_wifi_ip(void) { return s_ip; }

static void on_wifi_event(void *arg, esp_event_base_t base, int32_t id, void *data) {
    switch (id) {
    case WIFI_EVENT_STA_START:
        esp_wifi_connect();
        break;
    case WIFI_EVENT_STA_DISCONNECTED:
        s_connected = false;
        s_ip[0] = '\0';
        esp_wifi_connect();  // retry; the config AP path owns the fallback UX
        break;
    default:
        break;
    }
}

extern void nsp_mqtt_start(const std::string &hostname);

static void on_ip_event(void *arg, esp_event_base_t base, int32_t id, void *data) {
    ip_event_got_ip_t *ev = (ip_event_got_ip_t *)data;
    snprintf(s_ip, sizeof(s_ip), IPSTR, IP2STR(&ev->ip_info.ip));
    s_connected = true;
    extern void nsp_config_server_start(void);
    if (g_cfg.mqtt_server.empty()) {
        // Migration/completion path (P148): WiFi recovered from NVS but the
        // MQTT settings are not known — serve the completion form on the
        // panel's LAN address (mDNS: nspanelcore.local) instead of MQTT.
        nsp_config_server_start();
    } else {
        nsp_mqtt_start(g_cfg.wifi_hostname);
    }
    esp_wifi_sta_get_ap_info(nullptr);  // triggers RSSI cache
    wifi_ap_record_t ap;
    if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) s_rssi = ap.rssi;
}

void nsp_wifi_start(void) {
    s_ap_mode_flag = false;  // P184: station mode — the web UI root switches on this
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_wifi_event, nullptr));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_ip_event, nullptr));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    // P186 fail-safe: modem power-save OFF — the panel is mains-powered and
    // the link was flapping every few minutes (manager marked it offline,
    // live MQTT commands landed in the dark). Stability over power draw.
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
#ifdef NSP_SPECIAL_BUILD
    /* NSPanel Core Special (P388-P390, user design): the SPECIAL firmware
     * is the migration/recovery image. On a panel migrated from a foreign
     * firmware (NSPanel Manager et al) the Core config is empty BUT the
     * NVS still holds the previous firmware's WiFi credentials (the
     * standard ESP-IDF WiFi storage - untouched by the app-slot flash).
     * An empty config ssid -> use the NVS-stored credentials instead of
     * dropping to the AP: "it should keep the wifi settings". */
    if (g_cfg.wifi_ssid.empty()) {
        ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_FLASH));
        ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
        ESP_ERROR_CHECK(esp_wifi_start());
        esp_wifi_connect();
    } else {
        wifi_config_t wcfg = {};
        strncpy((char *)wcfg.sta.ssid, g_cfg.wifi_ssid.c_str(), sizeof(wcfg.sta.ssid) - 1);
        strncpy((char *)wcfg.sta.password, g_cfg.wifi_psk.c_str(), sizeof(wcfg.sta.password) - 1);
        ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
        ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wcfg));
        ESP_ERROR_CHECK(esp_wifi_start());
    }
#else
    wifi_config_t wcfg = {};
    strncpy((char *)wcfg.sta.ssid, g_cfg.wifi_ssid.c_str(), sizeof(wcfg.sta.ssid) - 1);
    strncpy((char *)wcfg.sta.password, g_cfg.wifi_psk.c_str(), sizeof(wcfg.sta.password) - 1);
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wcfg));
    ESP_ERROR_CHECK(esp_wifi_start());
#endif
    /* P310: cap the radio's TX power. The RF power-up burst is the single
     * largest current draw in the entire boot, and the user's boot log shows
     * the panel dying exactly there. 13 dBm is plenty for a LAN panel a few
     * meters from its access point, and it cuts the burst current roughly in
     * half. The modem stays in NONE power-save (P186 stability rule). */
    esp_wifi_set_max_tx_power(52);
    // Advertise the config page by name during migration/completion.
    ESP_ERROR_CHECK(mdns_init());
    mdns_hostname_set("nspanelcore");
    mdns_service_add("NSPanelCore", "_http", "_tcp", 80, nullptr, 0);
}
