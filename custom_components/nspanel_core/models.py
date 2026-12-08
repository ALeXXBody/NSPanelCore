"""Data model for NSPanel Core configuration, persisted in HA storage.

Replaces the shared SQLite schema the add-on used (web_room, web_entity,
web_roomentitiespage, web_scene, web_nspanel, web_settings). The panels see
exactly the same MQTT/protobuf contract — only the storage moved.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class LightConfig:
    id: int
    name: str
    ha_entity: str  # Home Assistant entity_id, e.g. "light.lounge"
    room_id: int
    page_id: int
    page_slot: int
    light_type: str = "table"  # "ceiling" | "table"
    can_dim: bool = False
    can_color_temperature: bool = False
    can_rgb: bool = False
    controlled_from_main_page: bool = True

    # live state (mirrors what the C++ bridge kept in entity_data)
    state: bool = False
    brightness: int = 0  # 0-100
    color_temp: int = 0  # kelvin
    hue: int = 0
    saturation: int = 0
    mode: str = "default"  # "default" | "rgb"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LightConfig":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})




@dataclass
class ThermostatConfig:
    id: int
    name: str
    ha_entity: str  # climate.x
    room_id: int
    page_id: int
    page_slot: int
    current_temperature: float = 0.0
    set_temperature: float = 0.0
    step_size: float = 0.5
    options: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ThermostatConfig":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})




@dataclass
class RelayGroupConfig:
    id: int
    name: str
    register_as_light: bool = False
    bindings: list[dict] = field(default_factory=list)  # [{"panel_mac":..., "relay_num": 1|2}]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RelayGroupConfig":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class RoomConfig:
    id: int
    name: str
    display_order: int = 0
    temp_sensor_entity: str = ""  # optional HA sensor for room temperature

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RoomConfig":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class EntityPageConfig:
    id: int
    room_id: int | None  # None = global page
    page_type: int = 4  # 4 / 8 / 12 entities
    is_scenes_page: bool = False
    display_order: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EntityPageConfig":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class SceneConfig:
    id: int
    name: str
    page_id: int
    page_slot: int
    ha_entity: str = ""  # "scene.x" or "script.x"; empty = NSPM-managed
    # NSPM-managed scenes carry saved light states
    light_states: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SceneConfig":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


# P369 (user request): the DRAG LAYOUT of the screensaver page — the
# "Build the Screensaver" preview's items are selectable and movable with
# the mouse, and the generated HMI bakes the positions in. The firmware
# drives the screensaver by OBJECT NAME (screensaver.<comp>.vis/txt), so a
# moved component keeps working — only its coordinates change.
# Each group is one draggable item: "box" = the kit's default bounding box
# (x, y, w, h), "comps" = {component name: (dx, dy) from the box origin}.
# The saved layout stores the new box origin per group; absent groups keep
# the kit's positions. The preview, the endpoint and the model clamp the
# origin identically (0..480-w, 0..320-h) so a dragged item can never
# leave the page — and every kit default below is legal under its own
# clamp (asserted by the tests).
SS_LAYOUT_GROUPS: dict[str, dict] = {
    "clock":     {"box": (150, 91, 200, 88), "comps": {
        "curTime": (0, 0)}},
    "date":      {"box": (175, 202, 300, 56), "comps": {
        "curDay": (0, 0)}},
    "ampm":      {"box": (205, 260, 80, 40), "comps": {
        "curAMPM": (0, 0)}},
    "wx_icon":   {"box": (24, 236, 64, 64), "comps": {
        "wx_sun": (0, 0), "wx_cloud": (0, 0), "wx_rain": (0, 0),
        "wx_snow": (0, 0)}},
    "outside":   {"box": (100, 240, 190, 52), "comps": {
        "wOutTemp": (0, 0)}},
    "inside":    {"box": (100, 288, 190, 32), "comps": {
        "wRoomTemp": (0, 0)}},
    "forecast0": {"box": (262, 236, 208, 48), "comps": {
        "fDay0": (48, 0), "fMM0": (48, 24), "fSun0": (0, 0),
        "fCloud0": (0, 0), "fRain0": (0, 0), "fSnow0": (0, 0)}},
    "forecast1": {"box": (262, 278, 208, 40), "comps": {
        "fDay1": (48, 10), "fMM1": (48, 10), "fSun1": (0, 0),
        "fCloud1": (0, 0), "fRain1": (0, 0), "fSnow1": (0, 0)}},
}


def normalize_ss_layout(value: object) -> dict:
    """Closed keys, int coords, clamped to the 480x320 page. Anything else
    (stored garbage, a hostile POST, a string transport) is dropped."""
    if isinstance(value, str):
        import json as _json
        try:
            value = _json.loads(value or "{}")
        except ValueError:
            return {}
    if not isinstance(value, dict):
        return {}
    clean: dict = {}
    for group, pos in value.items():
        spec = SS_LAYOUT_GROUPS.get(group)
        if spec is None or not isinstance(pos, dict):
            continue
        try:
            x, y = int(pos.get("x")), int(pos.get("y"))
        except (TypeError, ValueError):
            continue
        bw, bh = spec["box"][2], spec["box"][3]
        x = max(0, min(480 - bw, x))
        y = max(0, min(320 - bh, y))
        clean[group] = {"x": x, "y": y}
    return clean


@dataclass
class PanelConfig:
    id: int
    mac: str  # lowercase, no separators — as used in MQTT topics
    name: str
    model: str = "sonoff"
    version: str = "UNKNOWN"
    room_id: int = 0
    accepted: bool = False
    denied: bool = False
    # Panel behaviour (subset of NSPanelSettings protobuf fields)
    default_page: int = 0  # 0=MAIN, 1=SCENES, 2=ROOM
    screensaver_mode: str = "with_background"
    # P365 (user order): show/hide the clock and the date on the screensaver
    show_ss_clock: bool = True
    show_ss_date: bool = True
    screensaver_activation_timeout: int = 15
    min_button_push_time: int = 50
    button_long_press_time: int = 400
    special_mode_trigger_time: int = 350
    special_mode_release_time: int = 600
    screen_dim_level: int = 100
    screensaver_dim_level: int = 20
    clock_us_style: bool = False
    lock_to_default_room: bool = False
    use_fahrenheit: bool = False
    is_us_panel: bool = False
    us_panel_orientation: str = ""
    reverse_relays: bool = False
    relay1_default_mode: bool = False
    relay2_default_mode: bool = False
    # P357 (user order): the relay buttons live on the home page ONLY when
    # the user wants them there — this integration setting is the default
    # owner of that decision (the kit bakes nothing).
    show_home_relays: bool = True
    relay1_is_light: bool = False
    relay2_is_light: bool = False
    temperature_calibration: float = 0.0
    has_humidity: bool = False
    has_pressure: bool = False
    # P312 canonical button modes (match the firmware + UI):
    # 0=DIRECT 1=DETACHED 2=CUSTOM_MQTT 3=FOLLOW
    button1_mode: int = 0
    button2_mode: int = 0
    button1_mqtt_topic: str = ""
    button1_mqtt_payload: str = ""
    button2_mqtt_topic: str = ""
    button2_mqtt_payload: str = ""
    button1_detached_light: int = 0  # LEGACY binding (a manager light id) — kept for old configs
    button2_detached_light: int = 0
    # P312: the DETACHED binding is a Home Assistant entity_id DIRECTLY —
    # no lights-in-rooms detour. The manager routes the press to it.
    button1_detached_entity: str = ""
    button2_detached_entity: str = ""
    show_home_scenes: bool = True
    show_home_ceiling: bool = True
    show_home_table: bool = True
    show_home_kelvin: bool = True
    raise_to_100_light_level: int = 0
    temperature_unit: str = "celsius"
    inside_temperature_sensor_topic: str = ""
    # P306 — "Build the screensaver": clock/date style + weather details.
    # These are genuine persisted settings; every new field has a safe default
    # so an old stored config (from_dict filters unknown keys) upgrades cleanly.
    clock_font: str = "large"          # small | medium | large | xlarge
    clock_weight: str = "regular"      # regular | bold
    clock_color: str = "#c8cbce"       # #RRGGBB
    clock_align: str = "center"        # left | center | right
    date_font: str = "small"           # small | medium | large
    date_weight: str = "regular"       # regular | bold
    date_color: str = "#8b93a1"        # #RRGGBB
    date_align: str = "center"         # left | center | right
    show_ss_outside_temp: bool = False
    show_ss_room_temp: bool = False
    show_ss_forecast: bool = False
    show_ss_wind: bool = False
    show_ss_rain: bool = False
    show_ss_sunrise_sunset: bool = False
    ss_outside_temp_entity: str = ""
    ss_room_temp_entity: str = ""
    # P369 (user request): the drag layout — group -> {"x": int, "y": int}
    # anchors; absent groups keep the kit's default positions.
    ss_layout: dict = field(default_factory=dict)
    rooms: list[int] = field(default_factory=list)
    relay1_group: list[int] = field(default_factory=list)
    relay2_group: list[int] = field(default_factory=list)
    default_light_brightness: int = 0

    # runtime
    online: bool = False
    # P409 (the user: "WHO IS UPDATING THE KITCHEN PANEL FIRMWARE?!??!?!"
    # — the manager's automatic OTA evaluation was). THE SPLIT: the panel
    # firmware/graphics update ONLY via the explicit actions (the edit
    # page / the accept flow). auto_update=True restores the coupled
    # behavior per panel — the default is OFF.
    auto_update: bool = False
    firmware_md5: str = ""
    tft_md5: str = ""
    # P352: the panel's md5-record counter (the firmware bumps it at every
    # "delivered md5 recorded"). The Send flow snapshots it when the serving
    # slot is armed; a later report whose counter is at/below that snapshot
    # is a PRE-SEND record and must never complete the send.
    tft_md5_seq: int = 0
    littlefs_md5: str = ""
    wifi_hostname: str = ""
    ip_address: str = ""  # P216: from status telemetry — the provisioning push target
    # Last-seen MQTT topic segment (the panel's wifi_hostname). The firmware
    # publishes/subscribes on nspanel/<wifi_hostname>/... while panel.name is
    # the user-curated display name — after any rename these differ, so all
    # routing and command topics use this field (falling back to name).

    _SCREENSAVER_MODES = (
        "with_background", "without_background",
        "datetime_with_background", "datetime_without_background",
        "no_screensaver", "global",
    )
    # P306: closed enums for the screensaver style controls. Anything else
    # (stored garbage, a hostile POST) falls back to the safe default.
    _CLOCK_FONTS = ("small", "medium", "large", "xlarge")
    _DATE_FONTS = ("small", "medium", "large")
    _WEIGHTS = ("regular", "bold")
    _ALIGNS = ("left", "center", "right")

    def __post_init__(self) -> None:
        # Migrate legacy stored values (pre-string-enum): int 0/1/2 and
        # anything outside the enum fall back to with_background (the old
        # int was sent as "0", which the display rejected — any valid mode
        # is strictly better). Temperature may be stored as int/str.
        if not isinstance(self.screensaver_mode, str) or self.screensaver_mode not in self._SCREENSAVER_MODES:
            self.screensaver_mode = "with_background"
        try:
            self.temperature_calibration = float(self.temperature_calibration)
        except (ValueError, TypeError):
            self.temperature_calibration = 0.0
        # P306: validate the screensaver style enums + colours. The firmware
        # turns these into display commands, so only closed values may pass.
        import re as _re

        defaults = {
            "clock_font": "large", "clock_weight": "regular",
            "clock_color": "#c8cbce", "clock_align": "center",
            "date_font": "small", "date_weight": "regular",
            "date_color": "#8b93a1", "date_align": "center",
        }
        for name, allowed in (
            ("clock_font", self._CLOCK_FONTS), ("date_font", self._DATE_FONTS),
            ("clock_weight", self._WEIGHTS), ("date_weight", self._WEIGHTS),
            ("clock_align", self._ALIGNS), ("date_align", self._ALIGNS),
        ):
            if getattr(self, name) not in allowed:
                setattr(self, name, defaults[name])
        for name in ("clock_color", "date_color"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                setattr(self, name, defaults[name])
            else:
                setattr(self, name, value.lower())
        for name in (
            "show_ss_outside_temp", "show_ss_room_temp", "show_ss_forecast",
            "show_ss_wind", "show_ss_rain", "show_ss_sunrise_sunset",
        ):
            setattr(self, name, bool(getattr(self, name)))
        for name in ("ss_outside_temp_entity", "ss_room_temp_entity"):
            value = getattr(self, name)
            setattr(self, name, value if isinstance(value, str) else "")
        # P369: the drag layout — closed keys + clamped coords.
        self.ss_layout = normalize_ss_layout(self.ss_layout)

    @property
    def firmware_family(self) -> str:
        """P388 (user: the Dressing panel won't flash): which firmware
        family the panel runs - "nspanel_core" (this project) or
        "nspanel_manager" (the NSPanel Manager protobuf firmware). The
        tell: the version shape - the Core versions are x.y.z with a
        patch <= 99; the NSPanel Manager versions carry a 4-digit patch
        (e.g. 0.3.1102). A foreign family means the Core's JSON OTA
        commands are not in the panel's protocol (its command set is
        protobuf-encoded with no OTA command at all - the firmware
        updates itself by polling its own manager's HTTP endpoints)."""
        v = str(self.version or "").strip()
        if not v or v == "UNKNOWN":
            return "unknown"
        parts = v.split(".")
        if len(parts) != 3:
            return "nspanel_manager"
        # P390: the SPECIAL line (the NSPanel Core Special firmware,
        # versioned 0.99.x OUTSIDE the Core's release train) - its own
        # family: the panel carries the migration build and the app offers
        # the normal Core firmware to complete the migration.
        if parts[0] == "0" and parts[1] == "99":
            return "special"
        try:
            patch = int(parts[2])
        except ValueError:
            return "unknown"
        return "nspanel_core" if patch <= 99 else "nspanel_manager"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PanelConfig":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})




@dataclass
class MessageConfig:
    id: int
    title: str
    message: str
    read: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MessageConfig":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class GlobalSettings:
    manager_address: str = "core"
    manager_port: int = 8000
    # P216: the panel-broker credentials — saved ONCE on the first-run page,
    # pushed to panels by the provisioning flow (the manager can only send
    # what it has).
    panel_broker_host: str = ""
    panel_broker_port: int = 1883
    panel_broker_user: str = ""
    panel_broker_pass: str = ""
    first_run_done: bool = False
    # P311 discovery flow (P215/P216 design): hostnames accepted/declined at
    # DISCOVERY time (the panel has no config row yet). pre_accepted: when
    # the panel registers over MQTT it is accepted automatically. denied:
    # filtered out of discovery results.
    pre_accepted_hostnames: list = field(default_factory=list)
    discovery_denied: list = field(default_factory=list)
    firmware_manifest_url: str = "https://raw.githubusercontent.com/ALeXXBody/NSPanelCore/main/firmware/manifest.json"
    firmware_auto_check_hours: int = 24
    firmware_active_version: str = ""
    nspanel_sessions: dict = field(default_factory=dict)  # P286: the session tokens
    firmware_latest_version: str = ""
    firmware_latest_changes: dict = field(default_factory=dict)
    firmware_last_check: str = ""
    firmware_active_md5s: dict = field(default_factory=dict)
    clock_us_style: bool = False
    date_format: str = "%d/%m"
    color_temp_min: int = 2700
    color_temp_max: int = 6500
    reverse_color_temp: bool = False
    optimistic_mode: bool = False
    use_fahrenheit: bool = False
    weather_update_interval: int = 30
    auto_tft_updates: bool = True
    # Last manually-uploaded display file (exact-file path: the panel
    # downloads precisely these bytes; see SaveTftFileView).
    custom_tft_name: str = ""
    custom_tft_md5: str = ""
    custom_tft_size: int = 0
    custom_tft_uploaded_at: str = ""
    custom_tft_source: str = ""
    # MACs whose register requests are ignored entirely. Panels re-register
    # every 3s, so a hard-deleted row is instantly resurrected otherwise.
    # Delete = remove + remember here; "Allow again" (Denied page) clears it.
    ignored_macs: list = field(default_factory=list)    # Same proof for ESP firmware / data-file uploads (the TFT-only fields
    # used to be clobbered by ANY upload — a firmware upload overwrote the
    # TFT proof with the firmware digest, hiding what panels download).
    custom_fw_name: str = ""
    custom_fw_md5: str = ""
    custom_fw_size: int = 0
    custom_fw_uploaded_at: str = ""
    custom_fw_source: str = ""
    custom_data_name: str = ""
    custom_data_md5: str = ""
    custom_data_size: int = 0
    custom_data_uploaded_at: str = ""
    custom_data_source: str = ""
    screensaver_mode: str = "with_background"
    # P365 (user order): show/hide the clock and the date on the screensaver
    show_ss_clock: bool = True
    show_ss_date: bool = True
    location_latitude: str = ""
    location_longitude: str = ""
    outside_temp_sensor_entity: str = ""
    outside_temp_provider: str = ""
    precipitation_format: str = "mm"
    wind_speed_format: str = "kmh"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GlobalSettings":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class IntegrationConfig:
    """Everything persisted in HA storage."""

    settings: GlobalSettings = field(default_factory=GlobalSettings)
    rooms: list[RoomConfig] = field(default_factory=list)
    lights: list[LightConfig] = field(default_factory=list)
    thermostats: list[ThermostatConfig] = field(default_factory=list)
    relay_groups: list[RelayGroupConfig] = field(default_factory=list)
    pages: list[EntityPageConfig] = field(default_factory=list)
    scenes: list[SceneConfig] = field(default_factory=list)
    panels: list[PanelConfig] = field(default_factory=list)
    messages: list[MessageConfig] = field(default_factory=list)
    next_id: dict[str, int] = field(default_factory=lambda: {"room": 1, "light": 1, "thermostat": 1, "relay_group": 1, "page": 1, "scene": 1, "panel": 1, "message": 1})

    def next_id_for(self, kind: str) -> int:
        value = self.next_id.get(kind, 1)
        self.next_id[kind] = value + 1
        return value

    def to_dict(self) -> dict[str, Any]:
        return {
            "settings": asdict(self.settings),
            "rooms": [asdict(r) for r in self.rooms],
            "lights": [l.to_dict() for l in self.lights],
            "thermostats": [t.to_dict() for t in self.thermostats],
            "relay_groups": [r.to_dict() for r in self.relay_groups],
            "pages": [asdict(p) for p in self.pages],
            "scenes": [asdict(s) for s in self.scenes],
            "panels": [asdict(p) for p in self.panels],
            "messages": [asdict(m) for m in self.messages],
            "next_id": self.next_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IntegrationConfig":
        cfg = cls()
        if not data:
            return cfg
        settings = data.get("settings", {})
        cfg.settings = GlobalSettings(**{k: v for k, v in settings.items() if k in GlobalSettings.__dataclass_fields__})
        # P361 (audit MEDIUM): the from_dict filters are the contract — a
        # stored row carrying a field a newer model removed must UPGRADE,
        # not TypeError the whole integration down.
        cfg.rooms = [RoomConfig.from_dict(r) for r in data.get("rooms", [])]
        cfg.lights = [LightConfig.from_dict(l) for l in data.get("lights", [])]
        cfg.thermostats = [ThermostatConfig.from_dict(t) for t in data.get("thermostats", [])]
        cfg.relay_groups = [RelayGroupConfig.from_dict(r) for r in data.get("relay_groups", [])]
        cfg.pages = [EntityPageConfig.from_dict(p) for p in data.get("pages", [])]
        cfg.scenes = [SceneConfig.from_dict(s) for s in data.get("scenes", [])]
        cfg.panels = [PanelConfig.from_dict(p) for p in data.get("panels", [])]
        cfg.messages = [MessageConfig.from_dict(m) for m in data.get("messages", [])]
        cfg.next_id = data.get("next_id", cfg.next_id)
        return cfg
