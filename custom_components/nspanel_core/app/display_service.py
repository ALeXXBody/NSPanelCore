"""NSPanel Core — the display engine integration (P505).

The compile-and-send flow, the per-panel TFT serving, the state
mirroring (the HA entities -> the dash statements), and the touch
routing (the panel presses -> the entity services).

The wire contract (the panels' own protocol, unchanged):
  {"command": "dash", "payload": "page <name>" | "<obj>.<attr>=<value>"}
  {"command": "dash_map", "pages": [7, 8, ...]}
  {"command": "tft_update"}  -> the panel pulls ITS tft over HTTP
  the touch: nspanel/<hostname>/touch {"page":N,"component":N,"event":0}
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile

from homeassistant.core import callback
from homeassistant.helpers.event import async_track_state_change_event

from . import display
from ..const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# the widgets that carry the on/off state as .val
_TOGGLE_WIDGETS = ("light", "switch")


async def _publish_relay(hass, host: str, relay_no: int, state: str) -> None:
    """P507: the physical relay command — the firmware's own wire topic."""
    from homeassistant.components import mqtt
    await mqtt.async_publish(hass, f"nspanel/{host}/r{relay_no}_cmd", state, 0, False)


def _cmd_topic(panel) -> str:
    """The panel subscribes to nspanel/<hostname VERBATIM>/command — the
    display name NEVER goes in the topic (the spaces/handling differ); the
    hostname, else the MAC (the safe wire identity)."""
    hostname = panel.hostname or panel.mac
    return f"nspanel/{hostname}/command"


class DisplayService:
    """The compile-and-send, the mirroring, the touch routing."""

    def __init__(self, hass, app_obj) -> None:
        self.hass = hass
        self.app = app_obj
        self.maps: dict[str, dict] = {}
        self.page_ids: dict[str, list[int]] = {}
        self.delivered: dict[str, dict] = {}
        self._unsub_state = None

    # -- the compile + the send ------------------------------------------

    async def async_send_to_panel(self, mac: str) -> dict:
        """The Studio's Send: the design -> the generation -> the compile ->
        the per-panel TFT -> the tft_update command. The explicit action."""
        panel = self.app.config.panel_by_mac(mac)
        if panel is None:
            return {"ok": False, "error": "no such panel"}
        design = self.app.designs.get(mac)
        if not design or not design.get("pages"):
            return {"ok": False, "error": "no design saved for this panel"}

        kit = display.kit_dir(self.hass)
        if not os.path.isdir(kit):
            return {"ok": False, "error": "the panel engine is not installed "
                                          "(update it from the Updates page)"}

        # the photos: the design pages' photo names -> the uploaded files
        photos_dir = os.path.join(self.hass.config.path(""),
                                  "nspanel_core_photos")
        photos = {}
        for page in design.get("pages", []):
            photo = str(page.get("photo", "") or "")
            if photo:
                src = os.path.join(photos_dir, photo + ".jpg")
                if os.path.isfile(src):
                    photos[photo] = src

        with tempfile.TemporaryDirectory(prefix="nspgen") as tmp:
            project = os.path.join(tmp, "project")
            page_names = display.generate_project(design, photos, kit, project)
            out_tft = os.path.join(display.dashboards_dir(self.hass),
                                   f"{mac}.tft")
            await self.hass.async_add_executor_job(
                display.compile_project, self.hass, project, out_tft)

        # the map: the delivered design + the component addressing
        self.maps[mac] = display.build_component_map(
            os.path.join(tempfile.gettempdir(), "nspgen"),
            page_names) if False else self._build_map_from_design(design, page_names)
        self.page_ids[mac] = [m["page_id"] for m in self.maps[mac].values()]
        self.delivered[mac] = design

        # the touch routing against the DELIVERED design
        self._start_state_listener()

        # the dash page map + the tft_update: the panel pulls ITS tft
        import json as _json
        await self._publish_cmd(
            panel, _json.dumps({"command": "dash_map",
                                "pages": self.page_ids[mac]}))
        await self._publish_cmd(panel, _json.dumps({"command": "tft_update"}))
        _LOGGER.info("The dashboard sent to %s: %s pages, the tft_update "
                     "published", panel.name, len(page_names))
        return {"ok": True, "pages": len(page_names)}

    def _build_map_from_design(self, design: dict, page_names: list[str]) -> dict:
        """The map from the GENERATOR's contract: the page i -> the page id
        (the kit pages + i), the tile i -> the component index (the
        generator's layout: the bg is 0, then the tile components in
        order: the button + the label pair per non-toggle tile)."""
        the_map = {}
        for i, name in enumerate(page_names):
            page = design["pages"][i]
            comps = 1  # the bg
            tile_components = {}
            for ti, tile in enumerate(page.get("tiles", [])[:display.TILES_PER_PAGE]):
                kind = str(tile.get("kind", "light"))
                if kind in ("light", "switch"):
                    tile_components[f"b{ti + 1}"] = comps
                    comps += 1
                else:
                    # the hotspot + the label text: the touch = the hotspot
                    tile_components[f"b{ti + 1}"] = comps
                    comps += 2
            comps += 1  # the back hotspot
            the_map[name] = {"page_id": 7 + i, "components": [],
                             "tile_components": tile_components}
        return the_map

    async def _publish_cmd(self, panel, payload: str) -> None:
        from .mqtt import async_send_raw
        await async_send_raw(self.hass, _cmd_topic(panel), payload)

    # -- the state mirroring: the HA entities -> the dash statements ------

    def _start_state_listener(self) -> None:
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        entities = set()
        self._relay_map = {}  # entity_id -> [(mac, relay_no), ...]
        for p in self.app.config.panels:
            if not p.accepted:
                continue
            for n, key in ((1, "r1_entity"), (2, "r2_entity")):
                ent = getattr(p, key, "")
                if ent:
                    entities.add(ent)
                    self._relay_map.setdefault(ent, []).append((p.mac, n))
        for d in self.delivered.values():
            for page in d.get("pages", []):
                for tile in page.get("tiles", []):
                    if tile.get("kind") != "scene":
                        entities.add(tile.get("entity_id"))
        entities.discard(None)
        if not entities:
            return

        @callback
        def _on_state(event):
            entity_id = event.data["entity_id"]
            new_state = event.data.get("new_state")
            if new_state is None:
                return
            # P507: the relay bindings first — the HA entity drives the
            # panel's physical relay (the explicit binding, never hidden)
            for mac, relay_no in self._relay_map.get(entity_id, []):
                panel = self.app.config.panel_by_mac(mac)
                if panel is None or not panel.online:
                    continue
                # the relay command on its OWN wire: nspanel/<host>/r{N}_cmd
                host = panel.hostname or panel.mac
                self.hass.async_create_task(_publish_relay(
                    self.hass, host, relay_no,
                    "1" if new_state.state == "on" else "0"))
            for mac, design in self.delivered.items():
                panel = self.app.config.panel_by_mac(mac)
                if panel is None or not panel.online:
                    continue
                for page in design.get("pages", []):
                    for ti, tile in enumerate(page.get("tiles", [])):
                        if tile.get("entity_id") != entity_id:
                            continue
                        stmt = self._item_statement(tile, new_state)
                        if stmt:
                            self.hass.async_create_task(
                                self._publish_cmd(panel, json.dumps(
                                    {"command": "dash", "payload": stmt})))

        from homeassistant.helpers.event import async_track_state_change_event
        self._unsub_state = async_track_state_change_event(
            self.hass, list(entities), _on_state)

    def _item_statement(self, tile: dict, state) -> str | None:
        """The HA state -> the dash statement for the tile (the same wire
        format the old app's mirroring used: the b{i}.val / the t{i}.txt)."""
        i = None
        page = None
        for pg in self.delivered.get(self._mirror_mac(), {}).get("pages", []):
            pass
        # the tile index: find the page containing the tile
        for mac, design in self.delivered.items():
            for pg in design.get("pages", []):
                for ti, tl in enumerate(pg.get("tiles", [])):
                    if tl is tile:
                        i = ti + 1
                        break
        if i is None:
            return None
        obj = f"b{i}"
        kind = tile.get("kind")
        st = (state.state or "").lower()
        if kind in _TOGGLE_WIDGETS:
            if st in ("on", "off"):
                return f"{obj}.val={1 if st == 'on' else 0}"
            return None
        if kind == "climate":
            temp = state.attributes.get("current_temperature")
            if temp is not None:
                return f'{obj}.txt="{float(temp):.1f}"'
            return None
        if kind == "sensor":
            value = str(state.state)
            if value in ("unknown", "unavailable", "none"):
                return None
            unit = state.attributes.get("unit_of_measurement") or ""
            return f'{obj}.txt="{(value + unit)[:32]}"'
        return None

    def _mirror_mac(self) -> str:
        return ""

    async def refresh_listeners(self) -> None:
        """P507: re-registered after the relay/button bindings change."""
        self._start_state_listener()

    # -- the touch routing: the panel presses -> the entity services ------

    @callback
    def on_touch(self, mac: str, page_id: int, component: int, event: int) -> None:
        """The touch release (event 0) -> the tile -> the entity service."""
        if event != 0:
            return
        panel = self.app.config.panel_by_mac(mac)
        if panel is None:
            return
        design = self.delivered.get(mac)
        the_map = self.maps.get(mac)
        if design is None or not the_map:
            return
        # the page: the id -> the design page
        for i, m in the_map.items():
            if m["page_id"] != page_id:
                continue
            page = design["pages"][int(i.split("_")[1]) - 1]
            # the component -> the tile
            for ti, tile in enumerate(page.get("tiles", [])):
                key = f"b{ti + 1}"
                if m["tile_components"].get(key) != component:
                    continue
                kind = tile.get("kind")
                entity_id = tile.get("entity_id")
                domain = entity_id.split(".")[0]
                if domain in ("light", "switch", "fan"):
                    # P511: the press = TOGGLE (the 0.4.4 semantics — the
                    # state-read-then-set raced the rapid presses)
                    self.hass.async_create_task(self.hass.services.async_call(
                        domain, "toggle", {"entity_id": entity_id}, blocking=False))
                    return
                if domain in ("scene", "script"):
                    self.hass.async_create_task(self.hass.services.async_call(
                        domain, "turn_on", {"entity_id": entity_id},
                        blocking=False))
                    return
                if domain == "input_button":
                    self.hass.async_create_task(self.hass.services.async_call(
                        domain, "press", {"entity_id": entity_id},
                        blocking=False))
                    return
                if domain == "cover":
                    state = self.hass.states.get(entity_id)
                    service = "close_cover" if state and state.state == "open" else "open_cover"
                    self.hass.async_create_task(self.hass.services.async_call(
                        domain, service, {"entity_id": entity_id}, blocking=False))
                    return
            return
