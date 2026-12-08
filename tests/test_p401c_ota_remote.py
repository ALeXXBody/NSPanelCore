"""P401c (the user's Dressing panel log: 'esp_https_ota: Server error
(500)'): the family-aware OTA serving compared the requester's IP with
request.remote_addr — HA's HomeAssistantRequest has NO remote_addr
(aiohttp's), it exposes .remote. Every /checksum_firmware and
/download_firmware request from an NSPanel Manager panel crashed with
AttributeError -> 500 -> esp_https_ota 'Failed to establish HTTP
connection: Server error (500)'. The migration could never have worked
through this path. The request object MUST be read via .remote."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import dashboard as D  # noqa: E402

PANEL_MAC = "aabbccddeeff"


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _mgr():
    mgr = MagicMock()
    panel = SimpleNamespace(mac=PANEL_MAC, name="TestPanel",
                            firmware_family="nspanel_manager",
                            ip_address="10.0.0.77", accepted=True, denied=False)
    mgr.config.panels = [panel]
    mgr.servable_path = lambda kind, name: None
    mgr.dash.tft_override = lambda mac: None
    mgr.ota_md5 = lambda kind, name: ""
    return mgr


def _req(remote, mgr):
    """The HA request shape: .remote, NO .remote_addr; app['hass'] wired."""
    r = MagicMock(spec=["remote", "query", "headers", "app"])
    r.remote = remote
    r.query = {}
    r.headers = {}
    hass = MagicMock()
    hass.data = {"nspanel_core_entry_id": "e1", "nspanel_core": {"e1": mgr}}
    r.app = {"hass": hass}
    return r


def test_no_view_uses_remote_addr():
    src = (REPO / "custom_components" / "nspanel_core" / "dashboard.py").read_text()
    assert "remote_addr" not in src, "the OTA views must read request.remote"


def test_checksum_view_survives_and_serves():
    """A manager-family requester gets the SPECIAL md5 — no 500."""
    mgr = _mgr()
    req = _req("10.0.0.77", mgr)  # the panel's own IP
    resp = _run(D.ChecksumFirmwareView().get(req))
    assert resp.status == 200
    assert "31b153194fe64e9a245a761b5f4e8a72" in resp.text  # the Special md5


def test_download_view_survives_without_a_match():
    """A requester that matches NO panel gets the normal binary — no 500."""
    mgr = _mgr()
    req = _req("10.0.0.99", mgr)
    resp = _run(D.DownloadFirmwareView().get(req))
    # other tests patch web.FileResponse with fakes lacking .status — the
    # contract here is only: NO exception and NOT a 500 error response
    status = getattr(resp, "status", None)
    text = getattr(resp, "text", "") or ""
    assert "Server got itself in trouble" not in text
    assert status != 500 if status is not None else True
