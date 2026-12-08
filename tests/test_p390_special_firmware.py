"""P388-P390: the NSPanel Core Special — the separate migration/recovery
firmware (the user design: "it should be a separate, bridge firmware that
any panel will accept it and after is flashed then NSPanel Core can update
it to Core firmware", named "NSPanel Core Special").

THE CONTRACT:
  - the artifacts exist: the app-slot image (the OTA/migration form) and
    the merged full-flash (the serial/recovery form), versioned OUTSIDE
    the Core's release train (0.99.0)
  - the special build carries the NVS WiFi adoption (the empty config ->
    the NVS-stored credentials - "keep the wifi settings")
  - the OTA serving is family-aware: a requester on the NSPanel Manager
    firmware gets the Special app + its md5 (the migration build); the
    Core-family requesters get the normal firmware
  - the dedicated special endpoints serve the artifacts (the Tasmota's
    OtaUrl target + the serial recovery)
  - the Tasmota migration action publishes OtaUrl + Upgrade on the panel's
    cmnd topic"""
import sys
from pathlib import Path
from unittest.mock import MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import dashboard as D  # noqa: E402


def test_the_special_artifacts_exist():
    app = REPO / "firmware" / "special" / "nspanel-core-special-app.bin"
    full = REPO / "firmware" / "special" / "nspanel-core-special-full.bin"
    assert app.is_file() and app.stat().st_size > 1_000_000, "the special app image"
    assert full.is_file() and full.stat().st_size > 3_000_000, "the merged full image"


def test_the_special_source_carries_the_nvs_wifi_adoption():
    src = (REPO / "firmware-native" / "src" / "wifi.cpp").read_text()
    assert "NSP_SPECIAL_BUILD" in src
    assert "WIFI_STORAGE_FLASH" in src
    # the adoption: the empty config ssid -> the NVS credentials
    i = src.index("NSP_SPECIAL_BUILD")
    block = src[i:src.index("#else", i)]
    assert "wifi_ssid.empty()" in block, "the empty-config fallback"
    # the fallback path uses FLASH storage (the NVS credentials), not RAM
    assert "WIFI_STORAGE_FLASH" in block
    assert "WIFI_STORAGE_RAM" not in block


def test_the_special_version_is_outside_the_release_train():
    cmake = (REPO / "firmware-native" / "CMakeLists.txt").read_text()
    assert 'set(PROJECT_VER "0.99.0")' in cmake
    assert 'add_compile_definitions(NSP_SPECIAL_BUILD=1)' in cmake
    # the normal version is the else branch (the release train untouched)
    assert 'set(PROJECT_VER "0.2.11")' in cmake


def _view(kind, filename):
    v = D.OtaFileView.__new__(D.OtaFileView)
    v._kind = kind
    v._filename = filename
    return v


def _manager_with_foreign_panel(ip="192.168.50.77"):
    panel = MagicMock()
    panel.ip_address = ip
    panel.firmware_family = "nspanel_manager"
    panel.name = "Dressing"
    cfg = MagicMock()
    cfg.panels = [panel]
    manager = MagicMock()
    manager.config = cfg
    return manager, panel


def test_the_family_aware_serving_serves_the_special_app():
    manager, panel = _manager_with_foreign_panel()
    manager.servable_path = MagicMock(return_value="/tmp/the-normal.bin")
    import re
    req = MagicMock()
    req.query = {"model": "sonoff"}
    req.remote_addr = panel.ip_address
    req.app = {"hass": MagicMock()}
    v = _view("file", "firmware.bin")
    # run the get through the family-aware branch by calling the underlying
    # logic via the real view: patch the FileResponse to capture the path
    captured = {}
    import aiohttp.web as web
    class _FakeFileResponse:
        def __init__(self, p): captured["path"] = p
    D.web.FileResponse = _FakeFileResponse
    try:
        _run = __import__("asyncio").new_event_loop().run_until_complete
        _run(v.get(req))
    finally:
        import importlib
        importlib.reload(D)
    assert captured["path"].endswith("special-app.bin"), captured


def test_tasmota_migration_publishes_otaurl_and_upgrade():
    import asyncio
    manager = MagicMock()
    from types import SimpleNamespace
    from nspanel_core.models import IntegrationConfig
    real_cfg = IntegrationConfig()
    real_cfg.settings.nspanel_sessions = {"sess": 9e18}
    real_cfg.settings.manager_address = "192.168.50.20"
    real_cfg.settings.manager_port = 8123
    manager.config = real_cfg
    manager.config.settings = SimpleNamespace(
        **{k: getattr(real_cfg.settings, k) for k in
           ("manager_address", "manager_port", "nspanel_sessions")})
    from unittest.mock import AsyncMock
    published = []
    async def _pub(topic, payload, retain=False):
        published.append((topic, payload))
    manager._publish = AsyncMock(side_effect=_pub)
    req = MagicMock()
    # _manager reads the manager from the app's hass.data (the real shape)
    req.app = {"hass": SimpleNamespace(data={
        "nspanel_core_entry_id": "e", "nspanel_core": {"e": manager}})}
    req.headers = {"Cookie": "nspanel_session=sess"}
    req.config = MagicMock()
    async def _json():
        return {"topic": "tasmota_Dressing"}
    req.json = _json
    D._gated = (lambda h: h)  # the gate bypassed in the unit test
    # the record-level capture: the _pub records into a real list; the
    # view's awaits run through a real loop
    loop = asyncio.new_event_loop()
    resp = loop.run_until_complete(D.TasmotaMigrationView().post(req))
    assert resp.status == 200
    topics = [t for t, _ in published]
    assert "cmnd/tasmota_Dressing/OtaUrl" in topics
    assert "cmnd/tasmota_Dressing/Upgrade" in topics
    payloads = dict(published)
    assert payloads["cmnd/tasmota_Dressing/OtaUrl"].endswith("/download_special_firmware")
    assert payloads["cmnd/tasmota_Dressing/Upgrade"] == "1"
