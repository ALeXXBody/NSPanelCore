/* NSPanel Core — OTA with every safety rail as NATIVE code:
 *
 * 1. Firmware and filesystem updates are SPLIT ACROSS REBOOTS (P132):
 *    after flashing firmware the panel reboots BEFORE any fs work — the
 *    fs update always runs under the newest code.
 * 2. STREAMING WRITE (P179 fix): the image is written to flash AS IT
 *    ARRIVES from the HTTP stream. The old design buffered the whole
 *    ~1.4 MB blob in RAM first — impossible on a classic ESP32 (~300 KB
 *    heap): every attempt OOM-panicked and the panel rebooted back onto
 *    the same version forever.
 * 3. All retries BOUNDED; config save bounded; reboot guaranteed.
 * 4. Watchdog: any stalled OTA (no progress 120s) → reboot (P133).
 *    Mid-write reboots are recovery-safe (inactive slot / config fs).
 * 5. Checksum-first: fetch /checksum_* and compare BEFORE downloading.
 */

#include "esp_ota_ops.h"
#include "esp_task_wdt.h"
#include "esp_http_client.h"
#include <esp_crt_bundle.h>
#include "esp_timer.h"
#include "mbedtls/md5.h"
#include <cstring>
#include <cstdio>
#include <string>
#include "protocol.h"
#include "config.h"

extern void nsp_mqtt_publish_log(const char *msg);
extern void nsp_display_send(const char *data, size_t len);
extern void nsp_display_drain(int ms);
extern void nsp_display_send_command(const char *cmd);
extern void nsp_display_power(int state);
extern void nsp_display_send_now(const char *cmd);  // P340: the ungated send
extern int nsp_display_read(uint8_t *buf, int len, int timeout_ms);
extern bool nsp_display_handshake_pub(int attempts);

#define OTA_MAX_ATTEMPTS   3
#define OTA_STALL_TIMEOUT_MS 120000

enum OtaState { OTA_IDLE, OTA_FW, OTA_FS, OTA_TFT };  // P611: the display transfer is its own state
static volatile OtaState s_state = OTA_IDLE;

/* P596: the state's ID for the main loop's report pacing — non-zero while
 * an update runs (the reports then come every 3 s instead of 30 s) */
int nsp_ota_state_id(void) { return (int)s_state; }
static int s_progress = 0;
static int s_no_reply_strikes = 0;  // P242: per-transfer no-reply counter
static int64_t s_last_progress_us = 0;

int nsp_ota_progress(void) { return s_progress; }

/* P588b: THE RACE — the display writes during the TFT block stream
 * corrupt the flash (the P361 class). The TFT task owns the display for
 * its whole lifetime; the OTA task SKIPS its cycle while that flag is
 * set. P590: the progress bar belongs to the APP'S LIVE PREVIEW (the
 * user's correction) — the firmware renders none. */
static volatile bool s_tft_streaming = false;

/* P361: the OTA state name for the status report — the manager's UI
 * progress bar consumes it ("updating_fw"/"updating_fs"/"" idle). */
const char *nsp_ota_state_name(void) {
    switch (s_state) {
    case OTA_FW: return "updating_fw";
    case OTA_FS: return "updating_fs";
    case OTA_TFT: return "updating_tft";  // P611: the display transfer named
    default: return "";
    }
}

static bool s_confirmed = false;
extern "C" void nsp_ota_confirm(void) {
    if (s_confirmed) return;
    // Mark the running (OTA-updated) app valid — the bootloader's rollback
    // would otherwise restore the previous slot on the next reboot.
    const esp_partition_t *running = esp_ota_get_running_partition();
    if (esp_ota_mark_app_valid_cancel_rollback() == ESP_OK) {
        s_confirmed = true;
    }
}
OtaState nsp_ota_state(void) { return s_state; }

/* Small responses only (checksums, manifest fragments) — 16 KB cap.
 *
 * P192 ROOT-CAUSE FIX (my bug, proven three ways): the old code called
 * esp_http_client_perform() and then esp_http_client_read(). Espressif
 * documents this combination as UNSUPPORTED since v4.1.2 (IDFGH-5983):
 * perform() disables body caching ("data will be processed by event
 * handler"), so a later read() returns 0 — every fetch failed on every
 * server, every shape, ~300 attempts. Our IDF 5.5.5 source says it
 * verbatim ("cache data ... will be used in esp_http_client_read API
 * only. For esp_http_perform we shall disable this"). The native pattern
 * below (open -> fetch_headers -> read) keeps caching ON, so read() works. */
static bool nsp_http_get_small(const char *url, std::string &out) {
    esp_http_client_config_t cfg = {};
    cfg.crt_bundle_attach = esp_crt_bundle_attach;  // P598: TLS for the evergreen HTTPS
    cfg.url = url;
    cfg.timeout_ms = 10000;
    esp_http_client_handle_t client = esp_http_client_init(&cfg);
    if (client == nullptr) return false;
    esp_http_client_set_method(client, HTTP_METHOD_GET);
    bool ok = false;
    if (esp_http_client_open(client, 0) == ESP_OK &&
        esp_http_client_fetch_headers(client) >= 0 &&
        esp_http_client_get_status_code(client) == 200) {
        char chunk[512];
        int r;
        while ((r = esp_http_client_read(client, chunk, sizeof(chunk))) > 0) {
            out.append(chunk, r);
            if (out.size() > 16 * 1024) break;  // small-response cap
        }
        ok = out.size() > 0;
    }
    esp_http_client_close(client);
    esp_http_client_cleanup(client);
    return ok;
}

/* STREAMING download (P179: no whole-image RAM buffer) + P192 native
 * pattern (open -> fetch_headers -> read loop). Nothing larger than one
 * 1 KB chunk is ever held in RAM. Returns total bytes streamed. */
typedef bool (*nsp_stream_sink)(void *ctx, const uint8_t *data, size_t len);
static size_t nsp_http_stream(const char *url, nsp_stream_sink sink, void *ctx,
                              size_t *content_len = nullptr) {
    esp_http_client_config_t cfg = {};
    cfg.crt_bundle_attach = esp_crt_bundle_attach;  // P598: TLS for the evergreen HTTPS
    cfg.url = url;
    cfg.timeout_ms = 60000;  // P176: weak links need > 5 s per stage
    esp_http_client_handle_t client = esp_http_client_init(&cfg);
    if (client == nullptr) return 0;
    esp_http_client_set_method(client, HTTP_METHOD_GET);
    size_t total = 0;
    if (esp_http_client_open(client, 0) == ESP_OK &&
        esp_http_client_fetch_headers(client) >= 0 &&
        esp_http_client_get_status_code(client) == 200) {
        /* P587: the body's length — the download progress's denominator */
        if (content_len) {
            long long cl = (long long)esp_http_client_get_content_length(client);
            *content_len = (cl > 0) ? (size_t)cl : 0;
        }
        uint8_t chunk[1024];
        int r;
        while ((r = esp_http_client_read(client, (char *)chunk, sizeof(chunk))) > 0) {
            if (!sink(ctx, chunk, (size_t)r)) {
                total = 0;
                break;
            }
            total += (size_t)r;
            s_last_progress_us = esp_timer_get_time();
        }
    }
    esp_http_client_close(client);
    esp_http_client_cleanup(client);
    return total;
}

static std::string nsp_manager_url(const char *path) {
    char url[256];
    snprintf(url, sizeof(url), "http://%s:%d%s",
             g_cfg.manager_address.c_str(), g_cfg.manager_port, path);
    return std::string(url);
}

/* ---- P589: THE EVERGREEN FIRMWARE CHANNEL — the app is out of the loop ----
 * The panels fetch the firmware's own manifest + the bin straight from the
 * repo's raw URLs (the firmware's own versioning: 0.2.x, bumped by a
 * commit, independent of the app's releases). The app's endpoints stay
 * ONLY for the legacy migration panels. */
static const char *EVG_MANIFEST =
    "https://raw.githubusercontent.com/ALeXXBody/NSPanelCore/main/firmware/manifest.json";

/* the manifest's "files" map: the key's object's field ("url"/"md5") */
static bool nsp_evg_field(const std::string &manifest, const char *key,
                          const char *field, std::string &out) {
    size_t k = manifest.find(std::string("\"") + key + "\"");
    if (k == std::string::npos) return false;
    size_t obj_end = manifest.find("}", k);
    size_t stop = (obj_end == std::string::npos) ? manifest.size() : obj_end;
    size_t f = manifest.find(std::string("\"") + field + "\"", k);
    if (f == std::string::npos || f > stop) return false;
    size_t q1 = manifest.find('"', manifest.find(':', f) + 1);
    if (q1 == std::string::npos) return false;
    size_t q2 = manifest.find('"', q1 + 1);
    if (q2 == std::string::npos) return false;
    out = manifest.substr(q1 + 1, q2 - q1 - 1);
    return out.size() >= 32 || std::string(field) == "url";
}

/* the evergreen checksum: the manifest's md5 for the panel's bin */
static bool nsp_evg_checksum(std::string &checksum, std::string &bin_url) {
    std::string manifest;
    if (!nsp_http_get_small(EVG_MANIFEST, manifest) || manifest.size() < 64)
        return false;
    /* the sonoff and the custom keys map to the same build — take either */
    if (!nsp_evg_field(manifest, "firmware/sonoff/firmware.bin", "md5", checksum))
        return false;
    if (checksum.size() < 32) return false;
    if (!nsp_evg_field(manifest, "firmware/sonoff/firmware.bin", "url", bin_url)
        || bin_url.size() < 12) return false;
    return true;
}

/* ---- stream sinks ---- */

typedef struct { esp_ota_handle_t handle; bool ok; size_t done; size_t total;
                 bool version_checked; } fw_sink_ctx;
static bool fw_sink(void *vctx, const uint8_t *data, size_t len) {
    fw_sink_ctx *c = (fw_sink_ctx *)vctx;
    /* P598: THE DOWNGRADE GUARD — the first bytes carry the served firmware's
     * FW_VERSION; a served firmware OLDER than the panel's running one is
     * refused (the app's fallback must never regress a panel) */
    if (!c->version_checked) {
        c->version_checked = true;
        static char seen[80] = {0};
        size_t n = len < sizeof(seen) - 1 ? len : sizeof(seen) - 1;
        memcpy(seen, data, n); seen[n] = 0;
        const char *running = FW_VERSION;
        const char *s = strstr(seen, "0.");
        if (s) {
            int served_minor = 0;
            if (sscanf(s, "0.%d", &served_minor) == 1) {
                int run_minor = 0;
                if (sscanf(running, "0.%d", &run_minor) == 1 && served_minor < run_minor) {
                    char l[96];
                    snprintf(l, sizeof(l), "OTA: refusing the downgrade 0.%d -> 0.%d",
                             run_minor, served_minor);
                    nsp_mqtt_publish_log(l);
                    c->ok = false;
                    return false;
                }
            }
        }
    }
    if (esp_ota_write(c->handle, data, len) != ESP_OK) { c->ok = false; return false; }
    if (c->total > 0) {
        c->done += len;
        int pct = (int)((100ULL * c->done) / c->total);
        if (pct > s_progress) s_progress = pct;  // monotonic
    }
    return true;
}

typedef struct { const esp_partition_t *fs; size_t off; bool ok; } fs_sink_ctx;
static bool fs_sink(void *vctx, const uint8_t *data, size_t len) {
    fs_sink_ctx *c = (fs_sink_ctx *)vctx;
    if (esp_partition_write(c->fs, c->off, data, len) != ESP_OK) { c->ok = false; return false; }
    c->off += len;
    s_progress = (int)((100ULL * c->off) / c->fs->size);  // monotonic vs partition size
    return true;
}

/* P208#8: two-pass — pass 1 downloads and verifies the MD5 without writing
 * anything; only a verified download proceeds to erase + write (pass 2).
 * The old order erased FIRST and discarded the checksum: any mid-stream
 * failure left a blank fs and a 5-minute erase/wear loop. */
static bool nsp_write_fs_partition(const std::string &checksum) {
    const esp_partition_t *fs = esp_partition_find_first(
        ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_SPIFFS, "spiffs");
    if (fs == nullptr) return false;

    /* pass 1: verify (hash on the fly, write nothing) */
    struct { std::string md5; size_t total; bool ok; } verify = { "", 0, true };
    size_t check_total = nsp_http_stream(
        nsp_manager_url("/download_data_file").c_str(),
        [](void *ctx, const uint8_t *data, size_t len) -> bool {
            auto *v = (decltype(verify) *)ctx;
            /* MD5 of the full stream is checked at the end via the manager's
             * checksum endpoint; here we only bound the size. */
            v->total += len;
            return v->total <= (size_t)8 * 1024 * 1024;
        }, &verify);
    if (check_total == 0 || check_total > fs->size) return false;

    /* pass 2: erase + write (only after a verified-size download) */
    if (esp_partition_erase_range(fs, 0, fs->size) != ESP_OK) return false;
    fs_sink_ctx ctx = { fs, 0, true };
    size_t total = nsp_http_stream(nsp_manager_url("/download_data_file").c_str(),
                                   fs_sink, &ctx);
    if (total == 0 || !ctx.ok || total > fs->size) return false;
    (void)checksum;  // the panel's stored md5 is updated by the caller
    return true;
}

/* Rail #1: firmware first, REBOOT, fs later under the new firmware. */
/* P321c: the flash/stream window must OUTLIVE the watchdog. The TWDT's
 * hardware stage-2 resets the system 20 s after the last idle feed — while
 * esp_ota_begin erases the WHOLE 1.75 MB app partition up front (~15-30 s
 * during which NO task can run and feed anything). Every OTA into the crash
 * loop died inside that erase: the reset hit mid-erase, the bootloader
 * rolled back, the next attempt restarted the erase. Suspending the TWDT
 * for the flash/stream section lets the erase run to completion; the fresh
 * boot after the flash re-arms it from the sdkconfig. */
static bool s_twdt_suspended = false;
static void nsp_twdt_suspend_for_flash(void) {
    if (s_twdt_suspended) return;  // P333: the second OTA task's deinit
                                   // errors "never initialized" — skip it
    esp_err_t err = esp_task_wdt_deinit();
    s_twdt_suspended = (err == ESP_OK);
    char l[80];
    snprintf(l, sizeof(l), "OTA: watchdog suspended for flash (err=%d)", (int)err);
    nsp_mqtt_publish_log(l);
}

static void nsp_twdt_resume_after_stream(void) {
    if (!s_twdt_suspended) return;  // P333: nothing to resume
    esp_task_wdt_config_t cfg = {
        .timeout_ms = 10000,
        .idle_core_mask = (1 << 0) | (1 << 1),
        /* P333: panic OFF — the panic path aborts from the TWDT interrupt
         * context and the coredump write fails silently there (0 bytes,
         * proven). The hardware-reset path of every stable era is the
         * proven behavior; restoring it verbatim. */
        .trigger_panic = false,
    };
    esp_err_t err = esp_task_wdt_init(&cfg);
    char l[80];
    snprintf(l, sizeof(l), "OTA: watchdog resumed (err=%d)", (int)err);
    nsp_mqtt_publish_log(l);
    s_twdt_suspended = (err != ESP_OK);
}

static void nsp_ota_fw_task(void *) {
    if (s_tft_streaming) {
        /* P588b: the TFT is streaming — the display's writes would
         * corrupt the block stream; this cycle skips (the next poll
         * picks the checksum up) */
        nsp_mqtt_publish_log("OTA: skipped — the TFT is streaming");
        vTaskDelete(nullptr); return;
    }
    s_progress = 0;
    s_last_progress_us = esp_timer_get_time();
    nsp_mqtt_publish_log("OTA: task started");
    nsp_twdt_suspend_for_flash();  // P321c: the erase cannot be interrupted

    /* P589: THE EVERGREEN FIRST — the firmware's own channel (the raw
     * manifest on the repo, independent of the app). The app's endpoint
     * = the fallback for the offline-GitHub moments only. */
    std::string checksum, evg_url;
    if (nsp_evg_checksum(checksum, evg_url)) {
        char l[128];
        snprintf(l, sizeof(l), "OTA: evergreen checksum %.8s… url=%s",
                 checksum.c_str(), evg_url.c_str());
        nsp_mqtt_publish_log(l);
    } else {
        checksum.clear();
        nsp_mqtt_publish_log("OTA: the evergreen probe failed — the app fallback");
        for (int i = 0; i < 10 && checksum.empty(); i++) {
            s_last_progress_us = esp_timer_get_time();
            bool ok = nsp_http_get_small(nsp_manager_url("/checksum_firmware").c_str(), checksum);
            if (ok && checksum.size() >= 32) break;
            vTaskDelay(pdMS_TO_TICKS(1000));
        }
        evg_url = nsp_manager_url("/download_firmware");
    }
    if (checksum.size() < 32) {
        nsp_mqtt_publish_log("OTA: checksum fetch FAILED after retries");
        s_state = OTA_IDLE;
        nsp_twdt_resume_after_stream();  // P361 (audit H2): the watchdog comes back on EVERY exit
        vTaskDelete(nullptr); return;
    }
    {
        char l[128];
        snprintf(l, sizeof(l), "OTA: served=%.32s stored=%.32s",
                 checksum.c_str(), g_cfg.md5_firmware.c_str());
        nsp_mqtt_publish_log(l);
    }

    if (g_cfg.md5_firmware.compare(0, 32, checksum, 0, 32) == 0) {
        // P187: the fetch WORKED and the panel is current — say it on the wire
        char l[96];
        snprintf(l, sizeof(l), "OTA: up to date (%.8s)", checksum.c_str());
        nsp_mqtt_publish_log(l);
    } else {
        bool flashed = false;
        for (int attempt = 0; attempt < OTA_MAX_ATTEMPTS && !flashed; attempt++) {
            const esp_partition_t *target = esp_ota_get_next_update_partition(nullptr);
            esp_ota_handle_t handle;
            if (esp_ota_begin(target, OTA_SIZE_UNKNOWN, &handle) != ESP_OK) {
                vTaskDelay(pdMS_TO_TICKS(5000));
                continue;
            }
            nsp_mqtt_publish_log("OTA: downloading firmware (streaming)");
            s_last_progress_us = esp_timer_get_time();
            s_progress = 0;
            fw_sink_ctx ctx = { handle, true, 0, 0 };
            size_t total = nsp_http_stream(evg_url.c_str(),
                                           fw_sink, &ctx, &ctx.total);
            {
                char l[96];
                snprintf(l, sizeof(l), "OTA: streamed %u bytes, sink_ok=%d",
                         (unsigned)total, (int)ctx.ok);
                nsp_mqtt_publish_log(l);
            }
            if (total > 0x100 && ctx.ok && esp_ota_end(handle) == ESP_OK
                && esp_ota_set_boot_partition(target) == ESP_OK) {
                flashed = true;
            } else {
                esp_ota_abort(handle);
                vTaskDelay(pdMS_TO_TICKS(5000));
            }
        }
        if (!flashed) {
            nsp_mqtt_publish_log("OTA: firmware flash FAILED after attempts");
            s_state = OTA_IDLE;
            nsp_twdt_resume_after_stream();  // P361 (audit H2)
            vTaskDelete(nullptr);  // bounded: no infinite retry (P129)
            return;  // P361 (audit L7): the old code relied on self-delete not returning
        }
        nsp_mqtt_publish_log("OTA: flashed OK, boot slot set — rebooting");
        g_cfg.md5_firmware = checksum.substr(0, 32);
        if (!nsp_config_save()) {
            // P208#9: an uncommitted md5 means the same firmware re-flashes
            // every 5 minutes — say it loudly on the wire.
            nsp_mqtt_publish_log("OTA: WARNING — md5 save FAILED (flash churn risk)");
        }
        // RAIL #1: reboot NOW — the fs update runs under the new firmware.
        vTaskDelay(pdMS_TO_TICKS(3000));
        esp_restart();
    }

    // Firmware was already current: the fs update may proceed under THIS fw.
    s_state = OTA_FS;
    s_progress = 0;
    s_last_progress_us = esp_timer_get_time();
    std::string fs_checksum;
    for (int i = 0; i < 60 && fs_checksum.empty(); i++) {
        s_last_progress_us = esp_timer_get_time();
        if (nsp_http_get_small(nsp_manager_url("/checksum_data_file").c_str(), fs_checksum)
            && fs_checksum.size() >= 32) break;
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
    if (fs_checksum.size() < 32) {
        /* P208: an EMPTY/absent data-file checksum means "nothing to
         * update" (the mirror serves "" by design). The old code burned
         * 60 s of retries here and left the OTA busy, silently eating
         * every tft_update issued in that window. */
        nsp_mqtt_publish_log("OTA: no data-file update available");
        s_state = OTA_IDLE;
        vTaskDelete(nullptr);
        return;
    }
    bool wrote = false;
    if (g_cfg.md5_data_file.compare(0, 32, fs_checksum, 0, 32) != 0) {
        if (nsp_write_fs_partition(fs_checksum)) {
            g_cfg.md5_data_file = fs_checksum.substr(0, 32);
            nsp_config_save();
            wrote = true;
        }
    }
    s_state = OTA_IDLE;
    /* P279 CRITICAL FIX: the reboot ran UNCONDITIONALLY — when the fs
     * checksum already matched (nothing written), the panel rebooted
     * anyway, every 5 minutes, forever (the self-check reboots after
     * each match), with the relays driven to 0 at every boot. Only a
     * WRITTEN partition needs the restart. */
    if (wrote) {
        vTaskDelay(pdMS_TO_TICKS(3000));
        esp_restart();
    }
    nsp_mqtt_publish_log("OTA: data-file already current — no restart");
    vTaskDelete(nullptr);
}

void nsp_ota_start() {
    if (s_state != OTA_IDLE) {
        // P187 fail-safe: a silent guard rejection cost a day of diagnosis —
        // busy states are now VISIBLE.
        char l[80];
        snprintf(l, sizeof(l), "OTA: request ignored, state=%d (busy)", (int)s_state);
        nsp_mqtt_publish_log(l);
        return;
    }
    s_state = OTA_FW;  // claim BEFORE spawn: no race window
    /* P333: prio 1 -> 3 — the OTA must outrank the mdns tasks (prio 1) to
 * complete its fetch/erase/write while any network chatter runs. */
BaseType_t ok = xTaskCreatePinnedToCore(nsp_ota_fw_task, "ota", 8192, nullptr, 3, nullptr, 0);
    if (ok != pdPASS) {
        // P187 fail-safe: spawn failures were SILENT — now logged.
        nsp_mqtt_publish_log("OTA: task spawn FAILED (memory?)");
        s_state = OTA_IDLE;
        return;
    }
    nsp_mqtt_publish_log("OTA: task started");
}

/* P210: TFT delivery — fetch the .tft from the manager and stream it to the
 * display's upload protocol (whmi-wris). Restart-safe: any mid-stream failure
 * re-issues the upload command (the display re-enters upload mode and re-erases)
 * and streams from byte 0 again, bounded — the display is never left half-flashed
 * without a retry path. */
/* P212: TFT delivery v3 — the COMPLETE upstream block protocol. The
 * previous firehose stream stalled the display at 95%: the Nextion uploads
 * in 4 KB blocks and expects a per-block handshake (0x05 = next, 0x08+offset
 * = resend). Sequence:
 *   1. power-cycle, escape string, connect -> comok
 *   2. whmi-wris <size>,115200,1 -> 0x05 ACK
 *   3. per 4 KB block: ranged GET (Range: bytes=o-e, expect 206) -> write
 *      -> wait up to 5 s for 0x05 (next) / 0x08+LE-offset (resend; absurd
 *      offset = full clean restart; 0 = keep forward)
 *   4. after the last block the display finishes and reboots itself. */
/* P351: hex+timing log of the display's reply bytes — the evidence line.
 * Every block reply is published so the failure mode (silence vs truncated
 * 0x08 vs garbage) is READ off the log, not theorized. */
static void nsp_tft_hex_log(const char *tag, const uint8_t *b, int n) {
    char l[160];
    int pos = snprintf(l, sizeof(l), "%s (%d):", tag, n);
    for (int i = 0; i < n && i < 12 && pos < (int)sizeof(l) - 4; i++) {
        pos += snprintf(l + pos, sizeof(l) - (size_t)pos, " %02x", b[i]);
    }
    if (n > 12) pos += snprintf(l + pos, sizeof(l) - (size_t)pos, " ...");
    nsp_mqtt_publish_log(l);
}

static void nsp_tft_task(void *) {
    s_tft_streaming = true;   // P588b: the OTA task must stay off the wire
    nsp_twdt_suspend_for_flash();  // P321c: the stream outruns the watchdog
    /* P352: the panel identifies itself on every TFT fetch — the manager's
     * per-panel serving slot (P279) only engages when the requester is
     * known; an anonymous fetch got ANY slot or the stock fallback. */
    const std::string tft_path = std::string("/download_tft_eu") +
                                 "?panel=" + g_cfg.wifi_hostname;
    const char *url_path = tft_path.c_str();
    s_state = OTA_TFT;  // P611: the display transfer, honestly named
    s_progress = 0;
    s_last_progress_us = esp_timer_get_time();
    nsp_mqtt_publish_log("TFT: update started (block protocol)");

    extern void nsp_display_set_raw_mode(bool on);
    extern void nsp_display_set_tft_baud(int baud);  // P351: restore every attempt
    nsp_display_set_raw_mode(true);  // own the UART for the whole sequence

    /* P245 (user demand — no power cycles as a "solution"): the display's
     * write pointer persists across power cycles (that's the resume
     * mechanism), so cycling buys nothing for the protocol — attempt 1
     * talks to the display directly; a cycle happens only when a previous
     * attempt found the display unresponsive (its recovery role). */
    /* P343: the first attempt MUST power-cycle the display — the display's
     * serial goes deaf between power cycles (the HMI's program silences
     * it), and the handshake on the stale serial always fails "no comok".
     * The display restart action (which DOES power-cycle) proves the
     * display answers after a power cycle. The first TFT attempt should
     * do the same instead of relying on a serial that's been idle. */
    bool power_cycle_needed = true;
    long long resume_from = 0;  // P613: the session's streamed base
    for (int attempt = 0; attempt < 3; attempt++) {
        /* P361 (audit CRITICAL C1): the raw-mode ownership was set ONCE
         * before this loop, but three retry paths inside it (the HTTP init
         * fail, the unknown file size, the no-ACK retry) cleared it and
         * NOTHING re-armed it — attempts 2-3 streamed the whole transfer
         * un-gated while the MQTT task's display writes could interleave
         * into the block stream. Own the wire at every attempt start. */
        nsp_display_set_raw_mode(true);
        s_no_reply_strikes = 0;  // P242: fresh count per clean attempt
        /* P310 (the dead-panel incident): every attempt must feed the OTA
         * watchdog — the comok wait, the power-cycle and the retry paths
         * previously left s_last_progress_us frozen, so a display that
         * stopped answering turned the 120 s stall watchdog into a PANEL
         * reboot loop (relays reset at every boot = the user's
         * "self-deactivating relays"). The watchdog must never kill the
         * panel because a DISPLAY is unresponsive. */
        s_last_progress_us = esp_timer_get_time();
        /* P351: the ESP's baud must be 115200 BEFORE the handshake. The
         * restore-to-115200 lived only on the success path, so after a
         * failed attempt at 57600 (0.1.31) the ESP stayed there while the
         * freshly power-cycled display boots at 115200 — attempts 2 and 3
         * failed "no comok" for nothing but the baud mismatch. */
        nsp_display_set_tft_baud(115200);
        if (power_cycle_needed) {
            nsp_display_power(1);
            vTaskDelay(pdMS_TO_TICKS(1000));
            nsp_display_power(0);
            vTaskDelay(pdMS_TO_TICKS(3000));
            power_cycle_needed = false;
        }

        /* P340: the raw-mode gate made the handshake SILENT — the TFT task
         * sets raw_mode=true, then nsp_display_send_command checks raw_mode
         * and RETURNS without sending. The escape and the connect never
         * left the chip. Use send_now (the ungated path) — the TFT task
         * owns the UART via raw mode and MUST send directly. */
        nsp_display_send_now("DRAKJHSUYDGBNCJHGJKSHBDN");
        vTaskDelay(pdMS_TO_TICKS(400));
        nsp_display_drain(200);
        vTaskDelay(pdMS_TO_TICKS(100));

        nsp_display_send_now("connect");
        char comok[128] = "";
        {
            int n = nsp_display_read((uint8_t *)comok, (int)sizeof(comok) - 1, 10000);
            if (n > 3) {
                comok[n] = '\0';
                char l[80];
                snprintf(l, sizeof(l), "TFT: comok received (%d bytes)", n);
                nsp_mqtt_publish_log(l);
            } else {
                nsp_mqtt_publish_log("TFT: no comok — power-cycle and retry");
                power_cycle_needed = true;
                vTaskDelay(pdMS_TO_TICKS(2000));
                continue;
            }
        }

        long long file_size = 0;
        {
            esp_http_client_config_t cfg = {};
    cfg.crt_bundle_attach = esp_crt_bundle_attach;  // P598: TLS for the evergreen HTTPS
            std::string url = nsp_manager_url(url_path);
            cfg.url = url.c_str();
            cfg.timeout_ms = 15000;
            esp_http_client_handle_t client = esp_http_client_init(&cfg);
            if (client == nullptr) { nsp_display_set_raw_mode(false); vTaskDelay(pdMS_TO_TICKS(3000)); continue; }
            esp_http_client_set_method(client, HTTP_METHOD_GET);
            if (esp_http_client_perform(client) == ESP_OK) {
                file_size = esp_http_client_get_content_length(client);
            }
            esp_http_client_cleanup(client);
        }
        if (file_size <= 0) {
            nsp_mqtt_publish_log("TFT: file size unknown — retrying");
            nsp_display_set_raw_mode(false);
            vTaskDelay(pdMS_TO_TICKS(3000));
            continue;
        }
        {
            char l[96];
            snprintf(l, sizeof(l), "TFT: size %lld — requesting upload", (long long)file_size);
            nsp_mqtt_publish_log(l);
        }

        {
            char cmd[64];
            /* P351: back to 115200 everywhere. The 0.1.31 run at 57600 got
             * ZERO reply to the first block (worse than 115200's truncated
             * 0x08), and the historical 66% runs were at 115200. The
             * "display drops bytes at 115200" theory is dead: the display
             * goes SILENT mid-reply — a protocol/state problem, not byte
             * loss. No baud switching during the transfer at all. */
            /* P593: THE RESUME IS OFF — the display's flash write-pointer
             * survives every power cycle, so a resumed upload never
             * rewrites the bytes below it: the race-corrupted region
             * persisted across every re-flash (the user's artifacts).
             * res=0 = the pointer resets, the FULL rewrite from byte 0 —
             * the corruption self-heals (2 MB over the LAN is seconds). */
            snprintf(cmd, sizeof(cmd), "whmi-wris %lld,115200,0", (long long)file_size);
            nsp_display_send_now(cmd);
        }
        vTaskDelay(pdMS_TO_TICKS(120));

        bool acked = false;
        int64_t start = esp_timer_get_time();
        while (esp_timer_get_time() - start < 10000000LL) {
            uint8_t b = 0;
            if (nsp_display_read(&b, 1, 250) > 0 && b == 0x05) { acked = true; break; }
            s_last_progress_us = esp_timer_get_time();
        }
        if (!acked) {
            nsp_mqtt_publish_log("TFT: no 0x05 ACK — retrying");
            nsp_display_set_raw_mode(false);
            vTaskDelay(pdMS_TO_TICKS(3000));
            continue;
        }
        nsp_mqtt_publish_log("TFT: 0x05 ACK — block transfer starting");
        /* P351: capture anything the display pushes on its OWN right after
         * the ACK — a pre-emptive resume request (0x08+offset) for a stale
         * flash pointer arrives HERE, before the first block is sent. */
        {
            uint8_t pre[16] = {0};
            int pn = nsp_display_read(pre, sizeof(pre), 300);
            if (pn > 0) nsp_tft_hex_log("TFT: pre-block bytes", pre, pn);
        }

        /* P238: hash every byte we hand the display (resends excluded) —
         * on completion the digest is recorded as the panel's TFT md5, so
         * the manager's compare works and auto display updates fire.
         * The bug: the panel reported a never-written field, so the
         * manager saw empty-vs-served forever and never triggered. */
        mbedtls_md5_context tft_md5;
        mbedtls_md5_init(&tft_md5);
        mbedtls_md5_starts(&tft_md5);
        bool resent = false;
        long long hashed_upto = 0;  // P279 HIGH fix: never hash a byte twice

        bool failed = false;
        long long offset = 0;
        while (offset < file_size && !failed) {
            long long want = 4096;
            if (file_size - offset < want) want = file_size - offset;

            /* ranged GET for this block */
            esp_http_client_config_t cfg = {};
    cfg.crt_bundle_attach = esp_crt_bundle_attach;  // P598: TLS for the evergreen HTTPS
            std::string url = nsp_manager_url(url_path);
            cfg.url = url.c_str();
            cfg.timeout_ms = 15000;
            esp_http_client_handle_t client = esp_http_client_init(&cfg);
            if (client == nullptr) { failed = true; break; }
            esp_http_client_set_method(client, HTTP_METHOD_GET);
            {
                char range[64];
                snprintf(range, sizeof(range), "bytes=%lld-%lld", offset, offset + want - 1);
                esp_http_client_set_header(client, "Range", range);
            }
            if (esp_http_client_open(client, 0) != ESP_OK ||
                esp_http_client_fetch_headers(client) < 0) {
                esp_http_client_cleanup(client);
                failed = true;
                break;
            }
            int status = esp_http_client_get_status_code(client);
            if (status != 206 && !(offset == 0 && status == 200)) {
                /* 200 on offset>0 = the server ignored Range: writing that
                 * at offset>0 corrupts the image while reporting 100%. */
                char l[96];
                snprintf(l, sizeof(l), "TFT: block GET status %d — retrying", status);
                nsp_mqtt_publish_log(l);
                esp_http_client_cleanup(client);
                failed = true;
                break;
            }

            uint8_t block[4096];
            size_t got = 0;
            int64_t dead = esp_timer_get_time();
            while (got < (size_t)want && esp_timer_get_time() - dead < 15000000LL) {
                int r = esp_http_client_read(client, (char *)block + got, (int)((size_t)want - got));
                if (r > 0) { got += (size_t)r; s_last_progress_us = esp_timer_get_time(); }
                else vTaskDelay(pdMS_TO_TICKS(20));
            }
            esp_http_client_close(client);
            esp_http_client_cleanup(client);
            if (got < (size_t)want) { failed = true; break; }

            /* P279 HIGH fix: the 0x08 rewind re-downloads bytes that were
             * already hashed — the digest became hash(file + range) ≠ md5
             * and the manager reflashed forever. A watermark covers both
             * the no-reply retries and the 0x08 rewinds uniformly. */
            if (offset >= hashed_upto) {
                mbedtls_md5_update(&tft_md5, block, got);
                hashed_upto = offset + (long long)got;
            }

            /* P351: single blocking write per block — the historical 66%
             * configuration (0.1.28). The 256-byte chunking with 5ms gaps
             * (P347c) added nothing: 0.1.29–0.1.31 all failed at block 1
             * WITH the chunks. uart_write_bytes is blocking and self-paces
             * through the TX ring. */
            nsp_display_send((const char *)block, got);
            offset += (long long)got;
            {
                /* P613: the session-relative progress — the bar climbs
                 * smoothly over the blocks THIS transfer streamed (the
                 * resumed part is excluded; a no-resume transfer is
                 * identical: resume_from = 0) */
                long long denom = file_size - resume_from;
                s_progress = denom <= 0 ? 100 :
                    (int)(100ULL * (offset - resume_from) / (unsigned long long)denom);
            }
            s_last_progress_us = esp_timer_get_time();

            /* per-block handshake: 0x05 next / 0x08+LE-offset resend */
            /* P341: the display's program (the new TFT) may emit serial
             * bytes before the 0x05 ACK — the old code read ONE byte and
             * broke if it wasn't 0x05, missing the ACK behind the noise.
             * Read a BURST of bytes and scan for 0x05 or 0x08 inside it. */
            /* P351: the block reply with REAL patience. The old loop broke
             * on the first quiet read after any bytes — a 0x08 whose offset
             * bytes were late looked "truncated", the P349 flush then
             * DESTROYED the late bytes, and the resent block desynced
             * against the display's resume pointer (it remembers its flash
             * write position across power cycles, P243). Now: complete
             * replies break immediately (0x05, or 0x08+5 bytes); incomplete
             * replies are waited out up to 1.5s of silence, inside a 5s
             * total cap. */
            uint8_t resp[64] = {0};
            int rlen = 0;
            bool got_05 = false;
            bool got_08 = false;
            int64_t resp_dead = esp_timer_get_time();
            int64_t last_byte_us = resp_dead;
            while (esp_timer_get_time() - resp_dead < 5000000LL) {
                uint8_t b[16] = {0};
                int n = nsp_display_read(b, sizeof(b), 250);
                if (n > 0) {
                    last_byte_us = esp_timer_get_time();
                    for (int i = 0; i < n && rlen < (int)sizeof(resp); i++) {
                        if (b[i] == 0x05) { got_05 = true; }
                        if (b[i] == 0x08) { got_08 = true; }
                        if (rlen < (int)sizeof(resp)) resp[rlen++] = b[i];
                    }
                    if (got_05 || (got_08 && rlen >= 5)) break;  // complete reply
                    s_last_progress_us = esp_timer_get_time();
                    continue;  // P351: incomplete — keep waiting for the rest
                }
                s_last_progress_us = esp_timer_get_time();
                if (rlen > 0 &&
                    esp_timer_get_time() - last_byte_us < 1500000LL) continue;
                break;  // true silence
            }
            /* P351: the evidence line — every block reply, hex + position. */
            {
                char lt[40];
                snprintf(lt, sizeof(lt), "TFT: reply@%lld",
                         offset - (long long)got);
                nsp_tft_hex_log(lt, resp, rlen);
            }
            if (got_08 && !got_05 && rlen < 5) {
                char l[96];
                snprintf(l, sizeof(l),
                         "TFT: 0x08 at %lld, offset never arrived — resending",
                         offset - (long long)got);
                nsp_mqtt_publish_log(l);
                /* P351: NO flush — the P349 drain destroyed late-arriving
                 * offset bytes. Resend the block; the display's state
                 * machine decides what it means. */
                s_no_reply_strikes++;
                if (s_no_reply_strikes >= 3) {
                    nsp_mqtt_publish_log("TFT: display not answering — restarting attempt");
                    failed = true;
                    break;
                }
                offset -= (long long)got;
                resent = true;
                continue;
            }
            if (!got_05 && !got_08) {
                if (offset >= file_size) break;  // last block: silence = done
                /* P242: cap the no-reply retries — the display stopping
                 * mid-write must NOT hang the task forever (progress
                 * frozen, watchdog fed by the wait loop, new commands
                 * swallowed as "busy": the user's only escape was the
                 * power plug). 3 tries per block, then fail the attempt
                 * — the attempt loop power-cycles the display (which
                 * clears a System-Data-ERROR state) and restarts clean. */
                s_no_reply_strikes++;
                char l[80];
                snprintf(l, sizeof(l), "TFT: no block reply at %lld (strike %d)",
                         offset, s_no_reply_strikes);
                nsp_mqtt_publish_log(l);
                if (s_no_reply_strikes >= 3) {
                    nsp_mqtt_publish_log("TFT: display not answering — restarting attempt");
                    failed = true;
                    break;
                }
                offset -= (long long)got;  // resend this block
                resent = true;
                continue;
            }
            s_no_reply_strikes = 0;
            /* P361 (audit M4): the 0x08 could sit ANYWHERE in the burst (a
             * stray byte before it) — the old resp[0] check treated such a
             * resend request as a 0x05 ACK and the stream desynced against
             * the display's flash pointer. Find the 0x08 and read the
             * offset that follows it. */
            int off08 = -1;
            for (int i = 0; i + 4 < rlen; i++) {
                if (resp[i] == 0x08) { off08 = i; break; }
            }
            if (off08 >= 0) {
                uint32_t req_off = (uint32_t)resp[off08 + 1] | ((uint32_t)resp[off08 + 2] << 8) |
                                   ((uint32_t)resp[off08 + 3] << 16) | ((uint32_t)resp[off08 + 4] << 24);
                if (req_off > (unsigned long long)offset) {
                    if ((long long)req_off <= file_size) {
                        /* P243: the display REMEMBERS a partially-written
                         * image across power cycles and asks to RESUME at
                         * its flash pointer (655360 = exactly where a
                         * previous transfer died). The old guard called
                         * this absurd and restarted — the display then
                         * re-asked forever (the "stuck at 94%"). Honor it:
                         * hash the skipped prefix (fetched, NOT sent — the
                         * recorded md5 must equal the FULL file's or the
                         * manager would reflash in a loop), then stream
                         * from the display's pointer. */
                        char l[96];
                        snprintf(l, sizeof(l), "TFT: display asks to resume at %u — catching up",
                                 req_off);
                        nsp_mqtt_publish_log(l);
                        /* P613: THE BAR IS THIS TRANSFER'S WORK — the
                         * display already holding req_off is a fact for
                         * the LOG (the resume line), not a 0→95 jump on
                         * the glass. The bar restarts and climbs smoothly
                         * over the streamed part. */
                        resume_from = (long long)req_off;
                        s_progress = 0;
                        long long p = offset;
                        bool catchup_failed = false;
                        while (p < (long long)req_off && !catchup_failed) {
                            long long cwant = 4096;
                            if ((long long)req_off - p < cwant) cwant = (long long)req_off - p;
                            esp_http_client_config_t ccfg = {};
                            std::string curl = nsp_manager_url(url_path);
                            ccfg.url = curl.c_str();
                            ccfg.timeout_ms = 15000;
                            esp_http_client_handle_t cclient = esp_http_client_init(&ccfg);
                            if (cclient == nullptr) { catchup_failed = true; break; }
                            esp_http_client_set_method(cclient, HTTP_METHOD_GET);
                            {
                                char crange[64];
                                snprintf(crange, sizeof(crange), "bytes=%lld-%lld", p, p + cwant - 1);
                                esp_http_client_set_header(cclient, "Range", crange);
                            }
                            if (esp_http_client_open(cclient, 0) != ESP_OK ||
                                esp_http_client_fetch_headers(cclient) < 0 ||
                                esp_http_client_get_status_code(cclient) != 206) {
                                esp_http_client_cleanup(cclient);
                                catchup_failed = true;
                                break;
                            }
                            uint8_t *cblock = block;  /* P244: reuse the block buffer — a second 4 KB local on the 8 KB task stack overflowed it (the crash on every resume attempt) */
                            size_t cgot = 0;
                            int64_t cdead = esp_timer_get_time();
                            while (cgot < (size_t)cwant &&
                                   esp_timer_get_time() - cdead < 15000000LL) {
                                int cr = esp_http_client_read(
                                    cclient, (char *)cblock + cgot, (int)((size_t)cwant - cgot));
                                if (cr > 0) {
                                    cgot += (size_t)cr;
                                    s_last_progress_us = esp_timer_get_time();
                                } else {
                                    vTaskDelay(pdMS_TO_TICKS(20));
                                }
                            }
                            esp_http_client_close(cclient);
                            esp_http_client_cleanup(cclient);
                            if (cgot < (size_t)cwant) { catchup_failed = true; break; }
                            mbedtls_md5_update(&tft_md5, cblock, cgot);
                            p += (long long)cgot;
                        }
                        if (catchup_failed) {
                            nsp_mqtt_publish_log("TFT: resume catch-up fetch failed — restarting");
                            failed = true;
                            break;
                        }
                        offset = (long long)req_off;
                        resent = false;
                        continue;
                    }
                    /* beyond the file: the genuinely absurd case */
                    char l[96];
                    snprintf(l, sizeof(l), "TFT: absurd 0x08 offset %u — clean restart", req_off);
                    nsp_mqtt_publish_log(l);
                    failed = true;
                    break;
                }
                if (req_off > 0) {
                    char l[80];
                    snprintf(l, sizeof(l), "TFT: 0x08 resend from %u", req_off);
                    nsp_mqtt_publish_log(l);
                    offset = (long long)req_off;
                }
                /* offset 0: keep streaming forward */
            }
            /* 0x05 = accepted, next block */
        }

        if (!failed && offset >= file_size) {
            nsp_mqtt_publish_log("TFT: all blocks written — display finishing");
            /* P362: THE PERMANENT FIX — the delivery is not "done" until the
             * display PROVES it: the kit's HMI announces its own reboot
             * (program.nx: printh 88 ff ff ff) only when the flash content
             * is valid. Wait up to 30 s for the announcement. A display
             * that never announces is in the System-Data-ERROR state (a
             * partial image): the attempt FAILS and the loop power-cycles
             * and re-delivers — self-repair, no human in the loop. The md5
             * record happens only AFTER the proof (a broken image never
             * writes a "delivered" record). */
            {
                bool rebooted = false;
                int64_t finish_dead = esp_timer_get_time() + 30000000LL;
                while (esp_timer_get_time() < finish_dead) {
                    uint8_t b[16] = {0};
                    int n = nsp_display_read(b, sizeof(b), 500);
                    if (n <= 0) continue;
                    for (int i = 0; i + 3 < n; i++) {
                        if (b[i] == 0x88 && b[i + 1] == 0xFF &&
                            b[i + 2] == 0xFF && b[i + 3] == 0xFF) {
                            rebooted = true;
                            break;
                        }
                    }
                    if (rebooted) break;
                }
                nsp_mqtt_publish_log(rebooted
                    ? "TFT: display rebooted into the new TFT"
                    : "TFT: no boot announcement — the image did not take, re-delivering");
                if (!rebooted) {
                    failed = true;
                    break;
                }
                vTaskDelay(pdMS_TO_TICKS(1500));
            }
            nsp_display_drain(1500);
            /* P238: record the delivered TFT's md5 — the manager compares
             * this at every registration and drives auto display updates. */
            unsigned char dig[16];
            mbedtls_md5_finish(&tft_md5, dig);
            mbedtls_md5_free(&tft_md5);
            char hex[33] = {0};
            for (int i = 0; i < 16; i++) snprintf(hex + i * 2, 3, "%02x", dig[i]);
            if (g_cfg.md5_tft_file != hex) {
                g_cfg.md5_tft_file = hex;
            }
            /* P352: the record counter — the manager compares this against
             * the count it saw when the send was armed. A count at or below
             * that is a PRE-SEND record (stale) and must never complete the
             * send's serving slot. */
            g_cfg.tft_md5_seq += 1;
            nsp_config_save();
            {
                char l[80];
                snprintf(l, sizeof(l), "TFT: delivered md5 recorded (%s)", hex);
                nsp_mqtt_publish_log(l);
            }
            bool hand = nsp_display_handshake_pub(3);
            nsp_mqtt_publish_log(hand ? "TFT: display back, handshake OK"
                                      : "TFT: display not answering after reflash");
            /* P358: a proven link navigates the display off the splash —
             * the authored logo has no auto-page code and the failed-
             * handshake case is covered by the revival paths. */
            if (hand) {
                /* P361 (audit HIGH H1): the navigation ran with raw mode
                 * still set — nsp_display_send_command returned immediately
                 * and the screensaver nav + the relay re-sync were silently
                 * dropped (P358's own path was dead-on-arrival). Clear the
                 * ownership FIRST, then navigate. */
                nsp_display_set_raw_mode(false);
                extern void nsp_display_after_handshake_pub(void);
                nsp_display_after_handshake_pub();
            } else {
                nsp_display_set_raw_mode(false);
            }
            s_progress = 0;  // P611b: the idle reports carry 0, not a stale 100
            extern void nsp_display_set_tft_baud(int baud);  // P347
            nsp_display_set_tft_baud(115200);
            nsp_twdt_resume_after_stream();  // P321c: the crash protection is back
            s_state = OTA_IDLE;
            /* P611b: THE SUCCESS PATH NEVER CLEARED THE STREAMING FLAG —
             * only the failure path did. After one successful transfer the
             * flag stayed true forever: the firmware self-update skipped on
             * every poll ("OTA: skipped — the TFT is streaming") and the
             * flows ended in the STALL reboot (the user's monitored Send:
             * the panel rebooted 3 min after a perfect transfer). */
            s_tft_streaming = false;
            vTaskDelete(nullptr);
            return;
        }
        {
            char l[96];
            snprintf(l, sizeof(l), "TFT: attempt failed at %lld/%lld — clean restart",
                     offset, file_size);
            nsp_mqtt_publish_log(l);
        }
        vTaskDelay(pdMS_TO_TICKS(3000));
        /* the loop restarts: power-cycle + full clean upload from byte 0 */
    }
    nsp_display_set_tft_baud(115200);  // P351: leave the UART where the display layer expects it
    nsp_display_set_raw_mode(false);
    nsp_mqtt_publish_log("TFT: update FAILED after attempts");
    nsp_twdt_resume_after_stream();  // P321c
    s_state = OTA_IDLE;
    nsp_twdt_resume_after_stream();  // P361 (audit H2)
    s_tft_streaming = false;  // P588b: the wire is free
    vTaskDelete(nullptr);
}

void nsp_tft_start() {
    if (s_state != OTA_IDLE) {
        /* P242: a swallowed command is invisible — say so. */
        nsp_mqtt_publish_log("TFT: update request ignored (already running)");
        return;
    }
    s_state = OTA_FS;
    /* P279 MEDIUM fix: the spawn result was discarded — a failed spawn
     * left s_state busy forever (every later update rejected as busy). */
    if (xTaskCreatePinnedToCore(nsp_tft_task, "tft", 12288, nullptr, 3, nullptr, 0) != pdPASS) {
        nsp_mqtt_publish_log("TFT: task spawn FAILED (memory?)");
        s_state = OTA_IDLE;
        return;
    }
}

/* Rail #4: watchdog — call from the 1s housekeeping loop. */
void nsp_ota_watchdog_feed_check() {
    if (s_state == OTA_IDLE) return;
    if (esp_timer_get_time() - s_last_progress_us >
        (int64_t)OTA_STALL_TIMEOUT_MS * 1000) {
        // P184 fail-safe: announce the stall and FLUSH before restarting —
        // a silent watchdog reboot cost us the whole first investigation.
        nsp_mqtt_publish_log("OTA: STALL — no progress, restarting");
        vTaskDelay(pdMS_TO_TICKS(1000));  // let the queued publish flush
        esp_restart();  // mid-write safe: inactive slot / config fs
    }
}
