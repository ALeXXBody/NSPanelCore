"""NSPanel Core — the panel wire protocol (the HTTP the hardware speaks).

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

from . import display as display_mod

_LOGGER = logging.getLogger(__name__)


def _component_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# P599: THE EVERGREEN PROXY — the app's firmware endpoints serve the REPO'S
# current firmware (fetched fresh, cache-busted), not the app's bundled copy:
# the app's version never gates the panel firmware's version. The bundled
# copy stays only for the 0.4.4 migration panels (the special line).
_EVG_MANIFEST = ("https://raw.githubusercontent.com/ALeXXBody/NSPanelCore/"
                 "main/firmware/manifest.json")


def _evg_manifest() -> dict | None:
    """The evergreen manifest, fetched fresh (the cache-busted URL)."""
    import time as _t
    import urllib.request
    try:
        with urllib.request.urlopen(
                f"{_EVG_MANIFEST}?v={int(_t.time())}", timeout=20) as resp:
            return json.loads(resp.read().decode())
    except Exception:
        return None


def _evg_field(manifest: dict, key: str, field: str) -> str | None:
    """The manifest's files[key][field] ('url'/'md5')."""
    try:
        return str(manifest["files"][key][field])
    except Exception:
        return None


def _fw_path(model: str, filename: str) -> str | None:
    if model not in ("sonoff", "custom"):
        return None
    if filename not in ("firmware.bin", "data_file.bin"):
        return None
    path = os.path.join(_component_dir(), "firmware", model, filename)
    return path if os.path.isfile(path) else None


def _tft_path(region: str, hass=None) -> str | None:
    """P504 audit B4: the engine lives OUTSIDE the component (N5) — at
    <config>/nspanel_core_engine/tft. The old path pointed inside the
    component (404s forever). The component fallback = the dev repos."""
    if region not in ("eu", "us"):
        return None
    filename = "gui.tft" if region == "eu" else "gui_us.tft"
    candidates = []
    if hass is not None:
        candidates.append(os.path.join(hass.config.config_dir,
                                       "nspanel_core_engine", "tft", filename))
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
    name = "nspanel_core:ota:checksum_firmware"

    async def get(self, request, **kwargs):
        hass: HomeAssistant = request.app["hass"]
        app = hass.data["nspanel_core"]["app"]
        remote = request.remote
        identified = next(
            (p for p in app.config.panels
             if p.ip and p.ip == remote and p.family in ("nspanel_core", "special")
             and p.accepted),
            None)
        special = _special_path()
        if identified is None and special:
            _LOGGER.info("OTA checksum: the SPECIAL build (the requester %s "
                         "is not an identified Core panel)", remote)
            return self.text_response(_md5_file(special))
        name = identified.name if identified else remote
        # P599: the evergreen first — the repo's current firmware, fresh
        # P617: the offload — EVERY panel hits this view at EVERY boot; the
        # blocking urlopen(timeout=20) froze HA's whole event loop when
        # GitHub was slow or the LAN was offline (the sibling
        # DownloadFirmwareView already offloads — this one was left behind)
        evg = await hass.async_add_executor_job(_evg_manifest)
        if evg:
            md5s = _evg_field(evg, "firmware/sonoff/firmware.bin", "md5")
            if md5s:
                _LOGGER.info("OTA checksum: the evergreen build (for %s)", name)
                return self.text_response(md5s)
        normal = _fw_path("sonoff", "firmware.bin")
        if not normal:
            return self.text_response("")
        _LOGGER.info("OTA checksum: the bundled build (for %s)", name)
        return self.text_response(_md5_file(normal))

    def text_response(self, text):
        from aiohttp import web
        return web.Response(text=text)


class DownloadFirmwareView(_PanelView):
    """N3: the SAME rule as the checksum — the Special by default."""

    url = "/download_firmware"
    name = "nspanel_core:ota:download_firmware"

    async def get(self, request, **kwargs):
        hass: HomeAssistant = request.app["hass"]
        app = hass.data["nspanel_core"]["app"]
        remote = request.remote
        identified = next(
            (p for p in app.config.panels
             if p.ip and p.ip == remote and p.family in ("nspanel_core", "special")
             and p.accepted),
            None)
        special = _special_path()
        from aiohttp import web
        if identified is None and special:
            _LOGGER.info("OTA download: the SPECIAL build (the requester %s "
                         "is not an identified Core panel)", remote)
            return web.FileResponse(special)
        # P599: the evergreen first — stream the repo's current bin
        evg = await hass.async_add_executor_job(_evg_manifest)
        if evg:
            bin_url = _evg_field(evg, "firmware/sonoff/firmware.bin", "url")
            if bin_url:
                _LOGGER.info("OTA download: the evergreen build (for %s)", name
                             if (name := identified.name if identified else remote) else remote)
                try:
                    import aiohttp as _aio
                    import time as _t
                    timeout = _aio.ClientTimeout(total=600)
                    async with _aio.ClientSession(timeout=timeout) as session:
                        async with session.get(
                                f"{bin_url}?v={int(_t.time())}") as upstream:
                            if upstream.status != 200:
                                return web.Response(status=502, text="the evergreen fetch failed")
                            body = await upstream.read()
                        return web.Response(body=body,
                                            content_type="application/octet-stream")
                except Exception:
                    _LOGGER.exception("the evergreen download failed — the bundled fallback")
        normal = _fw_path("sonoff", "firmware.bin")
        if not normal:
            return web.Response(status=404, text="no firmware")
        return web.FileResponse(normal)


class ChecksumDataFileView(_PanelView):
    url = "/checksum_data_file"
    name = "nspanel_core:ota:checksum_data_file"

    async def get(self, request, **kwargs):
        path = _fw_path("sonoff", "data_file.bin")
        from aiohttp import web
        return web.Response(text=_md5_file(path) if path else "")


class DownloadDataFileView(_PanelView):
    url = "/download_data_file"
    name = "nspanel_core:ota:download_data_file"

    async def get(self, request, **kwargs):
        path = _fw_path("sonoff", "data_file.bin")
        from aiohttp import web
        return web.FileResponse(path) if path else web.Response(status=404)


def _identified_panel(request, hass, kwargs=None):
    """P511: the panel identification — the ?panel= query param (the
    firmware requests /download_tft_eu?panel=<hostname> — the param lives
    in the QUERY, which aiohttp does NOT merge into the route kwargs: the
    earlier kwargs-only read silently never matched and the panels got
    the STOCK tft), then the route kwargs, then the requester's IP."""
    app_from_hass = request.app["hass"].data["nspanel_core"]["app"]
    ident = None
    if kwargs and kwargs.get("panel"):
        ident = kwargs["panel"]
    if not ident:
        try:
            ident = request.query.get("panel")
        except Exception:
            ident = None
    if ident:
        panel = app_from_hass.config.panel_by_mac(ident)
        if panel:
            return panel
        for q in app_from_hass.config.panels:
            if q.accepted and q.hostname and q.hostname.lower() == str(ident).lower():
                return q
    remote = request.remote
    for q in app_from_hass.config.panels:
        if q.accepted and q.ip and q.ip == remote:
            return q
    return None


class ChecksumTftView(_PanelView):
    """P505: the per-panel TFT — the identified panel with a compiled
    design gets ITS dashboard TFT; the others get the stock kit's."""
    url = "/checksum_tft_file_{region}"
    name = "nspanel_core:ota:checksum_tft"

    async def get(self, request, **kwargs):
        from aiohttp import web
        app = request.app["hass"].data["nspanel_core"]["app"]
        panel = _identified_panel(request, request.app["hass"], kwargs)
        if panel:
            own = os.path.join(display_mod.dashboards_dir(
                request.app["hass"]), f"{panel.mac}.tft")
            if os.path.isfile(own):
                return web.Response(text=_md5_file(own))
        path = _tft_path(kwargs.get("region", "eu"),
                         request.app["hass"])
        return web.Response(text=_md5_file(path) if path else "")


class DownloadTftView(_PanelView):
    url = "/download_tft_{region}"
    name = "nspanel_core:ota:download_tft"

    async def get(self, request, **kwargs):
        from aiohttp import web
        app = request.app["hass"].data["nspanel_core"]["app"]
        panel = _identified_panel(request, request.app["hass"], kwargs)
        region = kwargs.get("region", "eu")
        if panel:
            # P511: the panel DECLARES its own region here - the firmware
            # requests /download_tft_eu or /download_tft_us by its model.
            # Record it: the studio renders the preview in the panel real
            # aspect without the user ever setting anything.
            if panel.model != region and region in ("eu", "us"):
                panel.model = region
                import asyncio as _aio
                _aio.ensure_future(app.config_store.async_save())
                app.emit({"kind": "panels_changed"})
            own = os.path.join(display_mod.dashboards_dir(
                request.app["hass"]), f"{panel.mac}.tft")
            if os.path.isfile(own):
                return web.FileResponse(own)
        path = _tft_path(region, request.app["hass"])
        return web.FileResponse(path) if path else web.Response(status=404)


class ProvisionView(_PanelView):
    """POST: the panel's provisioning (the AP portal / the app push).

    N4: an empty mqtt_server is REFUSED — the wiped-MQTT accident can
    never happen again."""

    url = "/provision"
    name = "nspanel_core:ota:provision"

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
        # the app only validates and acknowledges
        _LOGGER.info("Provision accepted for %s (the broker %s)",
                     request.remote, mqtt_server)
        return web.Response(text="Provisioned — the panel is rebooting "
                                 "into the broker")




VIEWS = (ChecksumFirmwareView, DownloadFirmwareView, ChecksumDataFileView,
         DownloadDataFileView, ChecksumTftView, DownloadTftView,
         ProvisionView)


def _photos_dir(hass) -> str:
    return os.path.join(hass.config.config_dir, "nspanel_core_photos")


class PhotoUploadView(HomeAssistantView):
    """P526 (the user: "Where can you add a background picture in
    Studio?!"): the Studio's photo gallery — the page and the screensaver
    backgrounds. The user's own action, so AUTHENTICATED; the file is
    validated and cover-cropped to the panel's display."""

    url = "/api/nspanel_core/photo"
    name = "nspanel_core:photo"
    requires_auth = True

    async def post(self, request, **kwargs):
        import io
        import re as _re
        from aiohttp import web
        from PIL import Image
        hass: HomeAssistant = request.app["hass"]
        if not request.content_type.startswith("multipart/"):
            return web.json_response({"error": "multipart expected"}, status=400)
        reader = await request.multipart()
        name_field, part_file = None, None
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name == "name":
                name_field = (await part.text()).strip()
            elif part.name == "file":
                part_file = part
                raw_file = await part_file.read(decode=False)
        if part_file is None:
            return web.json_response({"error": "no file"}, status=400)
        # P562: read the part WHILE its stream is live — the aiohttp
        # multipart discards unread data once reader.next() advances past
        # the part; reading after the loop delivered 0 bytes and every
        # upload failed with "not a readable image"
        raw = raw_file
        if len(raw) > 15 * 1024 * 1024:
            return web.json_response({"error": "too large (max 15 MB)"}, status=400)
        try:
            img = Image.open(io.BytesIO(raw))
            # P555: the decompression bomb — a 15 MB PNG can decode to half
            # a gig of RAM; refuse before touching the pixels
            if img.width * img.height > 40_000_000:
                return web.json_response({"error": "the image is too large"}, status=400)
            img.load()
        except Exception:
            return web.json_response({"error": "not a readable image"}, status=400)
        img = img.convert("RGB")
        target = (display_mod.PAGE_W, display_mod.PAGE_H)
        scale = max(target[0] / img.width, target[1] / img.height)
        img = img.resize((max(1, round(img.width * scale)),
                          max(1, round(img.height * scale))))
        left = (img.width - target[0]) // 2
        top = (img.height - target[1]) // 2
        img = img.crop((left, top, left + target[0], top + target[1]))
        # P574: the name comes from the FILE (the user's own filename),
        # not from the picker — the picker's fixed per-page name made every
        # upload overwrite the one file ("i can upload only 1 picture",
        # "the same picture for all the panels": every page titled Home
        # referenced the single home.jpg). Uniquified on collision: a NEW
        # file never destroys an existing picture.
        raw_name = part_file.filename or ""
        base = _re.sub(r"[^a-z0-9_]+", "_", raw_name.rsplit(".", 1)[0].lower()).strip("_")[:24]
        if not base:
            base = _re.sub(r"[^a-z0-9_]+", "_", (name_field or "photo").lower()).strip("_")[:24] or "photo"
        photos = _photos_dir(hass)
        os.makedirs(photos, exist_ok=True)
        name, k = base, 1
        while os.path.isfile(os.path.join(photos, name + ".jpg")):
            k += 1
            cand = f"{base}_{k}"[:32]
            if not os.path.isfile(os.path.join(photos, cand + ".jpg")):
                name = cand
                break
        img.save(os.path.join(photos, name + ".jpg"), "JPEG", quality=88)
        _LOGGER.info("Studio photo uploaded: %s (%d bytes)", name, len(raw))
        return web.json_response({"ok": True, "name": name})


class PhotoListView(HomeAssistantView):
    """The gallery's names for the Studio's selects."""

    url = "/api/nspanel_core/photos"
    name = "nspanel_core:photos"
    requires_auth = True

    async def get(self, request, **kwargs):
        from aiohttp import web
        hass: HomeAssistant = request.app["hass"]
        photos = _photos_dir(hass)
        names = sorted(f[:-4] for f in os.listdir(photos)
                       if f.endswith(".jpg")) if os.path.isdir(photos) else []
        return web.json_response({"names": names})


class PhotoImageView(HomeAssistantView):
    """P530: the gallery's thumbnails — the actual pictures at a small
    scale (the Studio's background photo picker shows them)."""

    url = "/api/nspanel_core/photos/{name}"
    name = "nspanel_core:photos:image"
    requires_auth = True

    async def get(self, request, **kwargs):
        from aiohttp import web
        hass: HomeAssistant = request.app["hass"]
        name = str(kwargs.get("name", ""))
        import re as _re
        # P562: the browser requests the file WITH the extension — the view
        # used to reject "kitchen.jpg" (the dot not in the charset) and
        # every thumbnail 404'd/400'd
        if name.endswith(".jpg"):
            name = name[:-4]
        if not _re.match(r"^[a-z0-9_]{1,40}$", name):
            return web.json_response({"error": "bad name"}, status=400)
        photos = _photos_dir(hass)
        path = os.path.join(photos, name + ".jpg")
        if not os.path.isfile(path):
            return web.Response(status=404)
        return web.FileResponse(path)





async def async_register_protocol(hass: HomeAssistant) -> None:
    for view in VIEWS:
        hass.http.register_view(view())
    hass.http.register_view(PhotoUploadView())
    hass.http.register_view(PhotoListView())
    # P555: the gallery's image server — the thumbnails pointed at
    # /nspanel_core_photos/<name>.jpg which nothing served (404s)
    hass.http.register_view(PhotoImageView())
    # P562: the thumbnails are <img> requests — they carry the browser's
    # session cookie, never a bearer header, so the authed JSON view 401'd
    # every thumbnail. The static path accepts the cookie auth.
    try:
        from homeassistant.components.http import StaticPathConfig
        await hass.http.async_register_static_paths([
            StaticPathConfig("/nspanel_core_photos_local",
                             _photos_dir(hass), False)])
        _LOGGER.info("The photos static path registered")
    except Exception as _err:  # noqa: BLE001
        _LOGGER.warning("The photos static path failed: %s", _err)
    _LOGGER.info("NSPanel Core panel protocol registered (%s endpoints)",
                 len(VIEWS))
