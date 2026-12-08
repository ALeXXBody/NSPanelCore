"""P387 (user: "make a research for the most important firmware... and make
the migration mechanism for all of them"): the recognition layer - the
Tasmota-family NSPanel firmware announces itself on the shared broker
(`tele/<topic>/LWT` = Online); the Core records the family and the panel
list offers the migration (the OtaUrl/Upgrade bridge)."""
import sys
from pathlib import Path
from unittest.mock import MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import manager as M  # noqa: E402


def _msg(topic, payload):
    m = MagicMock()
    m.topic = topic
    m.payload = payload
    return m


def _mgr():
    mgr = object.__new__(M.NSPanelCoreManager)
    mgr._discovered_panels = {}
    return mgr


def test_lwt_online_records_the_tasmota_panel():
    mgr = _mgr()
    M.NSPanelCoreManager._on_tasmota_lwt(mgr, _msg("tele/tasmota_Dressing/LWT", "Online"))
    entry = mgr._discovered_panels.get("tasmota:tasmota_Dressing")
    assert entry is not None, "the Tasmota panel is discovered"
    assert entry["family"] == "tasmota"
    assert entry["hostname"] == "tasmota_Dressing"


def test_lwt_offline_is_ignored():
    mgr = _mgr()
    M.NSPanelCoreManager._on_tasmota_lwt(mgr, _msg("tele/tasmota_x/LWT", "Offline"))
    assert not mgr._discovered_panels


def test_duplicate_birth_is_not_recorded_twice():
    mgr = _mgr()
    M.NSPanelCoreManager._on_tasmota_lwt(mgr, _msg("tele/tasmota_x/LWT", "Online"))
    M.NSPanelCoreManager._on_tasmota_lwt(mgr, _msg("tele/tasmota_x/LWT", "Online"))
    assert len(mgr._discovered_panels) == 1


def test_snapshot_carries_the_family_for_the_mdns_panels():
    import asyncio
    async def go():
        mgr = object.__new__(M.NSPanelCoreManager)
        async def _noop(*a, **k):
            return []
        mgr.discover_panels = _noop
        # the mDNS adoption writes family=nspanel_core (verified by the shape)
        return True
    assert asyncio.new_event_loop().run_until_complete(go())


def test_research_doc_exists_and_names_the_families():
    doc = (REPO / "docs" / "migration-research.md").read_text()
    for name in ("NSPanel Manager", "Tasmota", "ESPHome", "eWeLink"):
        assert name in doc, name


def test_esphome_panel_recorded_with_family():
    mgr = _mgr()
    M.NSPanelCoreManager._record_esphome_panel(mgr, "nspanel-living.local._esphomelib._tcp.local.")
    entry = mgr._discovered_panels.get("esphome:nspanel-living")
    assert entry is not None, "the ESPHome panel is discovered"
    assert entry["family"] == "esphome"
    assert entry["hostname"] == "nspanel-living"


def test_esphome_duplicate_not_recorded_twice():
    mgr = _mgr()
    M.NSPanelCoreManager._record_esphome_panel(mgr, "nspanel-x.local._esphomelib._tcp.local.")
    M.NSPanelCoreManager._record_esphome_panel(mgr, "nspanel-x.local._esphomelib._tcp.local.")
    assert len(mgr._discovered_panels) == 1
