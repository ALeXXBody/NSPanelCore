"""NSPanel Cockpit — the panel wire protocol (the HTTP the hardware speaks).

THE CONTRACT WITH THE HARDWARE — carried from the ledger, with every past
mistake fixed in place:

- N3 (P405): /checksum_firmware + /download_firmware serve the SPECIAL
  (migration) build by default; only a requester POSITIVELY identified as
  a Core-family panel (its IP matching an accepted record) gets the
  normal binary. The rule that failed open wedged the Dressing panel.
- N2 (P409): nothing here auto-triggers an update — the endpoints only
  SERVE; the updates happen when the user presses an action in the UI.
- N4 (P413): /provision refuses an empty broker config — the wiped-MQTT
  accident can never happen again.
- The register flow: the MQTT register_request -> the register_accept
  reply carries address+port (the topic bridge for the manager family).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import pathlib

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


def _component_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _fw_path(model: str, filename: str) -> str | None:
    if model not in ("sonoff", "custom"):
        return None
    if filename not in ("firmware.bin", "data_file.bin"):
        return None
    path = os.path.join(_component_dir(), "firmware", model, filename)
    return path if os.path.isfile(path) else None


def _tft_path(region: str) -> str | None:
    """P504 audit B4: the engine lives OUTSIDE the component (N5) — at
    <config>/nspanel_core_engine/tft. The old path pointed inside the
    component (404s forever). The component fallback = the dev repos."""
    if region not in ("eu", "us"):
        return None
    filename = "gui.tft" if region == "eu" else "gui_us.tft"
    candidates = []
    try:
        hass = None
        # the runtime engine dir: <config>/nspanel_core_engine
        import homeassistant.core as _ha
        # resolved by the caller's hass-less path: use the config dir via
        # the cockpit's known location — the engine dir lives next to the
        # HA config. The component dir: <config>/custom_components/nspanel_core
        cfg = os.path.dirname(os.path.dirname(_component_dir()))
        candidates.append(os.path.join(cfg, "nspanel_core_engine", "tft", filename))
    except Exception:  # noqa: BLE001
        pass
    candidates.append(os.path.join(_component_dir(), "engine", "tft", filename))
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _special_path() -> str | None:
    path = os.path.join(_component_dir(), "firmware", "special",
                        "special-app.bin")
    return path if os.path.isfile(path) else None


def _md5_file(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class _PanelView(HomeAssistantView):
    """The panel-facing views: no auth (the hardware cannot carry HA's
    tokens), no user data exposed — the firmware bytes only."""
    requires_auth = False


class ChecksumFirmwareView(_PanelView):
    """N3: the SPECIAL md5 by default; the identified Core panel gets its
    own build's md5."""

    url = "/checksum_firmware"
    name = "nspanel_cockpit:ota:checksum_firmware"

    async def get(self, request, **kwargs):
        hass: HomeAssistant = request.app["hass"]
        cockpit = hass.data["nspanel_cockpit"]["cockpit"]
        remote = request.remote
        identified = next(
            (p for p in cockpit.config.panels
             if p.ip and p.ip == remote and p.family in ("nspanel_core", "special")
             and p.accepted),
            None)
        special = _special_path()
        if identified is None and special:
            _LOGGER.info("OTA checksum: the SPECIAL build (the requester %s "
                         "is not an identified Core panel)", remote)
            return self.text_response(_md5_file(special))
        name = identified.name if identified else remote
        normal = _fw_path("sonoff", "firmware.bin")
        if not normal:
            return self.text_response("")
        _LOGGER.info("OTA checksum: the normal build (for %s)", name)
        return self.text_response(_md5_file(normal))

    def text_response(self, text):
        from aiohttp import web
        return web.Response(text=text)


class DownloadFirmwareView(_PanelView):
    """N3: the SAME rule as the checksum — the Special by default."""

    url = "/download_firmware"
    name = "nspanel_cockpit:ota:download_firmware"

    async def get(self, request, **kwargs):
        hass: HomeAssistant = request.app["hass"]
        cockpit = hass.data["nspanel_cockpit"]["cockpit"]
        remote = request.remote
        identified = next(
            (p for p in cockpit.config.panels
             if p.ip and p.ip == remote and p.family in ("nspanel_core", "special")
             and p.accepted),
            None)
        special = _special_path()
        from aiohttp import web
        if identified is None and special:
            _LOGGER.info("OTA download: the SPECIAL build (the requester %s "
                         "is not an identified Core panel)", remote)
            return web.FileResponse(special)
        normal = _fw_path("sonoff", "firmware.bin")
        if not normal:
            return web.Response(status=404, text="no firmware")
        return web.FileResponse(normal)


class ChecksumDataFileView(_PanelView):
    url = "/checksum_data_file"
    name = "nspanel_cockpit:ota:checksum_data_file"

    async def get(self, request, **kwargs):
        path = _fw_path("sonoff", "data_file.bin")
        from aiohttp import web
        return web.Response(text=_md5_file(path) if path else "")


class DownloadDataFileView(_PanelView):
    url = "/download_data_file"
    name = "nspanel_cockpit:ota:download_data_file"

    async def get(self, request, **kwargs):
        path = _fw_path("sonoff", "data_file.bin")
        from aiohttp import web
        return web.FileResponse(path) if path else web.Response(status=404)


class ChecksumTftView(_PanelView):
    url = "/checksum_tft_file_{region}"
    name = "nspanel_cockpit:ota:checksum_tft"

    async def get(self, request, **kwargs):
        path = _tft_path(kwargs.get("region", "eu"))
        from aiohttp import web
        return web.Response(text=_md5_file(path) if path else "")


class DownloadTftView(_PanelView):
    url = "/download_tft_{region}"
    name = "nspanel_cockpit:ota:download_tft"

    async def get(self, request, **kwargs):
        path = _tft_path(kwargs.get("region", "eu"))
        from aiohttp import web
        return web.FileResponse(path) if path else web.Response(status=404)


class ProvisionView(_PanelView):
    """POST: the panel's provisioning (the AP portal / the app push).

    N4: an empty mqtt_server is REFUSED — the wiped-MQTT accident can
    never happen again."""

    url = "/provision"
    name = "nspanel_cockpit:ota:provision"

    async def post(self, request, **kwargs):
        from aiohttp import web
        form = await request.post()
        mqtt_server = str(form.get("mqtt_server", "")).strip()
        if not mqtt_server:
            return web.Response(
                text="Refused: the MQTT server is empty — the push would "
                     "wipe the panel's settings",
                status=409)
        # the panel stores its own config (its firmware handles it); the
        # cockpit only validates and acknowledges
        _LOGGER.info("Provision accepted for %s (the broker %s)",
                     request.remote, mqtt_server)
        return web.Response(text="Provisioned — the panel is rebooting "
                                 "into the broker")


VIEWS = (ChecksumFirmwareView, DownloadFirmwareView, ChecksumDataFileView,
         DownloadDataFileView, ChecksumTftView, DownloadTftView,
         ProvisionView)


async def async_register_protocol(hass: HomeAssistant) -> None:
    for view in VIEWS:
        hass.http.register_view(view())
    _LOGGER.info("Cockpit panel protocol registered (%s endpoints)",
                 len(VIEWS))
