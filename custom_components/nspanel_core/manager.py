"""NSPanel Core manager — the integration's core.

Ports the external behavior of the C++ MQTT bridge onto HA's event bus:
- Panel registration (JSON register -> register_accept -> HTTP config)
- Light state machines driven by HA state events
- HA service calls for light commands (same semantics incl. optimistic mode)
- Plain-text light/entity state publication on firmware topics
- Command routing for panel JSON commands (method/set, scenes)
- Time/date/weather publishing to the legacy topics the firmware reads
- STOMP mirroring so the original web UI gets live updates
"""

from __future__ import annotations

import base64
import asyncio
import json
import logging
import os
import pathlib
from dataclasses import asdict
from datetime import timedelta
from typing import Any

from homeassistant.components import mqtt
import aiohttp
from homeassistant.core import HomeAssistant, Event, State, callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store

from .const import (
    DOMAIN,
    STORAGE_KEY,
    STORAGE_VERSION,
    TOPIC_PANEL_STATUS,
    TOPIC_PANEL_STATUS_REPORT,
    TOPIC_MANAGER_COMMAND,
    TOPIC_PANEL_BUTTON,
    panel_topic,
    panel_mqtt_topic,
    topic_safe,
    status_topic,
)
from .models import IntegrationConfig, LightConfig, PanelConfig, SceneConfig, ThermostatConfig, RelayGroupConfig, RoomConfig

_LOGGER = logging.getLogger(__name__)

# P311: a candidate is an NSPanel Core panel only if its status.json carries
# the firmware's status signature — never because of its mDNS name.
_PANEL_STATUS_KEYS = ("hostname", "version", "mqtt")

_MANIFEST_PATH = pathlib.Path(__file__).parent / "manifest.json"
_MANAGER_VERSION = "v0.0.0"


def _read_manifest_version() -> str:
    """Read the integration version from manifest.json (executor only)."""
    try:
        return "v" + json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))["version"]
    except Exception:  # noqa: BLE001
        return "v0.0.0"


# ---------------------------------------------------------------------------
# P306 — "Build the screensaver": the canonical panel payload.
#
# One pure builder owns the shape so the studio saver, the register path and
# the tests all emit EXACTLY the same keys. Values are closed enums / #RRGGBB
# already validated by PanelConfig.__post_init__, plus resolved temperature
# strings. The native firmware maps the font/weight/align KEYS to compiled HMI
# ids locally, so no numeric id is baked into this contract.
# ---------------------------------------------------------------------------
def build_panel_screensaver_config(
    panel: PanelConfig,
    settings: Any,
    outside_temp: str = "",
    room_temp: str = "",
) -> dict[str, Any]:
    """Return the screensaver style + weather payload for one panel."""
    return {
        # P356: seconds of no touch before the panel returns to the
        # screensaver (the firmware clamps 5..3600, default 15). Published
        # as a string — every field of this contract is a string on the wire.
        "activation_timeout": str(max(5, min(3600, int(
            panel.screensaver_activation_timeout or 15)))),
        # P365 (user order): show/hide the clock and the date — the flags
        # ride their style blocks (strings, like everything on this wire).
        "clock_visible": "true" if panel.show_ss_clock else "false",
        "date_visible": "true" if panel.show_ss_date else "false",
        # P365 (user order): the show/hide flags ride the style blocks as
        # "hidden" strings (the inverse of the user's show checkboxes).
        "clock": {
            "font": panel.clock_font,
            "weight": panel.clock_weight,
            "color": panel.clock_color,
            # P377 (user: "remove the alignments so the text can be free"):
            # the screensaver page's clock/date/ampm are LEFT-ANCHORED free
            # text - the drag moves the box and the text corner follows
            # 1:1. The stored align values are retired; the mini page keeps
            # its authored centered alignment (the firmware skips xcen for
            # it).
            "align": "left",
            "hidden": "true" if not panel.show_ss_clock else "false",
        },
        "date": {
            "font": panel.date_font,
            "weight": panel.date_weight,
            "color": panel.date_color,
            "align": "left",  # P377: free text - see the clock block
            "hidden": "true" if not panel.show_ss_date else "false",
        },
        "weather": {
            "outside_temp": bool(panel.show_ss_outside_temp),
            "room_temp": bool(panel.show_ss_room_temp),
            "forecast": bool(panel.show_ss_forecast),
            "wind": bool(panel.show_ss_wind),
            "rain": bool(panel.show_ss_rain),
            "sunrise_sunset": bool(panel.show_ss_sunrise_sunset),
            # Empty means "use the global weather topic / the panel's own NTC
            # sensor"; a non-empty string overrides it (resolved HA entity).
            "outside_temp_override": str(outside_temp or ""),
            "room_temp_override": str(room_temp or ""),
        },
    }


def _state_value(hass: Any, entity_id: str) -> str:
    """Read an HA sensor's state as a clean string, ignoring missing/bad ones."""
    if not entity_id or hass is None:
        return ""
    try:
        state = hass.states.get(entity_id)
    except Exception:  # noqa: BLE001
        return ""
    if state is None:
        return ""
    value = getattr(state, "state", "")
    if value in (None, "", "unknown", "unavailable"):
        return ""
    return str(value)


def mac_from_topic(topic: str, suffix: str) -> str:
    parts = topic.split("/")
    if len(parts) >= 3 and parts[2] == suffix:
        return topic_safe(parts[1])
    return ""


class NSPanelCoreManager:
    """Central coordinator."""

    def __init__(self, hass: HomeAssistant, entry) -> None:
        self.hass = hass
        self.entry = entry
        self.config = IntegrationConfig()
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._unsub = []
        self._new_panel_listeners: list = []
        self._report_listeners: list = []
        self._relay_listeners: dict = {}
        self._relay_state: dict = {}
        self._light_unsubs: dict[str, object] = {}  # P279: per-entity listeners
        self._mqtt_unsubs: list = []
        self._last_telemetry: dict[str, dict] = {}
        # P378: the panel's own OTA phase from the latest status report
        # ("updating_fs"/"updating_fw"/"updating_tft" or "") — the
        # delivery/OTA collision guard reads this.
        self._last_panel_state: dict[str, str] = {}
        self._log_backlog: dict[str, list] = {}
        self._last_ota_trigger: dict[str, float] = {}
        self._ota_fail_streak: dict[str, int] = {}
        self._ota_attempt_md5: dict[str, tuple] = {}
        self._save_timer = None
        self._weather_unsubs: list = []
        self._ota_md5: dict[str, str] | None = None
        self._ota_overlay: dict[str, str] = {}
        # P311 continuous discovery (P215 design): the manager SEES panels
        # automatically — a background mDNS browser keeps this cache live;
        # the NSPanels page reads it without any user action. Accept/decline
        # stays a user decision; seeing is not.
        self._discovered_panels: dict[str, dict] = {}   # ip -> status dict
        self._discovered_name_ips: dict[str, set] = {}  # service name -> ips
        self._discovery_browser = None
        self._discovery_zc = None
        self._ota_active_version: str = ""
        self._firmware_unsubs: list = []
        self._firmware_notified_version: str = ""
        self._firmware_status: dict = {"checking": False, "error": ""}
        self.ui_bus = None
        # P234: the dashboard service — the manager owns the designs, the
        # generated TFTs, touch routing and state mirroring.
        from .dashboard_manager import DashboardService

        self.dash = DashboardService(hass, self)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def async_start(self) -> None:
        # P165/P167: wait for the MQTT client before anything subscribes
        # or publishes — the not-connected race killed the v0.1.1 setup.
        from homeassistant.components.mqtt import async_wait_for_mqtt_client

        await async_wait_for_mqtt_client(self.hass)
        data = await self._store.async_load()
        self.config = IntegrationConfig.from_dict(data or {})
        await self.dash.async_load()
        self.dash.start_state_listener()

        # Read manifest.json in the executor: it is blocking I/O and this
        # runs on the event loop.
        global _MANAGER_VERSION
        _MANAGER_VERSION = await self.hass.async_add_executor_job(_read_manifest_version)
        # P393: the on-disk version for the restart-required banner - the
        # executor (the import-time read blocked the loop; the test
        # instance's loop protection flagged it).
        from . import dashboard as _dash
        _dash._ON_DISK_VERSION = await self.hass.async_add_executor_job(
            _dash._read_on_disk_version)
        # P394: the static cache-buster too - the whole static tree's hash
        # (7.4MB of files) on the loop blocked every boot.
        _dash._STATIC_VERSION = await self.hass.async_add_executor_job(
            _dash._static_cache_version)

        # Original manager UI: the UI bus (live updates over HA's event
        # bus — P401: the STOMP server is retired) + converted pages.
        from .ui_bus import UIBus
        from . import dashboard
        from .dashboard import async_register_ui

        dashboard._DASHBOARD_VERSION = _MANAGER_VERSION

        # P407: the engine lives OUTSIDE the component dir (the runtime
        # location: <config>/nspanel_core_engine) — HACS's update backup
        # (shutil.copytree of the whole component) never touches it, so
        # the Marketplace update stops copying ~900 files. The manager
        # start pins the location FIRST (everything resolves through it).
        from .engine_loc import set_runtime_dir, get_engine_dir
        # (config_dir is a PROPERTY on hass.config — calling it raised
        # 'str' object is not callable and degraded the whole start)
        set_runtime_dir(os.path.join(self.hass.config.config_dir,
                                     "nspanel_core_engine"))

        # P403: the engine may be MISSING after a Marketplace update (the
        # zip excludes the engine — it has its own channel): restore it
        # from the latest release automatically (the executor, degraded).
        try:
            import shutil as _shutil
            from .services import (engine_version, engine_version_at,
                                   engine_fingerprint, version_is_newer,
                                   _do_engine_update)
            component_dir = os.path.dirname(__file__)
            runtime_dir = get_engine_dir(component_dir)
            intree_dir = os.path.join(component_dir, "engine")

            if not engine_version(component_dir):
                # P403: the engine missing entirely (a fresh install) —
                # restore from the release
                await self.hass.async_add_executor_job(
                    _do_engine_update, component_dir)
                _LOGGER.info("The panel engine restored from the release "
                             "(the Marketplace update excludes it)")
            else:
                # P407: the release SHIPS its own engine — when the in-tree
                # version differs from the runtime's, the runtime is stale
                # (the shipped templates fix bugs the runtime never saw).
                # Copy the in-tree engine over it (local, instant).
                intree_ver = engine_version_at(intree_dir)
                runtime_ver = engine_version_at(runtime_dir)
                # P407: the refresh fires on a CONTENT drift too (the same
                # version with stale files — the live trap), but never
                # reverts a NEWER downloaded engine (the user's engine
                # button updated the runtime past the shipped build).
                newer_or_equal = (not runtime_ver) or version_is_newer(
                    intree_ver, runtime_ver) is False
                content_drift = (engine_fingerprint(intree_dir) !=
                                 engine_fingerprint(runtime_dir))
                if intree_ver and newer_or_equal and content_drift:
                    def _refresh():
                        _shutil.copytree(intree_dir, runtime_dir,
                                         dirs_exist_ok=True)
                    await self.hass.async_add_executor_job(_refresh)
                    from . import dashboard as _dash
                    _dash.reset_render_cache()
                    _LOGGER.info("The panel engine refreshed from the "
                                 "integration build (the content drift): "
                                 "%s -> %s", runtime_ver or "missing",
                                 intree_ver)

            # P411: the OLD in-tree locations (component/engine,
            # component/ui) are STALE once the runtime engine is healthy —
            # a pre-0.4.4 install restored the engine INSIDE the component,
            # and HACS then backs up ~970 files on every update (the user's
            # 2-minute updates). Remove them; the engine's home is outside.
            stale_engine = os.path.join(component_dir, "engine")
            if (runtime_ver and os.path.isdir(stale_engine)
                    and os.path.abspath(stale_engine) != os.path.abspath(runtime_dir)):
                def _drop_stale():
                    _shutil.rmtree(stale_engine, ignore_errors=True)
                    _shutil.rmtree(os.path.join(component_dir, "ui"),
                                   ignore_errors=True)
                await self.hass.async_add_executor_job(_drop_stale)
                _LOGGER.info("The stale in-tree engine/UI copies removed "
                             "(the engine lives at %s)", runtime_dir)
        except Exception as eng_err:  # noqa: BLE001 — the degraded start
            _LOGGER.warning("The panel engine restore failed (%s) — the "
                            "studio compiles degrade until it is updated",
                            eng_err)

        self.ui_bus = UIBus(self.hass)
        async_register_ui(self.hass, self.entry.entry_id)
        # P397: the HA websocket API (the Home Climate architecture) — the
        # frontend component calls the data/commands through HA's own
        # authenticated channel; no HTTP auth layer needed.
        try:
            from .websocket_api import async_setup_ws
            await async_setup_ws(self.hass)
        except Exception as ws_err:  # noqa: BLE001 — the degraded start
            _LOGGER.warning("The websocket API registration failed (%s) - "
                            "the frontend panel degrades", ws_err)

        # Panel-facing topics. The firmware speaks JSON on hostname-based
        # topics (wifi_hostname, NOT the MAC): status reports, relay states,
        # logs and light/scene commands. There is no protobuf on the wire.
        # P393 (the test instance caught it): the setup CRASHED when no
        # MQTT broker was configured ("The client is not currently
        # connected" raised out of async_subscribe) - the whole app died
        # (every view 500'd) instead of degrading. The subscriptions are
        # best-effort: without a broker the manager runs DEGRADED (the
        # HTTP/UI works, the MQTT flows wait for the broker) and retries
        # land on the next integration reload.
        try:
            for sub in (
                (TOPIC_PANEL_STATUS, self._on_panel_status, None),
                (TOPIC_PANEL_STATUS_REPORT, self._on_panel_status_report, None),
                ("nspanel/+/touch", self._on_panel_touch, None),
                (TOPIC_PANEL_BUTTON, self._on_panel_button, None),
                (TOPIC_MANAGER_COMMAND, self._on_manager_command, None),
                ("nspanel/+/r1_state", self._on_relay_state, None),
                ("nspanel/+/r2_state", self._on_relay_state, None),
                ("nspanel/+/log", self._on_panel_log, None),
                # P387: the Tasmota-family NSPanel firmware discovery - the
                # LWT (the retained birth/death) announces the panel on the
                # shared broker; the Core recognizes the family and offers
                # the migration (the OtaUrl/Upgrade bridge).
                ("tele/+/LWT", self._on_tasmota_lwt, None),
            ):
                topic, handler, enc = sub
                kwargs = {} if enc is None else {"encoding": enc}
                self._mqtt_unsubs.append(await mqtt.async_subscribe(self.hass, topic, handler, **kwargs))
        except Exception as mqtt_err:  # noqa: BLE001 — the degraded start
            _LOGGER.warning(
                "MQTT unavailable at startup (%s) - the manager runs "
                "DEGRADED: the UI works, the panel flows wait for a "
                "broker. Configure MQTT and reload the integration.",
                mqtt_err)

        # Bridge UI actions (STOMP SEND from the browser, e.g. reboot and OTA
        # buttons) to MQTT. The UI cannot publish MQTT itself.
        if self.ui_bus is not None:
            self.ui_bus.attach_global_callback(self._on_ui_send)

        # Track HA state for every mapped light entity.
        entity_ids = [l.ha_entity for l in self.config.lights if l.ha_entity]
        if entity_ids:
            self._unsub.append(
                async_track_state_change_event(self.hass, entity_ids, self._on_light_state_event)
            )
        # Track HA state for every mapped thermostat entity.
        therm_ids = [t.ha_entity for t in self.config.thermostats if t.ha_entity]
        if therm_ids:
            self._unsub.append(
                async_track_state_change_event(self.hass, therm_ids, self._on_thermostat_state_event)
            )

        # Minute-aligned time publishing.
        self._unsub.append(
            async_track_time_interval(self.hass, self._publish_time, timedelta(seconds=60))
        )
        await self._publish_time(None)
        await self._publish_manager_status()
        # Republish all state for already-accepted panels.
        await self._republish_all_state()
        # Weather polling (open-meteo) — mirrors the C++/Go weather package.
        self._reschedule_weather()
        self.hass.async_create_task(self._poll_weather(None))
        # Hash AFTER restoring the overlay: _hash_ota_files hashes bundled
        # paths only, so hashing first would leave the checksum cache saying
        # bundled while /download_* serves overlay bytes — permanent OTA
        # re-trigger loop after every restart with an active overlay.
        # NOTE: refresh_ota_cache is a COROUTINE — it must be awaited on the
        # loop, never passed to the executor (that schedules the coroutine
        # object itself and _ota_md5 becomes unusable → every later upload
        # 500s with "'coroutine' object does not support item assignment").
        await self._restore_firmware_overlay()
        await self.refresh_ota_cache()
        self._reschedule_firmware_check()
        # P311: start the continuous discovery browser — unprovisioned panels
        # become visible automatically, no user action required.
        self.hass.async_create_task(self._start_discovery_browser())
        # P132: run one firmware check shortly after startup so a fresh HA
        # boot can never keep serving files older than the manifest.
        from homeassistant.helpers.event import async_call_later

        async def _initial_firmware_check(_now):
            await self._poll_firmware_manifest(_now)

        self._firmware_unsubs.append(
            async_call_later(self.hass, 90, _initial_firmware_check)
        )
        _LOGGER.info("NSPanel Core manager started")

    async def async_stop(self) -> None:
        # P279 HIGH fix: the state-mirroring listener leaked on restart/reload
        dash = getattr(self, "dash", None)
        if dash is not None:
            dash.stop_state_listener()
        for unsub in self._mqtt_unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._mqtt_unsubs = []
        for unsub in self._firmware_unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._firmware_unsubs = []
        for unsub in self._unsub:
            unsub()
        self._unsub = []
        for unsub in self._weather_unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._weather_unsubs = []
        if self._save_timer is not None:
            try:
                self._save_timer()
            except Exception:  # noqa: BLE001
                pass
            self._save_timer = None
        if self._discovery_browser is not None:
            try:
                self._discovery_browser.cancel()
            except Exception:  # noqa: BLE001
                pass
            self._discovery_browser = None
        self._discovered_panels = {}
        self._discovered_name_ips = {}

    @staticmethod
    def validate_settings(user_input: dict, current: dict | None = None) -> tuple[dict, dict[str, str]]:
        """Validate + coerce settings input. Returns (clean, errors).

        Unknown keys are ignored (legacy form fields); known keys are
        coerced to their GlobalSettings types and range-checked. Nothing is
        written — call apply_settings() with the clean dict afterwards.
        """
        from .const import topic_safe

        current = current or {}
        user_input = dict(user_input)
        # The settings form posts the "or" spelling; the model uses "our".
        clean: dict = {}
        errors: dict[str, str] = {}

        def _bool(v) -> bool | None:
            if isinstance(v, bool):
                return v
            s = str(v).strip().lower()
            if s in ("true", "1", "yes", "on", "optimistic"):
                return True
            if s in ("false", "0", "no", "off", "wait", ""):
                return False
            return None

        def _int(key, v, lo=None, hi=None):
            try:
                n = int(str(v).strip())
            except (ValueError, TypeError):
                errors[key] = "must be a number"
                return None
            if lo is not None and n < lo:
                errors[key] = f"must be >= {lo}"
                return None
            if hi is not None and n > hi:
                errors[key] = f"must be <= {hi}"
                return None
            return n

        for key, value in user_input.items():
            if key == "panel_broker_host":
                # P311: the panel-broker credentials are editable AFTER the
                # first run too (Settings → Panel MQTT) — the first-run page
                # is a one-time gate, but the settings are live data: a
                # broker migration or a lost password must not dead-end the
                # provisioning flow.
                v = str(value or "").strip()
                if v and ("/" in v or "://" in v or "@" in v):
                    errors[key] = "must be a host or IP"
                else:
                    clean[key] = v
            elif key == "panel_broker_port":
                n = _int(key, value, 1, 65535)
                if n is not None:
                    clean[key] = n
            elif key in ("panel_broker_user", "panel_broker_pass"):
                # P311: blank password = KEEP the stored one (standard
                # leave-blank-to-keep semantics). The settings form always
                # posts every field — a later save of ANY setting with an
                # untouched empty password box would otherwise silently
                # WIPE the stored credential and break provisioning.
                v = str(value or "")
                if key == "panel_broker_pass" and v == "" and current.get("panel_broker_pass"):
                    continue  # keep existing
                clean[key] = v
            elif key == "manager_address":
                v = str(value or "").strip()
                if not v or not topic_safe(v):
                    errors[key] = "address must not be empty"
                else:
                    clean[key] = v
            elif key == "manager_port":
                n = _int(key, value, 1, 65535)
                if n is not None:
                    clean[key] = n
            elif key in ("color_temp_min", "color_temp_max"):
                n = _int(key, value, 1000, 10000)
                if n is not None:
                    clean[key] = n
            elif key == "date_format":
                v = str(value or "").strip() or "%d/%m"
                clean[key] = v
            elif key in ("location_latitude", "location_longitude"):
                v = str(value or "").strip()
                if v == "":
                    clean[key] = ""
                else:
                    try:
                        f = float(v)
                    except (ValueError, TypeError):
                        errors[key] = "must be a number"
                        continue
                    lo, hi = (-90, 90) if key == "location_latitude" else (-180, 180)
                    if not (lo <= f <= hi):
                        errors[key] = f"must be between {lo} and {hi}"
                    else:
                        clean[key] = v
            elif key == "weather_update_interval":
                n = _int(key, value, 5, 120)
                if n is not None:
                    clean[key] = n
            elif key == "precipitation_format":
                if str(value) in ("mm", "inch"):
                    clean[key] = str(value)
                else:
                    errors[key] = "must be mm or inch"
            elif key == "wind_speed_format":
                wv = str(value).strip().lower()
                if wv == "knots":
                    wv = "kn"  # template posts "knots"; canonical value is "kn"
                if wv in ("kmh", "ms", "mph", "kn"):
                    clean[key] = wv
                else:
                    errors[key] = "must be kmh, ms, mph or kn"
            elif key in ("use_fahrenheit", "reverse_color_temp",
                         "clock_us_style", "auto_tft_updates"):
                b = _bool(value)
                if b is None:
                    errors[key] = "must be true or false"
                else:
                    clean[key] = b
            elif key in ("outside_temp_sensor_entity", "outside_temp_provider"):
                clean[key] = str(value or "").strip()
            elif key == "screensaver_mode":
                if str(value) in ("with_background", "without_background",
                                  "datetime_with_background", "datetime_without_background",
                                  "no_screensaver"):
                    clean[key] = str(value)
                else:
                    errors[key] = "must be a known screensaver mode"
            # else: legacy/unknown form field — ignored deliberately
        cmin = clean.get("color_temp_min", current.get("color_temp_min", 2700))
        cmax = clean.get("color_temp_max", current.get("color_temp_max", 6500))
        if cmin >= cmax:
            errors["color_temp_max"] = "max must be greater than min"
            clean.pop("color_temp_min", None)
            clean.pop("color_temp_max", None)
        return clean, errors

    async def apply_settings(self, user_input: dict) -> dict[str, str]:
        """Validate, persist and apply settings. Returns validation errors."""
        clean, errors = self.validate_settings(user_input, self.config.settings.to_dict())
        if errors:
            return errors
        s = self.config.settings
        old_interval = s.weather_update_interval
        for key, value in clean.items():
            setattr(s, key, value)
        await self.async_save()
        await self._publish_manager_status()
        if clean.get("weather_update_interval", old_interval) != old_interval:
            self._reschedule_weather()
        return {}

    # P239 (user design — the system is automatic): releases flow to the
    # panels within minutes. The poll auto-activates (P132, no approval
    # gap); the cadence was the bottleneck (6 h).
    _FIRMWARE_CHECK_HOURS = 0
    _FIRMWARE_CHECK_MINUTES = 5

    def _reschedule_firmware_check(self) -> None:
        for unsub in list(self._firmware_unsubs):
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._firmware_unsubs = []
        # Fixed 5-minute cadence (P239: auto-activation with no approval
        # gap; the 6-hour cadence left releases unserved for hours).
        self._firmware_unsubs.append(
            async_track_time_interval(
                self.hass, self._poll_firmware_manifest,
                timedelta(hours=self._FIRMWARE_CHECK_HOURS, minutes=self._FIRMWARE_CHECK_MINUTES),
            )
        )

    async def _poll_firmware_manifest(self, _now) -> None:
        status = await self.check_firmware_updates(auto=True)
        latest = status.get("latest") if isinstance(status, dict) else ""
        if not (status.get("update_available") and latest):
            return
        # P132: auto-activate. Serving stale bundled files caused both panel
        # OTA deaths (old IDF4.4 binary + demo fs pushed over a good app).
        # The served set must ALWAYS match the manifest before any panel
        # can be pushed an update — no manual step, no approval gap.
        try:
            ok, message = await self.activate_firmware_version()
        except Exception as err:  # noqa: BLE001
            ok, message = False, f"auto-activate failed: {err}"
        self._firmware_notified_version = latest
        if ok:
            self.add_message(
                "Panel firmware updated",
                f"Version {latest} is now served ({message}).",
            )
        else:
            self.add_message(
                "Panel firmware update FAILED to activate",
                f"Version {latest} could not be downloaded/verified ({message})."
                " OTA pushes are BLOCKED until it activates — do not update panels.",
            )

    def servable_path(self, kind: str, name: str) -> str | None:
        """Resolve an OTA file to disk: active overlay first, bundled fallback."""
        key = f"{kind}/{name}"
        overlay = self._ota_overlay.get(key)
        if overlay and os.path.isfile(overlay):
            return overlay
        # P403: the TFT bundled files moved under engine/ (the panel engine
        # split — the engine updates via the integration, not the Marketplace)
        base = os.path.join(os.path.dirname(__file__), kind)
        if kind == "tft":
            from .engine_loc import get_engine_dir
            base = os.path.join(get_engine_dir(os.path.dirname(__file__)), "tft")
        path = os.path.join(base, name)
        return path if os.path.isfile(path) else None

    def set_firmware_overlay(self, version: str, paths: dict[str, str], md5s: dict | None = None) -> None:
        self._ota_overlay = dict(paths)
        self._ota_active_version = version
        try:
            self.config.settings.firmware_active_md5s = dict(md5s or {})
        except Exception:  # noqa: BLE001
            pass
        try:
            self.config.settings.firmware_active_version = version
        except Exception:  # noqa: BLE001
            pass
        # P208#4: the overlay MUST be persisted before the panels are pushed
        # the update — a fire-and-forget save lost it on a fast restart and
        # the panels then looped against stale bundled checksums.
        self.hass.async_create_task(self._persist_overlay_now())

    async def _persist_overlay_now(self) -> None:
        """P208#4: await the save so an activation is durable before the
        OTA push (the fire-and-forget save was lost on fast restarts)."""
        await self.async_save()

    def note_custom_file(self, kind: str, name: str, label: str) -> dict:
        """Pin a manually uploaded file so it is served EXACTLY.

        Copies the uploaded bytes over any overlay copy (overlays silently
        shadow bundled files — the panel would otherwise keep downloading/
        flashing the OLD release bytes while the checksum cache claimed the
        new hash, causing endless reflash loops), re-hashes the served path,
        and records name/md5/size/time in settings.
        Returns the served-file proof dict.
        """
        import hashlib as _hashlib
        import os as _os
        import shutil as _shutil
        from datetime import datetime, timezone

        base = _os.path.dirname(__file__)
        if kind == "tft":
            from .engine_loc import get_engine_dir
            base = _os.path.join(get_engine_dir(base), "")
        bundled = _os.path.join(base, kind, name)
        # Overlay would shadow the upload — overwrite it with the exact bytes.
        overlay = self._ota_overlay.get(f"{kind}/{name}", "")
        if overlay and _os.path.abspath(overlay) != _os.path.abspath(bundled):
            try:
                _os.makedirs(_os.path.dirname(overlay), exist_ok=True)
                _shutil.copyfile(bundled, overlay)
            except OSError:
                _LOGGER.warning("Could not mirror custom TFT into overlay", exc_info=True)
        served = self.servable_path(kind, name) or bundled
        h = _hashlib.md5()
        size = 0
        try:
            with open(served, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
                    size += len(chunk)
            digest = h.hexdigest()
        except OSError:
            digest = ""
        try:
            self._ota_md5[f"{kind}/{name}"] = digest
        except (AttributeError, TypeError):
            self._ota_md5 = {f"{kind}/{name}": digest}
        # P208#3: the cache write is now serialized on the loop (this whole
        # path runs async); the lost-update race came from invalidate+note
        # around an executor-side refresh — refresh_ota_cache now REPLACES
        # the dict, so keep writes on the loop only (no executor mutation).
        s = self.config.settings
        # Record proof PER KIND. The old code wrote every upload into the
        # TFT fields: an ESP firmware upload overwrote custom_tft_md5 with
        # the firmware digest, silently voiding the TFT "manual upload"
        # proof while recording nothing about the firmware itself.
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if kind == "tft":
            s.custom_tft_name = name
            s.custom_tft_md5 = digest
            s.custom_tft_size = size
            s.custom_tft_uploaded_at = stamp
            s.custom_tft_source = label
        elif kind == "firmware" and name.endswith("firmware.bin"):
            s.custom_fw_name = name
            s.custom_fw_md5 = digest
            s.custom_fw_size = size
            s.custom_fw_uploaded_at = stamp
            s.custom_fw_source = label
        elif kind == "firmware" and name.endswith("data_file.bin"):
            s.custom_data_name = name
            s.custom_data_md5 = digest
            s.custom_data_size = size
            s.custom_data_uploaded_at = stamp
            s.custom_data_source = label
        return {
            "filename": name,
            "bytes": size,
            "md5": digest,
            "source": label,
            "uploaded_at": stamp,
        }

    def note_custom_tft(self, filename: str) -> dict:
        """TFT-specific pin (kept for callers/tests)."""
        return self.note_custom_file("tft", filename, "manual upload")

    def served_tft_info(self) -> dict:
        """Proof of what the panels actually download, per variant."""
        import hashlib as _hashlib
        import os as _os

        out = {}
        for filename in ("gui.tft", "gui_us.tft"):
            path = self.servable_path("tft", filename)
            overlay_path = self._ota_overlay.get(f"tft/{filename}", "")
            info = {"filename": filename, "bytes": 0, "md5": "", "source": "missing"}
            if path and _os.path.isfile(path):
                h = _hashlib.md5()
                size = 0
                try:
                    with open(path, "rb") as f:
                        for chunk in iter(lambda: f.read(65536), b""):
                            h.update(chunk)
                            size += len(chunk)
                    info["bytes"] = size
                    info["md5"] = h.hexdigest()
                except OSError:
                    pass
                if info["md5"]:
                    s = self.config.settings
                    if (
                        s.custom_tft_name == filename
                        and s.custom_tft_md5
                        and s.custom_tft_md5 == info["md5"]
                    ):
                        info["source"] = (
                            f"manual upload ({s.custom_tft_uploaded_at})"
                            + (" — pinned over overlay" if overlay_path and _os.path.isfile(overlay_path) else "")
                        )
                    elif overlay_path and _os.path.abspath(path) == _os.path.abspath(overlay_path):
                        info["source"] = f"GitHub release (firmware {self._ota_active_version or 'bundled'})"
                    else:
                        info["source"] = "bundled with integration"
            out["eu" if filename == "gui.tft" else "us"] = info
        return out

    def served_firmware_info(self) -> dict:
        """Proof of what the panels actually download for ESP firmware and
        data files, per model — the counterpart to served_tft_info. Before
        this, firmware/data uploads recorded no proof anywhere (and clobbered
        the TFT proof), so the Actions readout could not show what an ESP
        flash would actually install.
        """
        import hashlib as _hashlib
        import os as _os

        out = {}
        for model, fname, prefix in (
            ("sonoff", "firmware/sonoff/firmware.bin", "custom_fw"),
            ("sonoff-data", "firmware/sonoff/data_file.bin", "custom_data"),
            ("custom", "firmware/custom/firmware.bin", "custom_fw"),
            ("custom-data", "firmware/custom/data_file.bin", "custom_data"),
        ):
            kind, name = fname.split("/", 1)
            path = self.servable_path(kind, name)
            overlay_path = self._ota_overlay.get(fname, "")
            info = {"filename": name, "bytes": 0, "md5": "", "source": "missing"}
            if path and _os.path.isfile(path):
                h = _hashlib.md5()
                size = 0
                try:
                    with open(path, "rb") as f:
                        for chunk in iter(lambda: f.read(65536), b""):
                            h.update(chunk)
                            size += len(chunk)
                    info["bytes"] = size
                    info["md5"] = h.hexdigest()
                except OSError:
                    pass
                if info["md5"]:
                    s = self.config.settings
                    rec_name = getattr(s, f"{prefix}_name", "")
                    rec_md5 = getattr(s, f"{prefix}_md5", "")
                    rec_at = getattr(s, f"{prefix}_uploaded_at", "")
                    if rec_name == name and rec_md5 and rec_md5 == info["md5"]:
                        info["source"] = (
                            f"manual upload ({rec_at})"
                            + (" — pinned over overlay" if overlay_path and _os.path.isfile(overlay_path) else "")
                        )
                    elif overlay_path and _os.path.abspath(path) == _os.path.abspath(overlay_path):
                        info["source"] = f"GitHub release (firmware {self._ota_active_version or 'bundled'})"
                    else:
                        info["source"] = "bundled with integration"
            out[model] = info
        return out

    async def refresh_ota_cache(self) -> None:
        """Re-hash served OTA files (bundled + overlay) in the executor."""
        def _rehash() -> dict[str, str]:
            import hashlib

            out: dict[str, str] = {}
            for key in (
                "firmware/sonoff/firmware.bin",
                "firmware/sonoff/data_file.bin",
                "firmware/custom/firmware.bin",
                "firmware/custom/data_file.bin",
                "tft/gui.tft",
                "tft/gui_us.tft",
            ):
                kind, name = key.split("/", 1)
                path = self.servable_path(kind, name)
                if not path:
                    out[key] = ""
                    continue
                h = hashlib.md5()
                try:
                    with open(path, "rb") as f:
                        for chunk in iter(lambda: f.read(65536), b""):
                            h.update(chunk)
                    out[key] = h.hexdigest()
                except OSError:
                    out[key] = ""
            return out

        self._ota_md5 = await self.hass.async_add_executor_job(_rehash)

    async def _restore_firmware_overlay(self) -> None:
        """Re-activate a previously downloaded firmware set (no I/O on loop)."""
        from . import firmware_store as _fs

        version = (self.config.settings.firmware_active_version or "").strip()
        if not version:
            return
        target = _fs.overlay_dir(self.hass.config.path(), version)
        paths = {
            key: os.path.join(target, key.replace("/", "__")) for key in _fs.SERVABLE_FILES
        }
        recorded = dict(getattr(self.config.settings, "firmware_active_md5s", {}) or {})
        # P394: the overlay hash verification does file I/O (the whole
        # firmware set) - the executor (the loop protection flagged it).
        ok = await self.hass.async_add_executor_job(
            _fs.validate_manifest_against,
            paths,
            {"files": {k: {"md5": v} for k, v in recorded.items()}},
        )
        if ok:
            self._ota_overlay = paths
            self._ota_active_version = version
            _LOGGER.info("Restored firmware overlay %s (md5-verified)", version)
        else:
            _LOGGER.warning(
                "Firmware overlay %s failed hash verification at boot; ignoring (bundled files served)",
                version,
            )

    async def check_firmware_updates(self, auto: bool = False) -> dict:
        """Fetch the manifest, compare with the served version. No download."""
        from . import firmware_store as _fs
        from datetime import datetime, timezone

        if self._firmware_status.get("checking"):
            return dict(self._firmware_status)
        self._firmware_status = {"checking": True, "error": ""}
        try:
            manifest = await _fs.fetch_manifest(self.hass, _fs.DEFAULT_MANIFEST_URL)
            from datetime import datetime, timezone

            self.config.settings.firmware_last_check = datetime.now(timezone.utc).isoformat(
                timespec="seconds"
            )
            if not manifest:
                self._firmware_status = {"checking": False, "error": "fetch failed"}
                return dict(self._firmware_status)
            latest = str(manifest.get("version", ""))
            self.config.settings.firmware_latest_version = latest
            # P224: carry the categorized changes (bug fix / feature /
            # breaking) through to the UI — the user decides from the truth.
            changes = manifest.get("changes") or {}
            if isinstance(changes, dict):
                self.config.settings.firmware_latest_changes = {
                    "bug_fixes": [str(x) for x in changes.get("bug_fixes", [])],
                    "features": [str(x) for x in changes.get("features", [])],
                    "breaking": [str(x) for x in changes.get("breaking", [])],
                }
            else:
                self.config.settings.firmware_latest_changes = {}
            current = self._ota_active_version or await self.hass.async_add_executor_job(
                _fs.bundled_version, os.path.dirname(__file__)
            )
            # P252: the activation signal is CHECKSUM-BASED, not
            # number-based — a reused release number (the user's numbering
            # model frees and reuses them) must still activate when the
            # served bytes differ from the manifest's. The numbers are
            # labels; the checksums are the truth (rule B).
            active_md5s = getattr(self.config.settings, "firmware_active_md5s", None) or {}
            manifest_md5s = {
                key: (entry.get("md5") or "") if isinstance(entry, dict) else str(entry)
                for key, entry in (manifest.get("files") or {}).items()
            }
            md5_differs = any(
                manifest_md5s.get(key) and active_md5s.get(key) != md5
                for key, md5 in manifest_md5s.items()
            )
            version_differs = _fs.is_newer(latest, current) if latest else False
            update_available = md5_differs or version_differs
            self._firmware_status = {
                "checking": False,
                "error": "",
                "latest": latest,
                "current": current,
                "update_available": update_available,
                "notes": manifest.get("notes", ""),
            }
            await self.async_save()
        finally:
            if self._firmware_status.get("checking"):
                self._firmware_status = {"checking": False, "error": "aborted"}
        return dict(self._firmware_status)

    async def activate_firmware_version(self) -> tuple[bool, str]:
        """Download + activate the latest manifest firmware, then push OTA.

        Same OTA path as the per-panel update buttons: every accepted panel
        is evaluated against the newly served checksums immediately instead
        of waiting for its next register.
        """
        from . import firmware_store as _fs

        manifest = await _fs.fetch_manifest(self.hass, _fs.DEFAULT_MANIFEST_URL)
        if not manifest:
            return False, "manifest fetch failed"
        ok, message = await _fs.download_and_activate(self.hass, self, manifest)
        if not ok:
            return ok, message
        pushed = 0
        for panel in self.config.panels:
            if not panel.accepted or panel.denied:
                continue
            self._last_ota_trigger.pop(f"{panel.mac}/fw", None)
            self._last_ota_trigger.pop(f"{panel.mac}/tft", None)
            await self._maybe_trigger_firmware_ota(
                panel,
                {
                    "md5_firmware": panel.firmware_md5,
                    "md5_littlefs": panel.littlefs_md5,
                    "md5_tft_file": panel.tft_md5,
                },
            )
            pushed += 1
        return True, f"{message}; OTA pushed to {pushed} panel(s)"

    def _reschedule_weather(self) -> None:
        for unsub in list(self._weather_unsubs):
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._weather_unsubs = []
        self._weather_unsubs.append(
            async_track_time_interval(
                self.hass, self._poll_weather,
                timedelta(minutes=self.config.settings.weather_update_interval or 30),
            )
        )

    async def async_save(self) -> None:
        await self._store.async_save(self.config.to_dict())

    def add_message(self, title: str, message: str) -> None:
        """Add an inbox notification (shown by the navbar inbox)."""
        from .models import MessageConfig

        self.config.messages.append(MessageConfig(
            id=self.config.next_id_for("message"),
            title=str(title)[:120],
            message=str(message)[:500],
            read=False,
        ))
        del self.config.messages[:-50]
        self._schedule_save()

    def get_messages(self) -> list[dict]:
        return [asdict(m) for m in self.config.messages]

    def mark_messages_read(self) -> None:
        if any(not m.read for m in self.config.messages):
            for m in self.config.messages:
                m.read = True
            self._schedule_save()

    def _schedule_save(self) -> None:
        """Coalesced storage write for high-frequency state paths.

        State events can arrive many times per second; writing the full JSON
        store on each one burns disk and risks corruption. Coalesce to one
        write ~5s after the last change.
        """
        if self._save_timer is not None:
            try:
                self._save_timer()
            except Exception:  # noqa: BLE001
                pass
        self._save_timer = async_call_later(self.hass, 5, self._delayed_save)

    async def _delayed_save(self, _now) -> None:
        self._save_timer = None
        try:
            await self.async_save()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Delayed storage save failed")

    # ------------------------------------------------------------------
    # MQTT helpers
    # ------------------------------------------------------------------

    async def _publish(self, topic: str, payload: str | bytes, retain: bool = False) -> None:
        """Publish over MQTT + mirror to the UI's STOMP feed.

        P393 (the test instance caught it): with no broker configured the
        HA mqtt publish RAISED out of every caller - the setup died, every
        view 500'd, the whole app was unusable. Without a broker the
        publish degrades: the STOMP mirror still runs (the UI stays live),
        the MQTT send is skipped and retried by the next cycle."""
        try:
            await mqtt.async_publish(self.hass, topic, payload, 0, retain)
        except Exception as mqtt_err:  # noqa: BLE001 — the degraded publish
            _LOGGER.debug("MQTT publish to %s skipped (no broker): %s", topic, mqtt_err)
        if self.ui_bus is not None:
            self.ui_bus.mirror_mqtt(topic, payload, retain)

    async def _publish_manager_status(self) -> None:
        await self._publish(
            status_topic(self.config.settings.manager_address),
            json.dumps({"state": "online", "version": _MANAGER_VERSION}),
            True,
        )

    async def _publish_panel_command(self, panel: PanelConfig, payload: dict) -> None:
        """Publish a panel command on its command topic(s).

        P387 (user: "make a migration firmware... one that any different
        NSPanel firmware will understand"): the NSPanel Manager firmware
        family listens on the MAC-based topic (`nspanel/<MAC>/command`) -
        its own manager publishes there - while the Core publishes on the
        hostname topic. The command VOCABULARY is identical between the
        protocols ("firmware_update"/"tft_update"/the accept), so a
        foreign panel receives BOTH topics and the migration bridge
        reaches it through its own update mechanism."""
        await self._publish(self._panel_cmd_topic(panel, "command"), json.dumps(payload))
        if panel.firmware_family == "nspanel_manager":
            await self._publish(f"nspanel/{panel.mac}/command", json.dumps(payload))

    async def _publish_panel_status(
        self, panel: PanelConfig, state: str, progress: int = 0, warnings: list | None = None,
        telemetry: dict | None = None,
    ) -> None:
        if self.ui_bus is None:
            return
        # Remember the last live values: state-only publishes (online/offline
        # flaps) must not wipe them or the UI blanks until the next report.
        if telemetry:
            last = self._last_telemetry.setdefault(panel.mac, {})
            for key in ("rssi", "temperature", "ram_usage", "ip"):
                value = telemetry.get(key)
                if value is not None:
                    last[key] = value
        payload: dict = {"state": state, "update_progress": progress, "warnings": warnings or []}
        payload.update(self._last_telemetry.get(panel.mac, {}))
        self.ui_bus.set_retained(panel_topic(panel.mac, "status"), True)
        self.ui_bus.update_topic(
            panel_topic(panel.mac, "status"),
            json.dumps(payload),
        )

    # ------------------------------------------------------------------
    # Panel registration (JSON flow, same as the add-on)
    # ------------------------------------------------------------------

    async def _on_panel_status(self, msg) -> None:
        """Availability topic: nspanel/<wifi_hostname>/status (retained JSON).

        The panel's MQTT last-will publishes {"state": "offline"} here and
        {"state": "online"} on connect. The topic segment is the panel's
        wifi hostname, not its MAC.
        """
        from .const import topic_safe

        segment_pre = self._topic_segment(msg.topic)
        try:
            data_pre = json.loads(msg.payload)
        except (ValueError, TypeError):
            data_pre = None
        # P361 (audit MEDIUM): a legacy register_request must be handled
        # BEFORE the unknown-panel return — first contact from legacy
        # firmware registers here (the branch's own comment claimed it).
        if isinstance(data_pre, dict) and data_pre.get("state") == "register_request":
            await self._handle_register_request(
                data_pre.get("mac_origin") or "", data_pre)
            return
        panel = self._panel_by_msg_topic(msg, "status")  # P319: verbatim fallback
        if panel is None:
            return
        segment = segment_pre
        data = data_pre if isinstance(data_pre, dict) else None
        if data is None:
            _LOGGER.debug("Ignoring non-JSON status from %s", segment)
            return

        self._note_panel_hostname(panel, self._topic_segment(msg.topic))
        if state == "online":
            if not panel.online:
                panel.online = True
                await self.async_save()
                await self._publish_panel_status(panel, "online")
        elif state == "offline":
            if panel.online:
                panel.online = False
                await self.async_save()
                await self._publish_panel_status(panel, "offline")

    async def _handle_register_request(self, mac: str, data: dict) -> None:
        mac = topic_safe(mac)
        # P173: the registration loop is the OTA-delivery diagnostic —
        # if the panel keeps re-registering, the accept reply is not
        # being delivered on the command topic (broker ACL / subscription).
        _LOGGER.info(
            "Panel registration: mac=%s hostname=%r version=%s (accepted=%s)",
            mac, data.get("friendly_name"), data.get("version"),
            bool(self._panel_by_mac(mac) and self._panel_by_mac(mac).accepted),
        )
        if not mac:
            _LOGGER.warning("Ignoring register request with empty MAC")
            return
        if self.is_ignored_mac(mac):
            # Deleted on purpose: the panel re-registers every 3s — without
            # this check every delete resurrects the row instantly (the
            # "unable to delete a panel" bug).
            _LOGGER.debug("Ignoring register from deleted panel %s", mac)
            return
        panel = self._panel_by_mac(mac)
        created = panel is None
        if created:
            friendly = data.get("friendly_name", f"NSPanel {mac[-4:].upper()}")
            if not self.config.rooms:
                # Rooms tab was removed from the UI — a panel must belong
                # somewhere, so keep a single automatic default room.
                self.config.rooms.append(
                    RoomConfig(id=self.config.next_id_for("room"), name="Default room")
                )
                await self.async_save()
                _LOGGER.info("Auto-created default room for panel registration")
            panel = PanelConfig(
                id=self.config.next_id_for("panel"),
                mac=mac,
                name=friendly,
                wifi_hostname=friendly,
                model=data.get("model", "sonoff"),
                room_id=self.config.rooms[0].id,
                version=data.get("version", "UNKNOWN"),
            )
            self.config.panels.append(panel)
            await self.async_save()
            _LOGGER.info("New panel registered as awaiting accept: %s (%s)", friendly, mac)
            self.add_message(
                "Panel requesting access",
                f"NSPanel '{friendly}' ({mac}) wants to join. Accept or deny it on the NSPanels page.",
            )
        # P311 discovery-accept: the user already accepted this panel at
        # DISCOVERY time (single accept, per the P215 flow) — the
        # provisioning push followed, the panel reboots into the broker and
        # registers HERE; it becomes accepted on the spot, gets its
        # register_accept below, and appears live. No second accept.
        # (Runs for a FRESHLY CREATED row too — the E2E chain test caught
        # the pre-accept being skipped on first registration.)
        if not panel.accepted and not panel.denied:
            if self.maybe_preaccept_hostname(panel, friendly):
                _LOGGER.info(
                    "Panel %s (%s) pre-accepted at discovery — accepting now",
                    friendly, mac,
                )

        # Status reflects reality, not the event: a re-register from a known
        # panel (every reboot) must re-assert its real state. The old code
        # published "awaiting_accept" unconditionally, so each reboot of an
        # ACCEPTED panel branded it awaiting in the UI (which has no branch
        # for it and alarmed "Unknown state awaiting_accept!") until the next
        # offline/online flap — reading as "not registered to a manager".
        if panel.denied:
            # Denied rows live on the Denied page; no main-grid status churn.
            pass
        elif created or not panel.accepted:
            await self._publish_panel_status(panel, "awaiting_accept")
        else:
            await self._publish_panel_status(panel, "online")

        # Store registration metadata (same fields the C++ bridge kept).
        # The manager is the authority on the panel name for accepted panels:
        # after a config wipe the firmware reports the compiled default
        # ("NSPanelCore") as friendly_name — adopting it would clobber the
        # user's curated name and move all command topics. Only adopt the
        # device name for panels that haven't been accepted yet (denied rows
        # keep whatever name they had — a blocked panel shouldn't rename).
        if panel.denied:
            pass  # denied rows keep their name and hostname — no adoption
        elif not panel.accepted:
            panel.name = data.get("friendly_name") or panel.name
        elif data.get("friendly_name") and data.get("friendly_name") != panel.wifi_hostname:
            # P345: the wifi_hostname MUST match the panel's actual hostname —
            # the commands are published to nspanel/{wifi_hostname}/command and
            # the panel subscribes to its own hostname topic. If the panel was
            # re-provisioned with a different hostname (the factory reset +
            # the setup page), the old hostname black-holes every command.
            # P361 (audit HIGH): the OLD code also overwrote panel.name —
            # clobbering the user's curated display name at every register
            # (the firmware always reports its hostname as friendly_name).
            # Only the wire hostname is adopted now.
            _LOGGER.warning(
                "Panel %s reports hostname %r — updating wifi_hostname (the old %r black-holed the commands)",
                panel.name, data.get("friendly_name"), panel.wifi_hostname,
            )
            panel.wifi_hostname = data.get("friendly_name") or panel.wifi_hostname
        # The wire hostname is tracked separately from the display name so a
        # manager-side rename never moves the command topics (split-brain fix).
        # Not adopted when the firmware reports the compiled default after a
        # config wipe — that would point commands at a hostname the panel
        # abandons on its next register.
        _friendly = str(data.get("friendly_name") or "")
        if _friendly and _friendly != "NSPanelCore":
            panel.wifi_hostname = _friendly
        if data.get("model"):
            panel.model = data["model"]
        if data.get("version"):
            panel.version = data["version"]
        if data.get("md5_firmware"):
            panel.firmware_md5 = data["md5_firmware"]
        if data.get("md5_tft_file"):
            panel.tft_md5 = data["md5_tft_file"]
        # P352: the record counter rides the register payload; keep the
        # last-seen value for the Send flow's staleness snapshot.
        try:
            panel.tft_md5_seq = int(data.get("tft_md5_seq") or 0)
        except (TypeError, ValueError):
            pass
        if data.get("md5_tft_file"):
            # P234: a delivered dashboard TFT completes the send slot —
            # P352: only a record counted AFTER the send was armed
            self.dash.on_tft_md5(
                panel.mac, data["md5_tft_file"],
                int(data.get("tft_md5_seq") or 0))
        if data.get("md5_data_file"):
            panel.littlefs_md5 = data["md5_data_file"]

        reply = self._register_accept_reply(panel)
        if panel.accepted and not panel.denied:
            # Accepted panels get the accept reply + a config reload nudge on
            # their own hostname-based command topic (the only topic the
            # panel subscribes to).
            # P326: NON-RETAINED — the retained accept killed the panel at
            # every boot: the broker re-delivered it the instant the panel
            # subscribed and the accept processing crashed it within a
            # second (the live-provision experiment: the MQTT configured ->
            # the crash returned; the factory-reset empty config -> stable).
            # A live panel gets the accept at its register; a booting panel
            # MUST NOT be fed it from the broker's memory.
            await self._publish(
                self._panel_cmd_topic(panel, "command"), reply, False
            )
            # P355: the P324 suppression is LIFTED — the reload was the last
            # wire-level candidate of the crash hunt; the crash was
            # root-caused (P334) and the panel has never had a reload
            # handler (the nudge is an ignored unknown command). Restored
            # for protocol fidelity; non-retained (P326).
            await self._publish(
                self._panel_cmd_topic(panel, "command"),
                json.dumps({"command": "reload"}),
                False,
            )
            await self._publish_panel_status(panel, "online")
            # P234: re-push the dashboard config (RAM-only on the panel)
            dash = getattr(self, "dash", None)
            if dash is not None and dash.has_design(panel.mac):
                await dash.async_push_config(panel.mac)
            # P359 (user order): the panel must ALWAYS respect the studio's
            # settings — the button/relay config is re-asserted at every
            # register (a panel that missed one push would drift from the
            # studio forever, and the relay's "default mode" died exactly
            # that way).
            await self._publish_panel_device_config(panel)

        # Registration carries the panel's current checksums — evaluate OTA
        # here, but ONLY for accepted panels. Flashing an unaccepted (merely
        # seen) panel would replace its firmware without any consent.
        # Cooldown-guarded: a panel mid-download re-registers on reconnect and
        # must not be re-triggered into an update loop.
        if panel.accepted and not panel.denied and panel.auto_update:
            # P409: the automatic OTA evaluation ONLY with auto_update —
            # the manager must NEVER flash a panel on its own initiative
            await self._maybe_trigger_firmware_ota_cooled(panel, self._normalize_ota_report(data))

        if created and not panel.accepted:
            # New registration: notify the UI (original event chain)
            if self.ui_bus is not None:
                self.ui_bus.update_topic(
                    "mqttmanager/events",
                    json.dumps({"event_type": "register_request", "nspanel_id": panel.id}),
                )
        # P279 LOW fix: the panel re-registers every 5 min — the full store
        # write + the config/dash re-push per register was waste
        if hasattr(self, "_save_timer"):
            self._schedule_save()

    async def _publish_panel_device_config(self, panel: PanelConfig) -> None:
        """The panel's DEVICE-level behavior config (P312 + P359).

        The button modes/custom topics AND the relay boot defaults — the
        studio's selections, re-asserted on accept, after every settings
        save AND at every register: a panel that missed one push would
        drift from the studio forever (the relay's "default mode" died
        exactly that way — the user's report)."""
        await self._publish(
            self._panel_cmd_topic(panel, "command"),
            json.dumps({
                "command": "set_button_config",
                "button1_mode": panel.button1_mode,
                "button2_mode": panel.button2_mode,
                "button1_mqtt_topic": panel.button1_mqtt_topic,
                "button1_mqtt_payload": panel.button1_mqtt_payload,
                "button2_mqtt_topic": panel.button2_mqtt_topic,
                "button2_mqtt_payload": panel.button2_mqtt_payload,
                # P359b: the firmware's field parser reads QUOTED strings and
                # bare numbers only — a JSON bare true/false is SILENTLY
                # DROPPED (the defaults would never land). Send strings.
                "relay1_default_mode": "true" if panel.relay1_default_mode else "false",
                "relay2_default_mode": "true" if panel.relay2_default_mode else "false",
                # P361 (audit HIGH): the reverse-relays radio was DEAD-ON-WIRE
                # — stored, but only sent in the JSON config the firmware never
                # fetches. The firmware HAS the consumer (relay.cpp map_relay);
                # it just needed the wire.
                "reverse_relays": "true" if panel.reverse_relays else "false",
            }),
        )

    async def _send_panel_config(self, panel: PanelConfig) -> None:
        """Deliver config to an accepted panel.

        Panels fetch their full config over HTTP
        (GET /api/get_nspanel_config); the manager only sends the
        register_accept reply plus a reload nudge on the panel's own
        hostname-based command topic — the only topic it subscribes to.
        There is no protobuf on the wire.
        """
        # P326: non-retained — see the register-time note above.
        # P387: through the bridge - the NSPanel Manager family listens on
        # the MAC topic too (the accept carries the manager address that
        # re-points its OTA polls to the Core).
        await self._publish_panel_command(
            panel, self._register_accept_reply(panel))
        await self._publish_panel_command(panel, {"command": "reload"})
        # P312: deliver the physical-button configuration — the firmware
        # never consumed the old JSON config, so modes/custom topics were
        # dead at every layer. Sent on accept AND after every settings save
        # (both paths run through here) — and re-asserted at every register.
        await self._publish_panel_device_config(panel)
        # P380 (user: "the layout shown in the studio is not the same as the
        # one from the panel"): re-assert the RETAINED screensaver payload
        # at every register. It was published on SAVE only — after a
        # manager update/restart the panels kept consuming the STALE
        # retained payload from the last save (the old centered alignment,
        # the old flags) while the studio rendered the current model: the
        # two sides genuinely disagreed until the next save.
        await self._publish_screensaver(panel)
        # The stored checksums (from registration) decide OTA here: accept is
        # the consent gate, so a newly accepted panel updates on the spot
        # instead of waiting for its next register. Cooldown-guarded (see
        # register path) to avoid update loops on accept retries.
        await self._maybe_trigger_firmware_ota_cooled(panel, {
            "md5_firmware": panel.firmware_md5,
            "md5_littlefs": panel.littlefs_md5,
            "md5_tft_file": panel.tft_md5,
        })
        # P388: tell the user honestly when the accepted panel runs a
        # foreign firmware - the OTA commands are not in its protocol.
        if panel.firmware_family == "nspanel_manager":
            self.add_message(
                "NSPanel Manager firmware detected",
                f"'{panel.name}' runs the NSPanel Manager firmware. The "
                "NSPanel Core OTA commands are not in its protocol, so the "
                "firmware cannot be flashed from here: flash the NSPanel "
                "Core firmware to the panel via USB once, then it "
                "registers here and updates normally.")
        _LOGGER.info("Sent register accept + reload to panel %s", panel.name)
        await self._publish_panel_status(panel, "online")

    async def _on_panel_touch(self, msg) -> None:
        """P234: touch events from the panel (dash pages publish only)."""
        try:
            data = json.loads(msg.payload)
            page = int(data["page"])
            component = int(data["component"])
            event = int(data["event"])
        except (ValueError, TypeError, KeyError):
            return
        panel = self._panel_by_msg_topic(msg, "touch")  # P319: verbatim fallback
        if panel is None:
            return
        # the dash is keyed by the panel's MAC, never by the wire hostname
        self.dash.on_touch(panel.mac, page, component, event)

    async def _on_panel_button(self, msg) -> None:
        """P312: PHYSICAL button presses in DETACHED mode
        (nspanel/<hostname>/button — {"button":1,"event":"press"}).

        The press routes to the button's bound target, in order:
        1. buttonN_detached_entity — a Home Assistant entity_id DIRECTLY
           (the user's rule: entities come straight from HA, no
           lights-in-rooms detour) — toggled via the entity's own domain.
        2. buttonN_detached_light — the LEGACY binding (a manager light id)
           for configs stored before this rework.
        """
        panel = self._panel_by_msg_topic(msg, "button")  # P319: verbatim fallback
        if not panel:
            return
        try:
            data = json.loads(msg.payload)
            button = int(data.get("button"))
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            return
        if button not in (1, 2):
            return
        mode = panel.button1_mode if button == 1 else panel.button2_mode
        if mode != 1:  # only DETACHED is routed by the manager
            return
        entity = panel.button1_detached_entity if button == 1 else panel.button2_detached_entity
        light_id = panel.button1_detached_light if button == 1 else panel.button2_detached_light
        if entity:
            domain = entity.split(".", 1)[0]
            service = {"script": "turn_on", "input_button": "press",
                       "automation": "trigger"}.get(domain, "toggle")
            try:
                await self.hass.services.async_call(
                    domain, service, {"entity_id": entity}, blocking=False)
                _LOGGER.info("Button %s on %s -> %s.%s (%s)",
                             button, panel.name, domain, service, entity)
            except Exception as err:  # noqa: BLE001 — a bad binding must not crash the handler
                _LOGGER.warning("Button %s on %s: %s.%s failed: %s",
                                button, panel.name, domain, service, err)
            return
        if light_id:
            light = self._light_by_id(light_id)
            if light is not None:
                await self._apply_light_command(light, None)
                _LOGGER.info("Button %s on %s -> legacy light %s (%s)",
                             button, panel.name, light_id, light.name)
                return
        _LOGGER.info("Button %s on %s: DETACHED but nothing bound", button, panel.name)

    async def _on_panel_status_report(self, msg) -> None:
        """Status report: nspanel/<panel>/status_report (retained).

        Two wire formats, both accepted:
        - JSON (current firmware): state/progress/rssi/heap_used_pct/mac/
          temperature (string)/ip/warnings (string).
        - Protobuf (legacy firmware <=0.3.x, MAC topics): parsed with the
          panel_pb codec; carries rssi/temperature/mac/ip plus the md5
          checksums used for OTA decisions.
        ``state`` is only present while updating (updating_tft/fw/fs);
        otherwise the panel is online.
        """
        panel = self._panel_by_msg_topic(msg, "status_report")  # P319: verbatim fallback
        if not panel:
            return
        segment = self._topic_segment(msg.topic)
        self._note_panel_hostname(panel, self._topic_segment(msg.topic))
        md5s: dict = {}
        try:
            data = json.loads(msg.payload)
            if not isinstance(data, dict):
                raise ValueError("not an object")
            state = str(data.get("state") or "")
            try:
                temperature = float(str(data.get("temperature", "")))
            except (ValueError, TypeError):
                temperature = None
            try:
                rssi = int(data.get("rssi")) if data.get("rssi") is not None else None
            except (ValueError, TypeError):
                rssi = None
            try:
                heap = int(data.get("heap_used_pct")) if data.get("heap_used_pct") is not None else None
            except (ValueError, TypeError):
                heap = None
            ip = str(data.get("ip") or "").strip() or None
            # P216: remember the panel's IP — the provisioning push target
            if ip and panel.ip_address != ip:
                panel.ip_address = ip
            raw_warnings = data.get("warnings", "")
            warnings: list = []
            if isinstance(raw_warnings, list):
                warnings = raw_warnings
            elif isinstance(raw_warnings, str) and raw_warnings.strip():
                warnings = [
                    {"level": "warning", "text": line}
                    for line in raw_warnings.splitlines()
                    if line.strip()
                ]
            report = {
                "temperature": temperature,
                "rssi": rssi,
                "heap_used_pct": heap,
                "ip": ip,
                "has_humidity": False,
                "has_pressure": False,
                "warnings": warnings,
                "state": state,
                "progress": data.get("progress", 0),
            }
            # P312: keep the panel's own warnings in the last-telemetry store —
            # the Send path reads them to refuse a TFT delivery toward a
            # display that is not answering (that delivery wedged the panel).
            if warnings or ip or temperature is not None:
                last = self._last_telemetry.setdefault(panel.mac, {})
                last["warnings"] = warnings
            # P378: remember the panel's OTA phase — the Send path refuses a
            # TFT delivery while the panel is running a system update (the
            # concurrent fs rewrite corrupts the store bytes the delivery
            # streams: the display wrote garbage and showed the System-Data
            # error), and the OTA trigger defers while a delivery is armed.
            self._last_panel_state[panel.mac] = state if state in (
                "updating_fs", "updating_fw", "updating_tft") else ""
            # P135: every status report carries the running version — the
            # displayed version may never go stale again.
            reported_version = str(data.get("version") or "").strip()
            if reported_version and panel.version != reported_version:
                panel.version = reported_version
        except (ValueError, TypeError):
            # Legacy protobuf report — parse with the panel_pb codec.
            try:
                from .panel_pb import messages as pbw

                payload = msg.payload
                if isinstance(payload, str):
                    payload = payload.encode("utf-8", "replace")
                preport = pbw.parse_nspanel_status_report(bytes(payload))
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Ignoring unparsable status report from %s", segment)
                return
            updaters = {"updating_tft", "updating_fw", "updating_fs"}
            state = preport.get("updater_state", "")
            report = {
                "temperature": preport.get("temperature"),
                "rssi": preport.get("rssi"),
                "has_humidity": bool(preport.get("has_humidity")),
                "has_pressure": bool(preport.get("has_pressure")),
                "warnings": preport.get("warnings", []),
                "state": state if state in updaters else "",
                "progress": preport.get("update_progress", 0),
            }
            md5s = {
                "md5_firmware": preport.get("md5_firmware", ""),
                "md5_littlefs": preport.get("md5_littlefs", ""),
                "md5_tft_file": preport.get("md5_tft_gui", "") or preport.get("md5_tft_file", ""),
            }
            # P208#2: persist the report md5s onto the panel — the legacy
            # path never did, so the fail-streak incremented on SUCCESS
            # (the brake latched for connected panels after any update).
            if md5s["md5_firmware"]:
                panel.firmware_md5 = md5s["md5_firmware"]
            if md5s["md5_littlefs"]:
                panel.littlefs_md5 = md5s["md5_littlefs"]
            if md5s["md5_tft_file"]:
                panel.tft_md5 = md5s["md5_tft_file"]
                self.dash.on_tft_md5(
                    panel.mac, md5s["md5_tft_file"],
                    int(preport.get("tft_md5_seq", 0) or 0))
        was_online = panel.online
        panel.online = report.get("state", "") not in ("updating_tft", "updating_fw", "updating_fs")
        caps_changed = False
        for cap in ("has_humidity", "has_pressure"):
            if bool(report.get(cap)) and not getattr(panel, cap, False):
                setattr(panel, cap, True)
                caps_changed = True
        self._schedule_save()
        if panel.online != was_online or caps_changed:
            for listener in list(self._new_panel_listeners):
                try:
                    listener()
                except Exception:  # noqa: BLE001 — one bad listener must not break the rest
                    _LOGGER.exception("New-panel listener failed")
        for listener in list(self._report_listeners):
            try:
                listener(panel.mac, report)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Report listener failed")
        if self.ui_bus is not None and panel.accepted:
            state_map = {
                "": "online",
                "updating_tft": "updating_tft",
                "updating_fw": "updating_fw",
                "updating_fs": "updating_fs",
            }
            try:
                progress = int(report.get("progress", 0))
            except (ValueError, TypeError):
                progress = 0
            await self._publish_panel_status(
                panel, state_map.get(report.get("state", ""), "online"), progress, report.get("warnings", []),
                telemetry={
                    "rssi": report.get("rssi"),
                    "temperature": report.get("temperature"),
                    "ram_usage": report.get("heap_used_pct"),
                    "ip": report.get("ip"),
                },
            )
        # Legacy reports carry checksums: evaluate OTA here too (accepted
        # panels only, cooldown-guarded). JSON reports don't include md5s.
        if md5s and any(md5s.values()) and panel.auto_update:
            # P409: gated (see above) — no silent panel updates
            await self._maybe_trigger_firmware_ota_cooled(panel, md5s)

    async def _maybe_trigger_firmware_ota_cooled(self, panel: PanelConfig, report: dict) -> None:
        """OTA evaluation with a per-panel cooldown.

        Status reports arrive every ~30s; without this, a panel mid-download
        would be re-triggered on every report and never finish flashing.
        Skips panels already reporting an updating state (their flash is in
        flight — re-triggering mid-flash corrupts it). The cooldown stamp is
        written AFTER evaluation so a startup-window registration (md5 cache
        not ready) is not blacked out for the next 30 minutes.

        P184 fail-safe: consecutive-failure streak — if a panel was triggered
        toward an md5 and its NEXT registration still reports the OLD md5
        (nothing flashed), the streak grows; at 3 the auto-trigger stops for
        that panel until it reports a DIFFERENT md5 or the streak is cleared
        by a manual trigger. This is the anti-reboot-loop brake: a panel whose
        OTA path wedges must not be re-crashed forever.
        """
        import time as _time

        if report.get("state") in ("updating_tft", "updating_fw", "updating_fs"):
            return
        mac = panel.mac
        now = _time.monotonic()
        # P253: per-KIND cooldowns — a firmware trigger must not blind the
        # display evaluation (in the wild: the activation pushed fw+tft
        # back-to-back, the tft command hit a busy panel, and the fresh
        # fw cooldown then skipped the display's re-evaluation after the
        # reboot — the display update stalled until a manual press).
        fw_last = self._last_ota_trigger.get(f"{mac}/fw", 0)
        tft_last = self._last_ota_trigger.get(f"{mac}/tft", 0)
        fw_cooled = now - fw_last >= 1800
        tft_cooled = now - tft_last >= 1800
        if not fw_cooled and not tft_cooled:
            return
        # P184: failure streak — compare against the last attempt's record.
        # P208: kind-aware — the TFT has its own streak (the panel never
        # reported a tft md5, so firmware-only checks were blind to the
        # perpetual TFT reflash loop).
        streaks = getattr(self, "_ota_fail_streak", {})
        attempts = getattr(self, "_ota_attempt_md5", {})
        fw_attempt = attempts.get(mac)
        tft_attempt = attempts.get(mac + ":tft")
        if fw_attempt is not None:
            before, target = fw_attempt
            if panel.firmware_md5 == target:
                streaks[mac] = 0
            elif panel.firmware_md5 == before:
                streak = streaks.get(mac, 0) + 1
                streaks[mac] = streak
                if streak >= 3:
                    _LOGGER.warning(
                        "OTA auto-trigger disabled for %s after %s consecutive failed attempts (manual trigger only)",
                        panel.name, streak)
                    # P279 MEDIUM fix: LATCH the firmware kind only — the
                    # return previously skipped the TFT evaluation too, so a
                    # wedged firmware OTA blocked the dashboard delivery.
                    self._last_ota_trigger[f"{mac}/fw"] = now
                    fw_cooled = False  # latched: never auto-trigger the fw
            else:
                streaks[mac] = 0
        # P208#1: TFT loop brake — if a TFT attempt was made and the panel's
        # reported tft md5 still doesn't match the served one, count it.
        if tft_attempt is not None:
            tft_before, tft_target = tft_attempt
            if panel.tft_md5 == tft_target:
                streaks[mac + ":tft"] = 0
            elif panel.tft_md5 == tft_before:
                tstreak = streaks.get(mac + ":tft", 0) + 1
                streaks[mac + ":tft"] = tstreak
                if tstreak >= 2:
                    _LOGGER.warning(
                        "TFT auto-update disabled for %s after %s consecutive failed attempts (manual trigger only)",
                        panel.name, tstreak)
                    # P279 MEDIUM fix: latch the TFT kind only
                    self._last_ota_trigger[f"{mac}/tft"] = now
                    tft_cooled = False
            else:
                streaks[mac + ":tft"] = 0
        await self._maybe_trigger_firmware_ota(panel, report, fw_cooled=fw_cooled, tft_cooled=tft_cooled)
        if fw_cooled:
            self._last_ota_trigger[f"{mac}/fw"] = now
        if tft_cooled:
            self._last_ota_trigger[f"{mac}/tft"] = now
        if not hasattr(self, "_ota_attempt_md5"):
            self._ota_attempt_md5 = {}
        model = panel.model if panel.model in ("sonoff", "custom") else "sonoff"
        self._ota_attempt_md5[mac] = (panel.firmware_md5, self.ota_md5("firmware", f"{model}/firmware.bin"))
        # P208#1 + P361 (audit HIGH): _ota_tft_served was read but never
        # written — the TFT attempt record was never created and the
        # anti-reflash-loop brake could never arm. Record the served TFT
        # md5 (the current TFT store's checksum) for the TFT streak here.
        served = getattr(self, "_ota_tft_served", None)
        if served is None:
            served = self.ota_md5("tft", "gui.tft") or ""
            self._ota_tft_served = served
        if report.get("md5_tft_file") is not None and served:
            self._ota_attempt_md5[mac + ":tft"] = (panel.tft_md5, served)

    @staticmethod
    def _normalize_ota_report(data: dict) -> dict:
        """Normalize register-payload md5 keys to the OTA evaluator's names.

        Firmware sends md5_data_file / md5_tft_gui variants; the evaluator
        expects md5_littlefs / md5_tft_file. Single place so the data-file
        branch can't silently go dead on one path and live on another.
        """
        if not isinstance(data, dict):
            return {}
        out = dict(data)
        if "md5_data_file" in out and "md5_littlefs" not in out:
            out["md5_littlefs"] = out["md5_data_file"]
        if "md5_tft_gui" in out and "md5_tft_file" not in out:
            out["md5_tft_file"] = out["md5_tft_gui"]
        return out

    def _panel_cmd_topic(self, panel: PanelConfig, suffix: str) -> str:
        """Command topic the panel subscribes to.

        Always hostname-based: the firmware subscribes on
        nspanel/<wifi_hostname>/..., never on the curated display name.
        """
        return panel_mqtt_topic(panel.wifi_hostname or panel.name, suffix)

    async def _publish_screensaver(self, panel: PanelConfig) -> None:
        """P306: publish the retained "Build the screensaver" payload.

        Resolves the per-panel HA temperature overrides at publish time (the
        panel itself cannot read HA); an empty override tells the firmware to
        keep using the global weather topic / its own NTC sensor.
        """
        settings = self.config.settings
        outside_id = (
            panel.ss_outside_temp_entity
            or getattr(settings, "outside_temp_sensor_entity", "")
        )
        room_id = panel.ss_room_temp_entity
        if not room_id:
            room = next((r for r in self.config.rooms if r.id == panel.room_id), None)
            room_id = getattr(room, "temp_sensor_entity", "") if room else ""
        payload = build_panel_screensaver_config(
            panel,
            settings,
            outside_temp=_state_value(self.hass, outside_id),
            room_temp=_state_value(self.hass, room_id),
        )
        await self._publish(
            self._panel_cmd_topic(panel, "screensaver"),
            json.dumps(payload, separators=(",", ":")),
            True,
        )

    @staticmethod
    def _topic_segment(topic: str) -> str:
        """Verbatim nspanel/<segment>/... segment (case/spaces preserved).

        mac_from_topic() normalizes (lowercase/underscores) for lookup, but
        the stored wifi_hostname must match the panel's subscription byte
        for byte, so command topics have to use the verbatim form.
        """
        try:
            parts = str(topic).split("/")
            if len(parts) >= 3 and parts[0] == "nspanel":
                return parts[1]
        except (AttributeError, TypeError):
            pass
        return ""

    def _note_panel_hostname(self, panel: PanelConfig, segment: str) -> None:
        """Remember the topic segment a panel was last seen on.

        Called on every inbound message so a hostname change on the device
        (or a manager-side rename) heals routing instead of black-holing it.
        """
        if segment and segment != panel.wifi_hostname:
            panel.wifi_hostname = segment

    def _panel_by_topic(self, segment: str) -> PanelConfig | None:
        """Find a panel by a topic segment: hostname (wifi_hostname) or MAC.

        The wifi_hostname is checked FIRST: it is the topic the firmware
        actually publishes on. The curated display name is only a fallback
        (it equals the hostname until the user renames the panel).
        Verbatim match first (MQTT topics are case-sensitive); normalized
        match second with a drift warning so a case/charset mismatch that
        would black-hole commands is visible instead of silent.
        """
        if not segment:
            return None
        for panel in self.config.panels:
            if panel.wifi_hostname and panel.wifi_hostname == segment:
                return panel
        for panel in self.config.panels:
            if panel.name == segment or panel.mac == segment:
                return panel
        want = topic_safe(segment)
        for panel in self.config.panels:
            if topic_safe(panel.name) == want or topic_safe(panel.mac) == want:
                _LOGGER.warning(
                    "Topic segment %r matched panel %r only after normalization — "
                    "check hostname case/characters (MQTT is case-sensitive)",
                    segment,
                    panel.name,
                )
                return panel
        return None

    def _panel_by_msg_topic(self, msg, suffix: str) -> PanelConfig | None:
        """P319: resolve a panel from an inbound topic — normalized segment
        first, then the VERBATIM one. mac_from_topic() lowercases, but a
        hostname with case/charset quirks (the user's "KitchenPanrl") matches
        nothing normalized when the registry name spells differently — every
        normalized-only handler was deaf to that panel (the dead telemetry
        that kept the Send guard refusing). The relay handler already parsed
        verbatim and worked; this is that pattern for every handler."""
        panel = self._panel_by_topic(mac_from_topic(str(msg.topic), suffix))
        if panel is not None:
            return panel
        return self._panel_by_topic(self._topic_segment(str(msg.topic)))


    def _panel_by_mac(self, mac: str) -> PanelConfig | None:
        from .const import topic_safe

        want = topic_safe(mac)
        for panel in self.config.panels:
            if topic_safe(panel.mac) == want:
                return panel
        return None

    def _light_by_id(self, light_id: int) -> LightConfig | None:
        for light in self.config.lights:
            if light.id == light_id:
                return light
        return None

    def _room_by_id(self, room_id: int):
        for room in self.config.rooms:
            if room.id == room_id:
                return room
        return None

    # ------------------------------------------------------------------
    # Lookups / listeners
    # ------------------------------------------------------------------

    def panels(self) -> list[PanelConfig]:
        return list(self.config.panels)

    def pages(self) -> list:
        return list(self.config.pages)

    async def _maybe_trigger_firmware_ota(self, panel: PanelConfig, report: dict,
                                          fw_cooled: bool = True, tft_cooled: bool = True) -> None:
        """Trigger OTA when the panel's checksums differ from the cached ones.

        Uses the startup-computed MD5 cache — no disk I/O on the event loop.
        Panels only send md5s in the register request, so this is evaluated
        there (status reports carry no checksums).
        """
        if self._ota_md5 is None:
            return
        # P388 (user: the Dressing panel doesn't flash): a panel on the
        # NSPanel Manager (protobuf) firmware does not understand the
        # Core's JSON commands - {"command": "firmware_update"} is not in
        # its protocol (its command set is protobuf-encoded and carries no
        # OTA command at all; the firmware updates itself by polling its
        # own manager's HTTP md5 endpoints). Publishing the Core's command
        # is a no-op that LOOKS like a broken flash. Skip with the honest
        # message - the migration needs a USB flash of the Core firmware.
        # P387: the NSPanel Manager family DOES understand the OTA commands
        # (the identical vocabulary) - they arrive via the MAC-topic bridge
        # (_publish_panel_command). No skip: the trigger fires for both
        # families and the foreign panel migrates through its own update
        # mechanism.
        model = panel.model if panel.model in ("sonoff", "custom") else "sonoff"

        fw_md5 = self.ota_md5("firmware", f"{model}/firmware.bin")
        data_md5 = self.ota_md5("firmware", f"{model}/data_file.bin")

        if fw_cooled and fw_md5 and (
            not report.get("md5_firmware")
            or report["md5_firmware"] != fw_md5
        ):
            # P311 (md5-hooked, never version-hooked): an EMPTY reported
            # firmware md5 is "unknown firmware" — the same contract the TFT
            # branch already follows (P239 "never delivered"). A panel running
            # the pre-0.1.4 line never records the field, so the old guard
            # (report must be truthy AND differ) meant such a panel could
            # never OTA itself — it sat on stricken firmware forever.
            _LOGGER.info("Firmware update available for panel %s — triggering OTA", panel.name)
            await self._publish_panel_command(panel, {"command": "firmware_update"})

        if data_md5 and report.get("md5_littlefs") and report["md5_littlefs"] != data_md5:
            # NOTE: data_file updates are DELIBERATELY never triggered
            # automatically. The data partition holds /littlefs/config.json
            # (WiFi + MQTT credentials); flashing it wipes the panel's network
            # config and drops it into AP mode — unacceptable without an
            # explicit user action, especially for remote panels.
            _LOGGER.info(
                "Data file update available for panel %s — NOT triggering automatically "
                "(would wipe its WiFi config; update it manually if needed)", panel.name
            )

        tft_filename = "gui_us.tft" if panel.is_us_panel else "gui.tft"
        tft_md5 = self.ota_md5("tft", tft_filename)
        # P279 CRITICAL: a panel running a DELIVERED DASHBOARD TFT reports
        # the dash md5 — comparing it against the stock TFT wiped the
        # dashboard ~30 min after every send (the override expires, the
        # stock md5 mismatches, the auto-flash overwrites the design).
        # The dashboard's own delivered md5 is the expected one while it
        # matches; a panel reporting the STOCK md5 with an active design
        # gets its dashboard re-delivered (self-healing).
        dash = getattr(self, "dash", None)
        # P367 (user: "AGAIN.... the panel has a black background and
        # unresponsive touchscreen"): a panel bearing a design must NEVER
        # fall through to the stock comparison below. The expected md5 is
        # the DELIVERED one (the persisted pushed_map - P367) or the stored
        # dashboard TFT on disk; an empty map after a restart used to drop
        # the check entirely, compare the design md5 against the STOCK md5,
        # and trigger the stock flash over the design (the recurring
        # black-glass corruption: the two kept fighting until the flash
        # wore out).
        dash_md5 = (getattr(dash, "_pushed_map", {}) or {}).get(panel.mac) if dash else None
        if dash is not None and dash.has_design(panel.mac):
            tft_path = self.dash.stored_tft_path(panel.mac)
            if not dash_md5 and tft_path and os.path.isfile(tft_path):
                import hashlib as _h
                with open(tft_path, "rb") as _f:  # P361: the handle was never closed
                    dash_md5 = _h.md5(_f.read()).hexdigest()
            if dash_md5:
                if report.get("md5_tft_file") == dash_md5:
                    return  # current with its dashboard - leave it alone
                # wiped by the stock auto-push: re-deliver the dashboard
                if report.get("md5_tft_file") == tft_md5 and self.config.settings.auto_tft_updates:
                    _LOGGER.info("Panel %s lost its dashboard TFT - re-delivering", panel.name)
                    dash.rearm_serving(panel.mac)
                    await self._publish(self._panel_cmd_topic(panel, "command"),
                                        json.dumps({"command": "tft_update"}))
                    return
                # P367: an EMPTY or UNKNOWN md5 with a design on the books
                # is never a reason to flash the stock - log and leave the
                # glass alone (the old fall-through delivered the stock
                # over the design).
                _LOGGER.info(
                    "Panel %s reports TFT md5 %r - dashboard expects %s; "
                    "not touching the glass", panel.name,
                    report.get("md5_tft_file") or "", dash_md5[:12])
                return
            # no map and no stored TFT: the design was never delivered to
            # this panel - the stock auto-update below is safe (the glass
            # is stock)
        # P378: DEFER the fs/fw OTA while a dashboard delivery is armed for
        # this panel - the fs rewrite churns the store bytes the delivery
        # streams (the concurrent run corrupted the display's flash: the
        # System-Data-ERROR). The delivery completes in ~a minute; the
        # next register re-evaluates the OTA.
        dash_slot = getattr(self, "dash", None)
        if dash_slot is not None:
            import time as _t78
            for _slot_name in ("_serving", "_auto_serving"):
                _slot = getattr(dash_slot, _slot_name, None)
                if _slot and _slot.get("mac") == panel.mac and \
                        _t78.time() - _slot.get("ts", 0) < 600:
                    _LOGGER.info("OTA for %s deferred - a dashboard delivery is running", panel.name)
                    return
        if tft_cooled and tft_md5 and (not report.get("md5_tft_file") or report["md5_tft_file"] != tft_md5):
            # P312: a panel whose display is not answering CANNOT take the
            # stream — triggering it wedged the user's panel (the delivery's
            # stall watchdog restarts it, the restart drops it off the
            # network, the next register triggers again: a crash loop).
            warnings = self._last_telemetry.get(panel.mac, {}).get("warnings", [])
            warn_text = " ".join(
                str(w.get("text", "")) if isinstance(w, dict) else str(w)
                for w in warnings)
            if "no response from the display" in warn_text.lower():
                _LOGGER.warning(
                    "TFT update for panel %s — NOT triggering: the display is "
                    "not responding (fix the display first)", panel.name)
                return
            if not self.config.settings.auto_tft_updates:
                _LOGGER.info(
                    "TFT update available for panel %s — NOT triggering automatically "
                    "(auto display updates disabled; flash it from the panel Actions menu)",
                    panel.name,
                )
            else:
                _LOGGER.info("TFT update available for panel %s — triggering OTA", panel.name)
                await self._publish_panel_command(panel, {"command": "tft_update"})

    def relay_state(self, panel: PanelConfig, relay: int) -> bool:
        return self._relay_state.get((topic_safe(panel.mac), int(relay)), False)

    @staticmethod
    def _hash_ota_files() -> dict[str, str]:
        """MD5 of every servable OTA binary (runs in the executor).

        Keyed "firmware/<model>/<file>" and "tft/<file>". Missing files map
        to "" — callers treat "" as 'unknown, never trigger'.
        """
        import hashlib
        import os

        base = os.path.join(os.path.dirname(__file__), "firmware")
        out: dict[str, str] = {}

        def md5_file(path: str) -> str:
            h = hashlib.md5()
            try:
                with open(path, "rb") as f:
                    for chunk in iter(lambda: f.read(65536), b""):
                        h.update(chunk)
            except OSError:
                return ""
            return h.hexdigest()

        for model in ("sonoff", "custom"):
            for filename in ("firmware.bin", "data_file.bin"):
                out[f"firmware/{model}/{filename}"] = md5_file(
                    os.path.join(base, model, filename)
                )
        from .engine_loc import get_engine_dir
        tft_dir = os.path.join(get_engine_dir(os.path.dirname(__file__)), "tft")
        for filename in ("gui.tft", "gui_us.tft"):
            out[f"tft/{filename}"] = md5_file(os.path.join(tft_dir, filename))
        return out

    def ota_md5(self, kind: str, name: str) -> str:
        """Cached MD5 for an OTA file; "" when unknown (startup race)."""
        if self._ota_md5 is None:
            return ""
        return self._ota_md5.get(f"{kind}/{name}", "")

    def invalidate_ota_cache(self, kind: str, name: str, path: str) -> None:
        """Re-hash one file after an upload (call from the executor)."""
        import hashlib

        h = hashlib.md5()
        try:
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            digest = h.hexdigest()
        except OSError:
            digest = ""
        if self._ota_md5 is None:
            self._ota_md5 = {}
        self._ota_md5[f"{kind}/{name}"] = digest

    async def set_relay(self, panel: PanelConfig, relay: int, state: bool) -> None:
        await self._publish(
            self._panel_cmd_topic(panel, f"r{relay}_cmd"), "1" if state else "0"
        )

    async def set_relay_group(self, group_id: int, state: bool) -> None:
        group = next((g for g in self.config.relay_groups if g.id == group_id), None)
        if group is None:
            return
        for binding in group.bindings:
            mac = binding.get("panel_mac", "")
            relay = binding.get("relay_num", 1)
            panel = self._panel_by_mac(mac) if mac else None
            if panel is not None:
                await self.set_relay(panel, relay, state)

    def notify_panels_changed(self) -> None:
        """Re-run new-panel listeners (entity add/remove re-evaluation).

        Called after settings saves / accept / deny: relay is_light flips,
        capability changes etc. only take effect in HA when the entity
        platforms re-evaluate.
        """
        for listener in list(self._new_panel_listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("New-panel listener failed")

    def add_new_panel_listener(self, listener):
        """Register a listener; returns an unsubscribe closure for async_on_unload."""
        self._new_panel_listeners.append(listener)

        def _unsubscribe() -> None:
            try:
                self._new_panel_listeners.remove(listener)
            except ValueError:
                pass

        return _unsubscribe

    def add_report_listener(self, listener):
        """Register a listener; returns an unsubscribe closure for async_on_unload."""
        self._report_listeners.append(listener)

        def _unsubscribe() -> None:
            try:
                self._report_listeners.remove(listener)
            except ValueError:
                pass

        return _unsubscribe

    def add_relay_listener(self, panel: PanelConfig, relay: int, listener):
        key = (topic_safe(panel.mac), int(relay))
        self._relay_listeners.setdefault(key, []).append(listener)

        def _unsubscribe() -> None:
            try:
                self._relay_listeners.get(key, []).remove(listener)
            except ValueError:
                pass

        return _unsubscribe

    # ------------------------------------------------------------------
    # Dashboard CRUD
    # ------------------------------------------------------------------

    async def add_room(self, name: str) -> None:
        from .models import RoomConfig, EntityPageConfig

        room = RoomConfig(id=self.config.next_id_for("room"), name=name)
        self.config.rooms.append(room)
        page = next(
            (p for p in self.config.pages if p.room_id == room.id and not p.is_scenes_page),
            None,
        )
        if page is None:
            self.config.pages.append(
                EntityPageConfig(
                    id=self.config.next_id_for("page"),
                    room_id=room.id,
                    page_type=4,
                    is_scenes_page=False,
                )
            )
        await self.async_save()

    async def remove_room(self, room_id: int) -> None:
        self.config.rooms = [r for r in self.config.rooms if r.id != room_id]
        self.config.lights = [l for l in self.config.lights if l.room_id != room_id]
        self.config.pages = [p for p in self.config.pages if p.room_id != room_id]
        fallback = self.config.rooms[0].id if self.config.rooms else 0
        for panel in self.config.panels:
            panel.rooms = [rid for rid in panel.rooms if rid != room_id]
            if panel.room_id == room_id:
                panel.room_id = fallback
        await self.async_save()

    async def add_light(
        self,
        name: str,
        ha_entity: str,
        room_id: int,
        page_id: int,
        page_slot: int,
        light_type: str = "table",
        can_dim: bool = False,
        can_color_temperature: bool = False,
        can_rgb: bool = False,
    ) -> None:
        from .models import LightConfig

        light = LightConfig(
            id=self.config.next_id_for("light"),
            name=name,
            ha_entity=ha_entity,
            room_id=room_id,
            page_id=page_id,
            page_slot=page_slot,
            light_type=light_type,
            can_dim=can_dim,
            can_color_temperature=can_color_temperature,
            can_rgb=can_rgb,
        )
        self.config.lights.append(light)
        await self.async_save()
        # P279 LOW fix: per-light tracking — remove_light never removed
        # these, so the listener list grew without bound across churn
        unsub = async_track_state_change_event(self.hass, [ha_entity], self._on_light_state_event)
        self._light_unsubs[ha_entity] = unsub
        state = self.hass.states.get(ha_entity)
        if state is not None:
            await self._ingest_light_state(light, state)
        pass  # panels load rooms/pages via HTTP config; no MQTT publish needed

    async def remove_light(self, light_id: int) -> None:
        light = self._light_by_id(light_id)
        self.config.lights = [l for l in self.config.lights if l.id != light_id]
        # P279 LOW fix: the entity's state listener goes with it
        unsub = self._light_unsubs.pop(light.ha_entity, None)
        if unsub is not None:
            unsub()
        await self.async_save()

    async def update_panel(self, panel_id: int, body: dict) -> None:
        panel = next((p for p in self.config.panels if p.id == panel_id), None)
        if panel is None:
            return
        if "accepted" in body:
            panel.accepted = bool(body["accepted"])
        if "name" in body and body["name"]:
            panel.name = str(body["name"])
        if "room_id" in body:
            panel.room_id = int(body["room_id"] or 0)
        await self.async_save()
        if panel.accepted and not panel.denied:
            # _send_panel_config already delivers register_accept + reload
            # AND the online status; a second status publish here duplicated
            # every STOMP status frame on every panel save.
            await self._send_panel_config(panel)

    async def remove_panel(self, panel_id: int) -> None:
        panel = next((p for p in self.config.panels if p.id == panel_id), None)
        self.config.panels = [p for p in self.config.panels if p.id != panel_id]
        if panel is not None:
            # Remember the MAC so its 3s re-register cannot resurrect the row.
            mac = topic_safe(panel.mac)
            if mac and mac not in self.config.settings.ignored_macs:
                self.config.settings.ignored_macs.append(mac)
            self.purge_panel_caches(panel)
        await self.async_save()
        self.notify_panels_changed()

    def purge_panel_caches(self, panel: PanelConfig) -> None:
        """Drop per-MAC caches/listeners so removals don't leak state."""
        mac = topic_safe(panel.mac)
        self._relay_state = {k: v for k, v in self._relay_state.items()
                             if not (isinstance(k, tuple) and k[0] == mac) and k != panel.mac}
        self._log_backlog.pop(panel.mac, None)
        self._last_telemetry.pop(panel.mac, None)
        self._last_ota_trigger.pop(f"{panel.mac}/fw", None)
        self._last_ota_trigger.pop(f"{panel.mac}/tft", None)
        self._relay_listeners = {k: v for k, v in self._relay_listeners.items() if v}

    def allow_mac(self, mac: str) -> bool:
        """Stop ignoring a deleted panel's MAC (Denied page "Allow again")."""
        want = topic_safe(mac)
        before = len(self.config.settings.ignored_macs)
        self.config.settings.ignored_macs = [
            m for m in self.config.settings.ignored_macs if topic_safe(m) != want
        ]
        if len(self.config.settings.ignored_macs) != before:
            self.notify_panels_changed()
            return True
        return False

    def is_ignored_mac(self, mac: str) -> bool:
        return topic_safe(mac) in self.config.settings.ignored_macs

    # ------------------------------------------------------------------
    # P215/P216 discovery — SEE panels that have no MQTT credentials yet
    # ------------------------------------------------------------------

    _MDNS_TYPE = "_http._tcp.local."

    async def _start_discovery_browser(self) -> None:
        """Continuous mDNS browser: the freshly flashed panel advertises
        itself the moment it joins WiFi; this keeps the discovered cache
        live so the manager sees it WITHOUT any user action. NOT name-based:
        any _http._tcp service is looked up and identified by its status
        signature — a hardcoded advertisement name would both miss renamed
        panels and conflict when several panels exist (the firmware's
        fixed 'NSPanelCore' name is a P148-era leftover)."""
        try:
            from homeassistant.components.zeroconf import async_get_instance
            zc = await async_get_instance(self.hass)
        except Exception:  # noqa: BLE001 — zeroconf not available: no discovery
            _LOGGER.warning("Zeroconf unavailable — panel discovery disabled")
            return
        from zeroconf import ServiceBrowser

        self._discovery_zc = zc
        manager = self

        class _Listener:
            """mDNS events land in the browser thread — everything touching
            hass state is scheduled onto the event loop."""

            def add_service(self, zc_, type_, name):
                manager._schedule_discovery_lookup(type_, name)

            def update_service(self, zc_, type_, name):
                manager._schedule_discovery_lookup(type_, name)

            def remove_service(self, zc_, type_, name):
                manager.hass.loop.call_soon_threadsafe(
                    manager.hass.async_create_task,
                    manager._drop_discovered_service(name),
                )

        self._discovery_browser = await self.hass.async_add_executor_job(
            ServiceBrowser, zc, self._MDNS_TYPE, _Listener()
        )
        _LOGGER.info("Panel discovery browser running on %s", self._MDNS_TYPE)
        # P387: the ESPHome family (Blackymas Blueprint / NSPanel Easy /
        # sairon) advertises _esphomelib._tcp - the same browser records
        # the family; the OTA client for it is the phase-2 work (the
        # honest status in the UI).
        esphome_type = "_esphomelib._tcp.local."

        class _FamilyListener:
            def add_service(self, zc_, type_, name):
                # the TXT records (project_name) travel with the service —
                # resolve the cached info (zeroconf's own thread, NOT the
                # HA loop; a short timeout, the records are usually cached).
                try:
                    info = zc_.get_service_info(type_, name, timeout=2000)
                except Exception:  # noqa: BLE001 — the discovery is best-effort
                    info = None
                manager._record_esphome_panel(name, info)

            def update_service(self, zc_, type_, name):
                self.add_service(zc_, type_, name)

            def remove_service(self, zc_, type_, name):
                pass

        self._esphome_browser = await self.hass.async_add_executor_job(
            ServiceBrowser, zc, esphome_type, _FamilyListener()
        )
        _LOGGER.info("ESPHome discovery browser running on %s", esphome_type)

    # P398 (user: "FIND THE INFO!!! what devices I have is irrelevant"): the
    # NSPanel discriminator is the device's OWN mDNS declaration, not the
    # node name. The ESPHome mDNS TXT record `project_name` (format
    # author.project_name) is set by the NSPanel firmwares themselves:
    #   - Blackymas NSPanel HA Blueprint: esphome/nspanel_esphome_base.yaml
    #     → project: name: Blackymas.NSPanel_HA_Blueprint
    #   - NSPanel Easy: esphome/nspanel_esphome_base.yaml
    #     → project: name: edwardtfn.NSPanel-Easy
    # (verified in both repos; ESPHome exposes project.name via mDNS —
    # docs: esphome.io "Project information ... exposed via ... mDNS").
    # Other ESPHome devices have NO project_name or a different project —
    # they are NOT panels and are filtered out. A NEW NSPanel ESPHome
    # project with "nspanel" in its declared project name is also matched
    # (the suffix check after the author dot).
    _NSPANEL_PROJECT_TOKENS = ("nspanel", "nspanel_ha_blueprint", "nspanel-easy")

    def _record_esphome_panel(self, name: str, info=None) -> None:
        """P387: an ESPHome NSPanel advertised itself (_esphomelib._tcp).

        P398: the filter is the device's declared mDNS TXT `project_name`
        (Blackymas.NSPanel_HA_Blueprint / edwardtfn.NSPanel-Easy — the
        devices self-declare), NOT the node name: every ESPHome device on
        the network advertises _esphomelib, and other users have other
        devices. The OTA client for this family is the phase-2 work —
        the honest status in the UI says the migration is coming."""
        if info is not None:
            project_name = ((info.properties or {}).get("project_name") or "").strip()
            pl = project_name.lower()
            # fail CLOSED: the known NSPanel projects ALWAYS declare
            # project_name — a record without it (or with a different
            # project) is NOT a panel, for every user.
            if not any(tok in pl for tok in self._NSPANEL_PROJECT_TOKENS):
                return
        node = (name or "").split(".")[0]
        if not node:
            return
        # P412 (the user's accept loop): an ACCEPTED panel must NEVER
        # re-appear in the discovery — the mDNS advertisement continues
        # after the accept, and the in-memory discovery reset at every
        # restart re-added the accepted panel (the user accepted the SAME
        # panel after every restart).
        if self._is_accepted_identity(node):
            return
        key = f"esphome:{node}"
        if key in self._discovered_panels:
            return
        self._discovered_panels[key] = {
            "address": "",
            "hostname": node,
            "version": "",
            "mqtt": "",
            "warnings": "",
            "family": "esphome",
            "state": "online",
        }
        _LOGGER.info("ESPHome NSPanel discovered: %s (the OTA bridge is phase 2)", node)

    def _is_accepted_identity(self, node: str) -> bool:
        """P412: True when the node/topic matches an ACCEPTED panel (the
        wifi_hostname, the display name or the mac). The discovery must
        never re-offer a panel the user already accepted."""
        node_l = (node or "").strip().lower()
        if not node_l:
            return False
        for pr in getattr(getattr(self, "config", None), "panels", None) or []:
            if not getattr(pr, "accepted", False):
                continue
            for cand in (getattr(pr, "wifi_hostname", ""), getattr(pr, "name", ""),
                         getattr(pr, "mac", "")):
                if cand and str(cand).strip().lower() == node_l:
                    return True
        return False

    def clear_discovered_for(self, hostname: str) -> None:
        """P412: the accept REMOVES the discovered entry — the user must
        never see the same panel in the discovery after accepting it."""
        host_l = (hostname or "").strip().lower()
        if not host_l:
            return
        for k in [k for k, v in self._discovered_panels.items()
                  if str((v or {}).get("hostname", "")).strip().lower() == host_l]:
            self._discovered_panels.pop(k, None)

    @callback
    def _on_tasmota_lwt(self, msg) -> None:
        """P387: a Tasmota-family NSPanel announced itself (the LWT birth).

        The Tasmota-based NSPanel firmwares (joBr99 nspanel-lovelace-ui and
        friends) publish `tele/<topic>/LWT` = Online/Offline on the shared
        broker. The Core recognizes the family, records the panel with its
        own topic identity, and the UI offers the migration (the
        OtaUrl/Upgrade bridge publishes the Core's served binary through
        the Tasmota's own OTA)."""
        payload = (msg.payload or "").strip()
        if payload.lower() != "online":
            return
        parts = str(msg.topic).split("/")
        if len(parts) < 2:
            return
        topic = parts[1]
        if self._is_accepted_identity(topic):
            return  # P412: an accepted panel is never re-discovered
        key = f"tasmota:{topic}"
        if self._discovered_panels.get(key, {}).get("state") == "online":
            return  # already announced
        self._discovered_panels[key] = {
            "address": "",
            "hostname": topic,
            "version": "",
            "mqtt": "",
            "warnings": "",
            "family": "tasmota",
            "state": "online",
        }
        _LOGGER.info("Tasmota-family NSPanel discovered on topic %s - the migration can be started from the panel list", topic)

    def _schedule_discovery_lookup(self, type_: str, name: str) -> None:
        # No name gate: identity comes from the status signature, not the
        # advertised name. Unrelated _http._tcp services fail the fetch or
        # the signature check and are dropped cheaply.
        self.hass.loop.call_soon_threadsafe(
            self.hass.async_create_task, self._adopt_discovered_service(name)
        )

    async def _adopt_discovered_service(self, name: str) -> None:
        zc = self._discovery_zc
        if zc is None:
            return
        info = await self.hass.async_add_executor_job(
            zc.get_service_info, self._MDNS_TYPE, name, 2500
        )
        if info is None:
            return
        addresses = [a for a in info.parsed_addresses() if a]
        if not addresses:
            return
        self._discovered_name_ips[name] = set(addresses)
        for addr in addresses:
            if addr in self._discovered_panels:
                continue
            status = await self._fetch_panel_status(addr)
            if status is not None:
                self._discovered_panels[addr] = status
                _LOGGER.info(
                    "Discovered panel %s at %s (fw %s, MQTT %s)",
                    status.get("hostname"), addr, status.get("version"), status.get("mqtt"),
                )

    async def _drop_discovered_service(self, name: str) -> None:
        for addr in self._discovered_name_ips.pop(name, set()):
            self._discovered_panels.pop(addr, None)


    async def _fetch_panel_status(self, addr: str) -> dict | None:
        def _get():
            import urllib.request
            with urllib.request.urlopen(f"http://{addr}/status.json", timeout=4) as resp:
                import json as _json
                return _json.loads(resp.read().decode("utf-8", "replace"))
        try:
            data = await self.hass.async_add_executor_job(_get)
        except Exception:  # noqa: BLE001 — one dead candidate must not kill discovery
            return None
        if not isinstance(data, dict) or not all(k in data for k in _PANEL_STATUS_KEYS):
            return None
        return {
            "address": addr,
            "hostname": str(data.get("hostname") or ""),
            "version": str(data.get("version") or ""),
            "mqtt": str(data.get("mqtt") or ""),
            "warnings": str(data.get("warnings") or ""),
            "family": "nspanel_core",
        }

    async def discover_panels(self, browse_seconds: float = 2.5) -> list[dict]:
        """On-demand fallback scan (used only when the continuous browser's
        cache is still empty). Name-agnostic like the browser: browse every
        _http._tcp service, keep the ones whose status.json carries the
        panel signature."""
        zc = self._discovery_zc
        if zc is None:
            return []

        import queue
        import threading

        def _scan() -> list[str]:
            from zeroconf import ServiceBrowser

            q: "queue.Queue[str]" = queue.Queue()

            class _QListener:
                def add_service(self, zc_, type_, name):
                    q.put(name)

                def update_service(self, zc_, type_, name):
                    q.put(name)

                def remove_service(self, zc_, type_, name):
                    pass

            browser = ServiceBrowser(zc, self._MDNS_TYPE, _QListener())
            try:
                threading.Event().wait(browse_seconds)
            finally:
                browser.cancel()
            names = []
            while True:
                try:
                    names.append(q.get_nowait())
                except queue.Empty:
                    break
            return names

        names = await self.hass.async_add_executor_job(_scan)
        for name in names:
            await self._adopt_discovered_service(name)
        return list(self._discovered_panels.values())

    async def discover_snapshot(self) -> list[dict]:
        """The live discovery list for the UI: the browser's cache, filtered
        by declined hostnames and already-known panels. If the cache is
        empty (just-started race), fall back to one on-demand scan."""
        if not self._discovered_panels:
            found = await self.discover_panels()
            for p in found:
                self._discovered_panels[p["address"]] = p
        from .const import topic_safe
        declined = {topic_safe(h) for h in (getattr(self.config.settings, "discovery_denied", []) or [])}
        known = {topic_safe(p.wifi_hostname or p.name) for p in self.config.panels}
        out = []
        for status in list(self._discovered_panels.values()):
            key = topic_safe(status.get("hostname") or "")
            if key and (key in declined or key in known):
                continue
            out.append(status)
        return out

    def maybe_preaccept_hostname(self, panel, friendly_name: str) -> bool:
        """The discovery-accept contract: a hostname accepted at DISCOVERY
        time accepts the panel automatically when it registers over MQTT."""
        from .const import topic_safe
        pre = getattr(self.config.settings, "pre_accepted_hostnames", []) or []
        if not pre:
            return False
        key = topic_safe(friendly_name) or topic_safe(panel.wifi_hostname or "")
        if not key or key not in {topic_safe(h) for h in pre}:
            return False
        panel.accepted = True
        panel.denied = False
        self.config.settings.pre_accepted_hostnames = [
            h for h in pre if topic_safe(h) != key
        ]
        return True

    def export_state(self) -> dict:
        data = self.config.to_dict()
        data["panels"] = [asdict(p) for p in self.config.panels]
        return data

    # ------------------------------------------------------------------
    # Light state machines
    # ------------------------------------------------------------------

    async def _on_light_state_event(self, event: Event) -> None:
        new_state: State | None = event.data.get("new_state")
        entity_id = event.data.get("entity_id")
        if new_state is None or entity_id is None:
            return
        light = next((l for l in self.config.lights if l.ha_entity == entity_id), None)
        if light is None:
            return
        await self._ingest_light_state(light, new_state)

    async def _on_thermostat_state_event(self, event: Event) -> None:
        new_state = event.data.get("new_state")
        if new_state is None or new_state.state in ("unknown", "unavailable"):
            return
        for th in self.config.thermostats:
            if th.ha_entity == new_state.entity_id:
                try:
                    th.current_temperature = float(new_state.attributes.get("current_temperature", 0))
                except (ValueError, TypeError):
                    pass
                try:
                    th.set_temperature = float(new_state.attributes.get("temperature", th.set_temperature))
                except (ValueError, TypeError):
                    pass
                pass  # firmware has no thermostat MQTT consumer; state stays in HA


    async def _ingest_light_state(self, light: LightConfig, new_state: State) -> None:
        changed = False
        attrs = new_state.attributes or {}
        ha_state = new_state.state

        if ha_state == "on":
            if not light.state:
                changed = True
            light.state = True
            if light.can_dim:
                if attrs.get("brightness") is not None:
                    brightness = int(float(attrs["brightness"]) / 255 * 100)
                else:
                    brightness = 100
                if brightness != light.brightness:
                    changed = True
                light.brightness = brightness
            else:
                if light.brightness != 100:
                    changed = True
                light.brightness = 100
        elif ha_state == "off":
            if light.state:
                changed = True
            light.state = False

        color_mode = attrs.get("color_mode")
        if color_mode == "color_temp" and light.can_color_temperature:
            light.mode = "default"
            kelvin = attrs.get("color_temp_kelvin")
            if kelvin is not None and int(kelvin) != light.color_temp:
                changed = True
                light.color_temp = int(kelvin)
        elif color_mode == "hs" and light.can_rgb:
            light.mode = "rgb"
            hs = attrs.get("hs_color")
            if hs and len(hs) >= 2 and (int(hs[0]) != light.hue or int(hs[1]) != light.saturation):
                changed = True
                light.hue = int(hs[0])
                light.saturation = int(hs[1])

        if changed:
            self._schedule_save()
            await self._publish_light_state(light)

    async def _publish_light_state(self, light: LightConfig) -> None:
        """Publish plain-text light state the firmware subscribes to.

        nspanel/entities/light/<id>/{state_brightness_pct,state_kelvin,
        state_hue,state_sat} — atoi-parsed by the panel. Kelvin is absolute
        (the panel clamps to color_temp_min/max and applies reverse itself).
        """
        settings = self.config.settings
        base = f"nspanel/entities/light/{light.id}"
        kelvin = light.color_temp or settings.color_temp_min
        kelvin = min(max(int(kelvin), settings.color_temp_min), settings.color_temp_max)
        await self._publish(f"{base}/state_brightness_pct", str(light.brightness if light.state else 0), True)
        await self._publish(f"{base}/state_kelvin", str(kelvin), True)
        await self._publish(f"{base}/state_hue", str(int(light.hue)), True)
        await self._publish(f"{base}/state_sat", str(int(light.saturation)), True)



    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def _on_manager_command(self, msg) -> None:
        """Panel JSON commands on nspanel/mqttmanager/command.

        Firmware shapes (all JSON):
        - {"command": "register_request", "mac_origin", "friendly_name", ...}
        - {"method": "set", "attribute": "brightness"|"kelvin"|"saturation"|"hue",
           <attribute>: <int>, "entity_ids": [<panel light ids>]}
        - {"command": "activate_scene"|"save_scene", "scene_id": <id>}
        """
        try:
            data = json.loads(msg.payload)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        if data.get("command") == "register_request":
            mac = data.get("mac_origin") or data.get("mac_address") or data.get("mac") or ""
            if mac:
                await self._handle_register_request(mac, data)
            return
        if data.get("command") == "activate_scene":
            scene = next(
                (s for s in self.config.scenes if s.id == data.get("scene_id")), None
            )
            if scene is not None:
                await self._activate_scene(scene, None)
            else:
                _LOGGER.warning("activate_scene for unknown scene %r", data.get("scene_id"))
            return
        if data.get("command") == "save_scene":
            scene = next(
                (s for s in self.config.scenes if s.id == data.get("scene_id")), None
            )
            if scene is not None and not scene.ha_entity:
                await self._save_scene(scene)
            else:
                _LOGGER.warning("save_scene for unknown/managed scene %r", data.get("scene_id"))
            return
        if data.get("method") == "set":
            attribute = data.get("attribute", "")
            entity_ids = data.get("entity_ids") or []
            value_key = {"brightness": "brightness", "kelvin": "kelvin",
                         "saturation": "saturation", "hue": "hue"}.get(attribute)
            if value_key is None:
                _LOGGER.warning("Unknown panel light attribute %r", attribute)
                return
            try:
                value = int(data.get(value_key, 0))
            except (ValueError, TypeError):
                _LOGGER.warning("Bad panel light value %r", data.get(value_key))
                return
            for light_id in entity_ids:
                try:
                    lid = int(light_id)
                except (ValueError, TypeError):
                    continue
                light = self._light_by_id(lid)
                if light is None:
                    _LOGGER.warning("Panel set for unknown light id %r", light_id)
                    continue
                if attribute == "brightness":
                    lc = {"has_brightness": True, "brightness": value}
                elif attribute == "kelvin":
                    lc = {"has_color_temperature": True, "color_temperature": value}
                elif attribute == "hue":
                    lc = {"has_hue": True, "hue": value}
                else:  # saturation
                    lc = {"has_saturation": True, "saturation": value}
                await self._apply_light_command(light, lc)
            return
        _LOGGER.debug("Ignoring unknown manager command %r", data.get("command") or data.get("method"))

    async def _on_relay_state(self, msg) -> None:
        state = str(msg.payload).strip().lower() in ("1", "true", "on")
        # Dispatch by (mac, relay), never by topic string: the topic carries
        # the hostname, which changes on rename — MAC-keyed state survives.
        # Parse the segment verbatim (hostnames keep case/spaces on the wire).
        segment, relay = "", 0
        try:
            parts = str(msg.topic).split("/")
            if len(parts) == 3 and parts[0] == "nspanel" and parts[2] in ("r1_state", "r2_state"):
                segment = parts[1]
                relay = int(parts[2][1])
        except (ValueError, TypeError, IndexError):
            segment, relay = "", 0
        panel = self._panel_by_topic(segment) if segment else None
        key = (topic_safe(panel.mac), relay) if panel is not None and relay in (1, 2) else None
        if key is None:
            # Unparseable or unknown panel: keep the raw topic as a fallback
            # key so the payload is still recorded.
            self._relay_state[msg.topic] = state
            return
        self._relay_state[key] = state
        for listener in list(self._relay_listeners.get(key, [])):
            try:
                listener(state)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Relay listener failed")

    def _on_ui_send(self, frame: dict) -> None:
        """Bridge UI actions (STOMP SEND from the browser) to MQTT.

        The browser cannot publish MQTT itself. Only nspanel/<panel>/command
        destinations from a known panel are forwarded, and the payload is
        normalized to the JSON the firmware parses (bare words like
        'reboot' become {"command": "reboot"}; gui_update maps to tft_update).
        """
        dest = str(frame.get("destination", ""))
        parts = dest.split("/")
        if len(parts) != 3 or parts[0] != "nspanel" or parts[2] != "command":
            return
        panel = self._panel_by_topic(parts[1])
        if panel is None or not panel.accepted:
            _LOGGER.warning("STOMP SEND to unknown/unaccepted panel %r ignored", parts[1])
            return
        body = str(frame.get("body", "") or "").strip()
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict) or "command" not in payload:
                raise ValueError("no command key")
        except (ValueError, TypeError):
            command = {"gui_update": "tft_update", "firmware_update_force": "firmware_update"}.get(body, body)
            payload = {"command": command}
        self.hass.async_create_task(
            self._publish(self._panel_cmd_topic(panel, "command"), json.dumps(payload))
        )

    async def _on_panel_log(self, msg) -> None:
        """Forward panel log lines to the UI over STOMP.

        The firmware publishes JSON lines to nspanel/<hostname>/log; the edit
        page subscribes to nspanel/<mac>/log (live) and .../log_backlog.
        """
        panel = self._panel_by_msg_topic(msg, "log")  # P319: verbatim fallback
        if panel is None or self.ui_bus is None:
            return
        segment = self._topic_segment(msg.topic)
        self._note_panel_hostname(panel, self._topic_segment(msg.topic))
        if isinstance(msg.payload, (bytes, bytearray)):
            text = msg.payload.decode("utf-8", "replace")
        else:
            text = str(msg.payload)
        try:
            entry = json.loads(text)
            if not isinstance(entry, dict):
                entry = {"time": "", "level": "INFO", "message": text}
        except (ValueError, TypeError):
            entry = {"time": "", "level": "INFO", "message": text}
        if not entry.get("time"):
            # P91: the firmware sends no timestamp — stamp arrival time
            # HA-side (the ESP has no wall clock) so the settings log page
            # shows when each line arrived instead of a blank cell.
            from datetime import datetime, timezone
            entry["time"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        backlog = self._log_backlog.setdefault(panel.mac, [])
        backlog.append(entry)
        del backlog[:-50]
        base = panel_topic(panel.mac, "log")
        self.ui_bus.update_topic(base, json.dumps(entry))
        self.ui_bus.set_retained(f"{base}_backlog", True)
        self.ui_bus.update_topic(f"{base}_backlog", json.dumps({"logs": backlog}))

    def _register_accept_reply(self, panel: PanelConfig) -> str:
        return json.dumps({
            "command": "register_accept",
            "address": self.config.settings.manager_address,
            "port": self.config.settings.manager_port,
            "config_topic": f"nspanel/{panel.mac}/config",
        })

    async def _apply_light_command(self, light: LightConfig, lc: dict | None, toggle_on: bool | None = None) -> None:
        settings = self.config.settings
        service_data: dict[str, Any] = {}

        if toggle_on is not None:
            light.state = toggle_on
            service = "turn_on" if toggle_on else "turn_off"
        elif lc is not None:
            if lc.get("has_brightness"):
                light.brightness = min(max(int(lc.get("brightness", 0)), 0), 100)
            if lc.get("has_color_temperature"):
                light.mode = "default"
                light.color_temp = int(lc.get("color_temperature", 0))
            if lc.get("has_hue") or lc.get("has_saturation"):
                light.mode = "rgb"
                light.hue = int(lc.get("hue", 0))
                light.saturation = int(lc.get("saturation", 0))
            if lc.get("has_brightness"):
                light.state = light.brightness > 0
            service = "turn_on" if light.state else "turn_off"
        else:
            service = "turn_on" if light.state else "turn_off"

        if service == "turn_on":
            if light.can_dim and light.brightness:
                service_data["brightness_pct"] = light.brightness
            if light.mode == "default" and light.can_color_temperature:
                service_data["color_temp_kelvin"] = light.color_temp or settings.color_temp_min
            elif light.mode == "rgb" and light.can_rgb:
                service_data["hs_color"] = (light.hue, light.saturation)

        await self.hass.services.async_call(
            "light", service, {"entity_id": light.ha_entity, **service_data}
        )
        await self._publish_light_state(light)

    async def _save_scene(self, scene: SceneConfig) -> None:
        """Save current light states into an NSPM-managed scene."""
        page = next((p for p in self.config.pages if p.id == scene.page_id), None)
        room_id = page.room_id if page and page.room_id else None
        light_states = []
        for light in self.config.lights:
            if room_id is None or light.room_id != room_id:
                continue
            light_states.append(
                {
                    "light_id": light.id,
                    "light_level": light.brightness if light.state else 0,
                    "color_mode": "rgb" if light.mode == "rgb" else "dimmer",
                    "color_temperature": light.color_temp,
                    "hue": light.hue,
                    "saturation": light.saturation,
                }
            )
        scene.light_states = light_states
        await self.async_save()
        _LOGGER.info("Saved scene %s (%s)", scene.id, scene.name)

    async def _poll_weather(self, now) -> None:
        """Poll open-meteo and publish the JSON the firmware renders.

        nspanel/status/weather (retained JSON): icon/temp/wind/sunrise/
        sunset/maxmin/prepro + forecast[] of {day,icon,maxmin,prepro,wind}.
        """
        from homeassistant.helpers import aiohttp_client
        from homeassistant.util import dt as dt_util

        s = self.config.settings
        try:
            lat = float(s.location_latitude)
            lon = float(s.location_longitude)
        except (ValueError, TypeError):
            return
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return
        try:
            temp_unit = "fahrenheit" if s.use_fahrenheit else "celsius"
            precip_unit = "inch" if s.precipitation_format == "inch" else "mm"
            wind_unit = {"kmh": "kmh", "ms": "ms", "mph": "mph", "kn": "kn"}.get(s.wind_speed_format, "kmh")
            url = (
                f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
                f"&current=temperature_2m,relative_humidity_2m,precipitation,weather_code,wind_speed_10m,wind_gusts_10m"
                f"&daily=weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset,precipitation_sum,precipitation_probability_max,wind_speed_10m_max,wind_gusts_10m_max"
                f"&timeformat=unixtime&temperature_unit={temp_unit}&precipitation_unit={precip_unit}&wind_speed_unit={wind_unit}&timezone=auto"
            )
            session = aiohttp_client.async_get_clientsession(self.hass)
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status != 200:
                    _LOGGER.warning("Weather fetch failed: HTTP %s", resp.status)
                    return
                data = await resp.json()
            ICONS = {0: "sunny", 1: "partlytuner_day", 2: "cloudy_weather_day", 3: "overcast",
                     45: "fog", 48: "fog", 51: "rainy", 53: "rainy", 55: "rainy", 56: "sleet", 57: "sleet",
                     61: "rainy", 63: "rainy", 65: "rainy", 66: "sleet", 67: "sleet", 71: "snowy", 73: "snowy",
                     75: "snowy", 77: "snowy", 80: "rainy", 81: "rainy", 82: "rainy", 85: "snowy", 86: "snowy",
                     95: "thunderstorm", 96: "thunderstorm", 99: "thunderstorm"}
            def icon(code):
                try:
                    return ICONS.get(int(code), "cloudy_weather_day")
                except (ValueError, TypeError):
                    return "cloudy_weather_day"
            def num(v, default=0):
                try:
                    return v if isinstance(v, (int, float)) else float(v)
                except (ValueError, TypeError):
                    return default
            def fmt_temp(v):
                v = num(v)
                if s.use_fahrenheit:
                    return f"{int(round(v))}°F"
                return f"{int(round(v))}°C"
            def fmt_wind(v):
                v = num(v)
                if s.wind_speed_format == "ms":
                    return f"{v:.1f} m/s"
                if s.wind_speed_format == "mph":
                    return f"{int(round(v))} mph"
                if s.wind_speed_format == "kn":
                    return f"{int(round(v))} kn"
                return f"{int(round(v))} km/h"
            def fmt_time_local(ts):
                try:
                    return dt_util.as_local(
                        dt_util.utc_from_timestamp(int(ts))
                    ).strftime("%H:%M")
                except Exception:  # noqa: BLE001
                    return ""
            def day_name(ts):
                try:
                    return dt_util.as_local(
                        dt_util.utc_from_timestamp(int(ts))
                    ).strftime("%a")
                except Exception:  # noqa: BLE001
                    return ""
            cur = data.get("current", {}) or {}
            daily = data.get("daily", {}) or {}

            # Outside temperature from a HA sensor instead of open-meteo
            # when the user picked a sensor provider on the weather page.
            outside_temp = None
            provider = (s.outside_temp_provider or "").strip()
            sensor_entity = (s.outside_temp_sensor_entity or "").strip()
            if provider and sensor_entity:
                st = self.hass.states.get(sensor_entity)
                if st is not None and st.state not in ("unknown", "unavailable", ""):
                    try:
                        outside_temp = float(st.state)
                    except (ValueError, TypeError):
                        outside_temp = None

            def dl(key, i, default=0):
                vals = daily.get(key) or []
                return vals[i] if i < len(vals) else default

            n_days = min(5, len(daily.get("weather_code", []) or []))
            forecast = []
            for i in range(n_days):
                forecast.append({
                    "day": day_name(dl("time", i, 0)),
                    "icon": icon(dl("weather_code", i, 0)),
                    "maxmin": f"{fmt_temp(dl('temperature_2m_max', i))}/{fmt_temp(dl('temperature_2m_min', i))}",
                    "prepro": f"{precip_unit} {int(num(dl('precipitation_probability_max', i)))}%",
                    "wind": fmt_wind(dl("wind_speed_10m_max", i)),
                })
            payload = {
                "icon": icon(cur.get("weather_code", 0)),
                "temp": fmt_temp(outside_temp if outside_temp is not None else cur.get("temperature_2m", 0)),
                "wind": fmt_wind(cur.get("wind_speed_10m", 0)),
                "sunrise": fmt_time_local(dl("sunrise", 0, 0)),
                "sunset": fmt_time_local(dl("sunset", 0, 0)),
                "maxmin": f"{fmt_temp(dl('temperature_2m_max', 0))}/{fmt_temp(dl('temperature_2m_min', 0))}",
                "prepro": f"{num(cur.get('precipitation', 0))} {precip_unit}",
                "forecast": forecast,
            }
            await self._publish("nspanel/status/weather", json.dumps(payload), True)
            _LOGGER.debug("Weather update published")
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("Weather poll failed: %s", exc)

    async def _activate_scene(self, scene: SceneConfig, triggering_room_id: int | None = None) -> None:
        """Activate a scene — HA scene/script or NSPM-saved light states."""
        if scene.ha_entity:
            # HA-backed scene/script
            if scene.ha_entity.startswith("scene."):
                await self.hass.services.async_call(
                    "scene", "turn_on", {"entity_id": scene.ha_entity}
                )
            elif scene.ha_entity.startswith("script."):
                await self.hass.services.async_call(
                    "script", "turn_on",
                    {"entity_id": scene.ha_entity, "variables": {"nspanelmanager": {
                        "scene_name": scene.name,
                        "scene_id": scene.id,
                    }}},
                )
            return
        # NSPM-managed scene: apply saved light states
        for ls in scene.light_states:
            light = self._light_by_id(ls.get("light_id", 0))
            if light is None:
                continue
            level = ls.get("light_level", 0)
            if level <= 0:
                light.state = False
                await self.hass.services.async_call("light", "turn_off", {"entity_id": light.ha_entity})
            else:
                light.state = True
                light.brightness = level
                svc_data = {"entity_id": light.ha_entity, "brightness_pct": level}
                if ls.get("color_mode") == "dimmer" and light.can_color_temperature:
                    light.color_temp = ls.get("color_temperature", light.color_temp)
                    svc_data["color_temp_kelvin"] = light.color_temp
                elif ls.get("color_mode") == "rgb" and light.can_rgb:
                    light.mode = "rgb"
                    light.hue = ls.get("hue", 0)
                    light.saturation = ls.get("saturation", 0)
                    svc_data["hs_color"] = (light.hue, light.saturation)
                await self.hass.services.async_call("light", "turn_on", svc_data)
            await self._publish_light_state(light)

    async def _republish_all_state(self) -> None:
        """Republish light states for all mapped lights (plain-text topics)."""
        for light in self.config.lights:
            await self._publish_light_state(light)
        await self._publish_time(None)

    # ------------------------------------------------------------------
    # Time publishing
    # ------------------------------------------------------------------


    async def _publish_time(self, now) -> None:
        from homeassistant.util import dt as dt_util

        settings = self.config.settings
        current = dt_util.as_local(now) if now else dt_util.now()
        time_str = (
            current.strftime("%I:%M")
            if settings.clock_us_style
            else current.strftime("%H:%M")
        )
        ampm = current.strftime("%p") if settings.clock_us_style else ""
        try:
            date_str = current.strftime(settings.date_format or "%d/%m")
        except (ValueError, TypeError):
            date_str = current.strftime("%d/%m")
        # Legacy fixed topics the firmware subscribes to (ScreensaverPage).
        try:
            await self._publish("nspanel/status/time", time_str, True)
            await self._publish("nspanel/status/date", date_str, True)
            await self._publish("nspanel/status/ampm", ampm, True)
        except Exception as err:  # noqa: BLE001
            # P165: never fail setup for a not-yet-connected client —
            # the 60 s cadence retries.
            _LOGGER.debug("Time publish skipped (MQTT not ready): %s", err)
        # Per-panel screensaver mode (ScreensaverPage subscribes to it).
        # "global" must be resolved to the actual mode: the firmware treats
        # the raw payload as the mode string and logs Unknown-mode errors.
        from .dashboard import _resolve_screensaver_mode

        for panel in self.config.panels:
            if panel.accepted:
                mode = _resolve_screensaver_mode(panel, settings)
                await self._publish(
                    self._panel_cmd_topic(panel, "screensaver_mode"),
                    mode,
                    True,
                )
