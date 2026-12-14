/* NSPanel Core — app entry: NVS, WiFi, MQTT, display, housekeeping.
 *
 * Boot order (all lessons baked in):
 * NVS → config → display init (gentle, never power-cycle) → WiFi → MQTT →
 * registration (immediate + every 5 min) → status reports (30s, version
 * included) → OTA watchdog check (1s).
 */

#include "esp_event.h"
#include "esp_timer.h"
#include "nvs_flash.h"
#include "esp_system.h"
#include "esp_mac.h"
#include "esp_adc/adc_oneshot.h"
#include <cstdio>
#include <string>
#include "protocol.h"
#include "config.h"

extern void nsp_wifi_start(void);
extern bool nsp_wifi_connected(void);
extern int nsp_wifi_rssi(void);
extern std::string nsp_wifi_ip(void);
extern void nsp_mqtt_start(const std::string &hostname);
extern void nsp_mqtt_send_register(void);
extern bool nsp_display_reprobe(void);  // P312
extern void nsp_web_log(const std::string &line);
extern void nsp_mqtt_publish_log(const char *msg);
extern void nsp_screensaver_idle_poll(void);  // P356: FILE SCOPE — the P160 trap
                                              // (an extern declared inside
                                              // extern "C" app_main gets C
                                              // linkage and never links)
extern void nsp_mqtt_publish_status_report(const std::string &ip, int rssi,
                                           int heap_pct, float temperature,
                                           const std::string &warnings);
extern void nsp_display_init(void);
extern const char *nsp_display_warning(void);
extern void nsp_ota_watchdog_feed_check(void);
extern "C" void nsp_ota_confirm(void);  // file scope: in-body extern "C"
    // declarations are illegal inside app_main
extern void nsp_display_touch_task_start(void);
extern void nsp_relay_init(void);
extern void nsp_button_task_start(void);  // P259: FILE scope (the extern-C-app_main linkage trap)
    // declaration inside extern "C" app_main would get C linkage (P160)
extern float nsp_temperature(void);
extern void nsp_ota_start(void);  // P187: FILE scope — the extern-"C"-
    // inside-app_main linkage trap (third time — always declare at file scope)
extern bool nsp_web_start(bool ap_mode);  // P184: FILE scope — the
    // extern-"C"-inside-app_main linkage trap (hit again, P160 lesson)

static std::string s_mac;
static int64_t s_last_register_us = 0;
static int64_t s_last_otacheck_us = 0;
static int64_t s_last_report_us = 0;
static int64_t s_last_revive_us = 0;

void nsp_setup_ap_start(void);  // declared at FILE scope — inside the
                               // extern "C" app_main it would get C linkage
                               // and never link against the C++ definition

/* P178 fix: the v1 firmware reads analogRead(38) — the NTC divider is on
 * GPIO38 = ADC1_CH2 (the old comment claimed GPIO39/CH7, which reads a
 * floating input and produced 132.1 then 0.0). */
#include "esp_adc/adc_oneshot.h"
#include <cmath>
static adc_oneshot_unit_handle_t s_adc = nullptr;
static bool s_adc_init = false;
float nsp_temperature() {
    if (!s_adc_init) {
        adc_oneshot_unit_init_cfg_t init = {};
        init.unit_id = ADC_UNIT_1;
        if (adc_oneshot_new_unit(&init, &s_adc) != ESP_OK) return 0.0f;
        adc_oneshot_chan_cfg_t chan = { .atten = ADC_ATTEN_DB_12, .bitwidth = ADC_BITWIDTH_12 };
        if (adc_oneshot_config_channel(s_adc, ADC_CHANNEL_2, &chan) != ESP_OK) return 0.0f;
        s_adc_init = true;
    }
    int raw = 0;
    if (adc_oneshot_read(s_adc, ADC_CHANNEL_2, &raw) != ESP_OK) return 0.0f;
    extern float nsp_ntc_temp(int raw);  // pure, host-tested (temp_math.cpp)
    return nsp_ntc_temp(raw);
}


static void nsp_boot_log_line(const char *line) {
    nsp_mqtt_publish_log(line);  // P315: writes the web buffer AND MQTT — one line
}

extern void nsp_fault_capture_install(void);  // P317: file scope (P160)
extern std::string nsp_fault_dump(void);
extern int nsp_ota_state_id(void);  // P596: non-zero while an update runs

extern "C" void app_main(void) {
    /* P317: capture the IDF's own death diagnostics (task_wdt names the
     * starving tasks) BEFORE anything else can crash. */
    nsp_fault_capture_install();
    /* P310: the console must tell the whole boot story — who started us, what
     * we completed, and what the PREVIOUS reset was (POWERON = power rail,
     * SW = our own esp_restart, BROWNOUT/RTCWDT = a real fault). The app used
     * to be silent here, so a boot-log capture could not say who killed it. */
    {
        int cause = (int)esp_reset_reason();
        const char *name = "OTHER";
        switch (cause) {
            case 1: name = "POWERON"; break;
            case 2: name = "SW"; break;
            case 3: name = "PANIC"; break;
            case 4: name = "INT_WDT"; break;
            case 5: name = "TASK_WDT"; break;
            case 6: name = "WDT"; break;
            case 7: name = "DEEPSLEEP"; break;
            case 8: name = "BROWNOUT"; break;
            case 9: name = "SDIO"; break;
            default: name = "OTHER"; break;
        }
        printf("[app] boot: fw " FW_VERSION " — previous reset: %s (%d)\n", name, cause);
        /* P312: the reset reason must be VISIBLE where the user can read it —
         * the panel's own web UI and the manager's log topic. The serial
         * console is rarely attached; the web UI always is. The crash-loop
         * diagnosis (the user's panel) was blind without this. */
        {
            char l[96];
            snprintf(l, sizeof(l), "boot: fw " FW_VERSION " — previous reset: %s (%d)", name, cause);
            nsp_boot_log_line(l);
        }
    }
    ESP_ERROR_CHECK(nvs_flash_init());  // factory NVS holds config
    printf("[app] nvs ok; loading config\n");
    nsp_config_load();
    {
        char l[96];
        snprintf(l, sizeof(l), "stage: config loaded (wifi=%s)", 
                 g_cfg.wifi_ssid.empty() ? "unset" : "set");
        nsp_web_log(std::string(l));
    }
    printf("[app] config loaded: hostname=%s mqtt=%s manager=%s\n",
           g_cfg.wifi_hostname.c_str(),
           g_cfg.mqtt_server.empty() ? "<unset>" : g_cfg.mqtt_server.c_str(),
           g_cfg.manager_address.empty() ? "<unset>" : g_cfg.manager_address.c_str());

    uint8_t mac[6];
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    char macbuf[18];
    snprintf(macbuf, sizeof(macbuf), "%02X:%02X:%02X:%02X:%02X:%02X",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
    s_mac = macbuf;
    g_mac = macbuf;

    // Display FIRST, gently — never blocks the network path (P130).
    nsp_temperature();  // P279 LOW fix: the ADC unit initialized once at boot
                        // (two concurrent first calls raced the unit creation)
    nsp_relay_init();
    nsp_display_init();
    nsp_display_touch_task_start();
    nsp_button_task_start();  // P259: the buttons on a 50 ms task

    if (g_cfg.wifi_ssid.empty()) {
        // Unconfigured (fresh NVS): the setup AP owns first boot.
        nsp_setup_ap_start();
    } else {
        nsp_wifi_start();  // station; nsp_wifi registers the GOT_IP handler
        nsp_web_start(false);  // P184: the panel's own web UI
    }

    for (;;) {
        int64_t now = esp_timer_get_time();
        /* P361 (audit L1): the screensaver idle poll ran INSIDE the
         * wifi-connected gate — with WiFi down (but the display alive),
         * the screensaver never re-activated. The poll is display-side:
         * it runs every housekeeping pass, gate or no gate. */
        nsp_screensaver_idle_poll();
        if (nsp_wifi_connected()) {
            // P135: re-register every 5 minutes
            if (now - s_last_register_us > (int64_t)REREGISTRATION_PERIOD_MS * 1000) {
                extern void nsp_mqtt_send_register(void);
                nsp_mqtt_send_register();
                s_last_register_us = now;
            }
            // P187: SELF-DRIVEN update check — the panel fetches the manager's
            // checksum itself every 5 min (bounded retry inside the task).
            // No MQTT command dependency: a flapping link cannot strand updates.
            if (nsp_wifi_connected() && !g_cfg.manager_address.empty() &&
                now - s_last_otacheck_us > (int64_t)REREGISTRATION_PERIOD_MS * 1000) {
                nsp_ota_start();
                s_last_otacheck_us = now;
            }
            // P312: periodic display revival — while the display is dead,
            // retry its handshake every 30 s; the moment it answers, the
            // panel resumes full display operation by itself.
            if (now - s_last_revive_us > (int64_t)STATUS_REPORT_PERIOD_MS * 1000) {
                nsp_display_reprobe();
                s_last_revive_us = now;
            }
            // Status report every 30s — every 3 s while an update is in
            // progress, so the Studio's live preview shows the transfer's
            // progress bar filling (P596: the 30 s cycle covered the whole
            // transfer: the bar sat at 0% until it hit 100%)
            int64_t report_period = STATUS_REPORT_PERIOD_MS;
            if (nsp_ota_state_id() != 0) report_period = 3000;
            if (now - s_last_report_us > report_period * 1000) {
                {
                    char l[64];
                    snprintf(l, sizeof(l), "stage: 30s report (uptime %lld s)",
                             (long long)(now / 1000000LL));
                    nsp_web_log(std::string(l));
                }
                /* P361 (audit M5): ONE heap semantic everywhere — used %,
                 * from the CURRENT free heap (the web UI's own formula was
                 * the same but computed from current while the status
                 * report used the low-water mark of the FREE fraction —
                 * two contradictory numbers on two surfaces). */
                uint32_t heap = esp_get_free_heap_size();
                int pct = 100 - (int)((100ULL * heap) / 320000);
                if (pct < 0) pct = 0;
                if (pct > 100) pct = 100;
                nsp_mqtt_publish_status_report(
                    nsp_wifi_ip(), nsp_wifi_rssi(), pct,
                    nsp_temperature(), nsp_display_warning());
                s_last_report_us = now;
            }
        }
        nsp_ota_watchdog_feed_check();
        // P259: nsp_button_scan() moved OUT of this 1 s loop — the buttons
        // now run on their own 50 ms task (a press waited up to 1 s here).
        // P171 fix: confirm the running app once the panel is functional —
        // without this the bootloader rolls back on the next reboot
        // (the native fw confirmed nothing and was eaten after OTA).
        nsp_ota_confirm();  // P133 seatbelt (native)
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}
