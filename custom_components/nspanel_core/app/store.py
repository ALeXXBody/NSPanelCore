"""NSPanel Core — the store: the panels, the rooms, the settings.

Migrated once from the old app's store (.storage/nspanel_core_config).
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field, asdict
from typing import Any

from homeassistant.helpers.storage import Store

from ..const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
OLD_STORAGE_KEY = "nspanel_core_config"
STORAGE_KEY = "nspanel_core_app_config"


import re

_ENTITY_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")


@dataclass
class Panel:
    """A known panel. N2: it is never flashed on its own initiative."""

    mac: str
    name: str
    hostname: str = ""
    ip: str = ""
    family: str = "nspanel_core"  # nspanel_core | nspanel_manager | special | esphome | tasmota
    version: str = ""
    fw_md5: str = ""
    tft_md5: str = ""
    accepted: bool = False
    denied: bool = False
    online: bool = False
    auto_update: bool = False  # N2: explicit updates only
    room_id: int = 0
    model: str = ""                 # eu | us — the auto-detect from the panel's own TFT pull
    # P513: the relay presentation, exactly the 0.4.4 "register relay as"
    # setting (the verified manager source: switch.py + light.py platforms)
    relay1_is_light: bool = False
    relay2_is_light: bool = False
    # P501: the display settings (the useful 0.4.4 functions, the new logic:
    # the validated enums, saved explicitly, no hidden writes)
    screensaver_mode: str = "clock"  # clock | photo | blank
    screen_dim: int = 20             # 5..100
    dim_after_min: int = 15          # 1..120
    temp_unit: str = "c"
    room_sensor_entity: str = ""    # P606b: the room temp source (the HA
                                    # sensor; empty = the panel's NTC probe)             # c | f
    show_weather: bool = True
    # P507: the physical hardware bindings (the relays + the buttons) and
    # the screensaver detail — the validated, explicit-only settings
    r1_entity: str = ""              # the HA entity the relay 1 follows
    r2_entity: str = ""
    button1_mode: str = "follow"     # follow | detached
    button2_mode: str = "follow"
    button1_entity: str = ""         # the entity the DETACHED button toggles
    button2_entity: str = ""
    # P551: the relay's forced position for the DETACHED buttons — the
    # button never touches the relay, the position holds (the boot too).
    # P552: binary — a relay has two positions, the default is OFF
    relay1_pos: str = "off"          # on | off
    relay2_pos: str = "off"
    ss_timeout: int = 15             # the screensaver activation, seconds; 0 = never
    # P508: the REAL screensaver editor (the 0.4.4 function set, the wire
    # contract from screensaver_parse.cpp): the clock/date styles
    clock_color: str = "#c8cbce"
    clock_size: str = "large"        # small | medium | large | xlarge
    clock_12h: bool = False          # P600: the 12H/24H switch (the AM/PM shows only on 12H)
    clock_bold: bool = False
    clock_hidden: bool = False
    date_color: str = "#8b93a1"
    date_size: str = "medium"        # small | medium | large
    date_bold: bool = False
    date_hidden: bool = False
    outside_override: str = ""       # the sanitized text, <= 24 chars
    room_override: str = ""
    ss_outside_temp: bool = True
    ss_room_temp: bool = True
    ss_forecast: bool = False
    ss_wind: bool = False
    ss_rain: bool = False
    ss_sunrise_sunset: bool = False

    _SS_MODES = ("clock", "photo", "blank")
    _BUTTON_MODES = ("follow", "detached")

    def apply_fields(self, fields: dict[str, Any]) -> list[str]:
        """P501: apply the user's explicit settings — the validated enums,
        the bounded numbers. Returns the applied field names. N2: this is
        the ONLY way the panel's settings change (the explicit action)."""
        applied = []
        for key, val in fields.items():
            if key == "name" and isinstance(val, str) and val.strip():
                self.name = val.strip()[:64]
                applied.append(key)
            elif key == "room_id" and isinstance(val, int):
                self.room_id = val
                applied.append(key)
            elif key == "auto_update" and isinstance(val, bool):
                self.auto_update = val
                applied.append(key)
            elif key == "screensaver_mode" and val in self._SS_MODES:
                self.screensaver_mode = val
                applied.append(key)
            elif key == "screen_dim" and isinstance(val, int) and 5 <= val <= 100:
                self.screen_dim = val
                applied.append(key)
            elif key == "dim_after_min" and isinstance(val, int) and 1 <= val <= 120:
                self.dim_after_min = val
                applied.append(key)
            elif key == "temp_unit" and val in ("c", "f"):
                self.temp_unit = val
                applied.append(key)
            elif key == "show_weather" and isinstance(val, bool):
                self.show_weather = val
                applied.append(key)
            elif key in ("relay1_is_light", "relay2_is_light") and isinstance(val, bool):
                setattr(self, key, val)
                applied.append(key)
            elif key == "model" and val in ("eu", "us", ""):
                self.model = val
                applied.append(key)
            elif key == "room_sensor_entity" and isinstance(val, str) \
                    and (val == "" or _ENTITY_RE.match(val)):
                self.room_sensor_entity = val  # P606b: the room temp source
                applied.append(key)
            elif key in ("r1_entity", "r2_entity", "button1_entity", "button2_entity") \
                    and isinstance(val, str) and (val == "" or _ENTITY_RE.match(val)):
                setattr(self, key, val)
                applied.append(key)
            elif key in ("button1_mode", "button2_mode") and val in self._BUTTON_MODES:
                self.__setattr__(key, val)
                applied.append(key)
            elif key in ("relay1_pos", "relay2_pos") and val in ("on", "off"):
                self.__setattr__(key, val)
                applied.append(key)
            elif key == "ss_timeout" and isinstance(val, int) and (val == 0 or 5 <= val <= 3600):
                self.ss_timeout = val
                applied.append(key)
            elif key.startswith("ss_") and key != "ss_timeout" and isinstance(val, bool):
                setattr(self, key, val)
                applied.append(key)
            elif key == "clock_color" and isinstance(val, str) and _HEX_RE.match(val):
                self.clock_color = val
                applied.append(key)
            elif key == "date_color" and isinstance(val, str) and _HEX_RE.match(val):
                self.date_color = val
                applied.append(key)
            elif key == "clock_12h" and isinstance(val, bool):
                self.clock_12h = val
                applied.append(key)  # P603b: the missing append gated the
                # store save AND the republish hooks — the toggle was lost
                # at restart and the panel never received the flag
            elif key == "clock_size" and val in ("small", "medium", "large", "xlarge"):
                self.clock_size = val
                applied.append(key)
            elif key == "date_size" and val in ("small", "medium", "large"):
                self.date_size = val
                applied.append(key)
            elif key in ("clock_bold", "date_bold", "clock_hidden", "date_hidden") and isinstance(val, bool):
                setattr(self, key, val)
                applied.append(key)
            elif key in ("outside_override", "room_override") and isinstance(val, str) and len(val) <= 24:
                setattr(self, key, val.strip())
                applied.append(key)
        return applied

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Panel":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class Room:
    id: int
    name: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AppConfig:
    panels: list[Panel] = field(default_factory=list)
    rooms: list[Room] = field(default_factory=list)
    next_id: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "panels": [p.to_dict() for p in self.panels],
            "rooms": [r.to_dict() for r in self.rooms],
            "next_id": self.next_id,
        }

    def panel_by_mac(self, mac: str) -> Panel | None:
        mac = (mac or "").lower()
        return next((p for p in self.panels if p.mac == mac), None)

    def accepted_panels(self) -> list[Panel]:
        return [p for p in self.panels if p.accepted and not p.denied]

    def is_accepted_identity(self, node: str) -> bool:
        """N1: an accepted panel NEVER re-appears in the discovery."""
        node_l = (node or "").strip().lower()
        if not node_l:
            return False
        for p in self.panels:
            if not p.accepted:
                continue
            for cand in (p.hostname, p.name, p.mac):
                if cand and cand.strip().lower() == node_l:
                    return True
        return False


class AppStore:
    """The config store + the one-time migration from the old app."""

    def __init__(self, hass, config) -> None:
        self.hass = hass
        self.config = config
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY)

    async def async_load(self) -> None:
        raw = await self._store.async_load()
        if raw:
            # P560: the 0.4.4 file carries the panels under "data" (the HA
            # Store's wrap) — the old wrapped format migrates IN PLACE.
            # The old check read raw.get("panels") directly: an empty
            # config, the migration skipped, the 0.4.4 users' panels gone.
            data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
            if isinstance(data.get("panels"), list) and not isinstance(raw.get("panels"), list):
                await self._migrate_from_dict(data)
                return
            self.config.panels = [Panel.from_dict(x) for x in raw.get("panels", [])]
            self.config.rooms = [Room(**x) for x in raw.get("rooms", [])]
            self.config.next_id = int(raw.get("next_id", 1))
            return
        await self._migrate_from_old_app()

    async def _migrate_from_old_app(self) -> None:
        """One-time import: the old app's panels/rooms (accepted state kept;
        auto_update is NOT imported — N2, explicit updates only)."""
        old_raw = await Store(self.hass, 1, OLD_STORAGE_KEY).async_load()
        if not old_raw:
            return
        await self._migrate_from_dict(old_raw.get("data", old_raw))

    async def _migrate_from_dict(self, data: dict) -> None:
        """P560: the migration from either source — the old store file or
        the 0.4.4 file's wrapped "data" block read in async_load."""
        old_panels = data.get("panels", [])
        for op in old_panels:
            self.config.panels.append(Panel(
                mac=str(op.get("mac", "")).lower(),
                name=str(op.get("name", "")),
                hostname=str(op.get("wifi_hostname", "")),
                ip=str(op.get("ip_address", "")),
                family="nspanel_core",
                version=str(op.get("version", "")),
                fw_md5=str(op.get("firmware_md5", "")),
                tft_md5=str(op.get("tft_md5", "")),
                accepted=bool(op.get("accepted", False)),
                denied=bool(op.get("denied", False)),
                room_id=int(op.get("room_id", 0) or 0),
            ))
        for orr in data.get("rooms", []):
            self.config.rooms.append(Room(id=int(orr.get("id", 0)),
                                          name=str(orr.get("name", ""))))
        used = [r.id for r in self.config.rooms]
        # P560: the rewrite's Panel has NO numeric id (the mac is the
        # identity) — the old-manager panels carried one and this computed
        # [p.id ...] and CRASHED, killing async_start: a 0.4.4 user's app
        # was dead on arrival, nothing registered
        self.config.next_id = (max(used) + 1) if used else 1
        await self.async_save()
        _LOGGER.info("Migrated %s panels and %s rooms from the old app",
                     len(old_panels), len(data.get("rooms", [])))

    async def async_save(self) -> None:
        await self._store.async_save(self.config.to_dict())
