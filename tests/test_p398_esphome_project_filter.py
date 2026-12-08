"""P398 (user: "FIND THE INFO!!! what devices I have is irrelevant"): the
ESPHome discovery filter is the device's OWN mDNS declaration — the TXT
record `project_name` (ESPHome exposes esphome: project: name: via mDNS).
Verified in the NSPanel firmwares' own sources:
  - Blackymas: esphome/nspanel_esphome_base.yaml →
    project: name: Blackymas.NSPanel_HA_Blueprint
  - NSPanel Easy: esphome/nspanel_esphome_base.yaml →
    project: name: edwardtfn.NSPanel-Easy
Other ESPHome devices (Athom plugs, the user's rituals-genie-1) declare
NO project_name or a different project → filtered out FOR EVERY USER."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import manager as M  # noqa: E402


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _mgr():
    m = SimpleNamespace(_discovered_panels={},
                        _is_accepted_identity=lambda node: False,
                        _NSPANEL_PROJECT_TOKENS=M.NSPanelCoreManager._NSPANEL_PROJECT_TOKENS,
                        config=SimpleNamespace(panels=[]))
    m.hass = MagicMock()
    m.config = SimpleNamespace(settings=SimpleNamespace(manager_address="192.168.50.20",
                                                        manager_port=8123))
    return m


class _Info:
    """the zeroconf ServiceInfo double: the TXT properties."""
    def __init__(self, props):
        self.properties = props


def test_the_blueprint_project_name_is_matched():
    m = _mgr()
    M.NSPanelCoreManager._record_esphome_panel(m, 
        "nspanel-living.local._esphomelib._tcp.local.",
        _Info({"project_name": "Blackymas.NSPanel_HA_Blueprint",
               "project_version": "2026041"}))
    assert "esphome:nspanel-living" in m._discovered_panels
    assert m._discovered_panels["esphome:nspanel-living"]["family"] == "esphome"


def test_the_easy_project_name_is_matched():
    m = _mgr()
    M.NSPanelCoreManager._record_esphome_panel(m, 
        "kitchen-panel.local._esphomelib._tcp.local.",
        _Info({"project_name": "edwardtfn.NSPanel-Easy", "project_version": "4.0"}))
    assert "esphome:kitchen-panel" in m._discovered_panels


def test_a_device_without_project_name_is_filtered():
    """Every ESPHome device advertises _esphomelib — the ones that do NOT
    declare a project (the user's rituals-genie-1, Athom plugs) are NOT
    panels: filtered for every user, not by a name guess."""
    m = _mgr()
    M.NSPanelCoreManager._record_esphome_panel(m, 
        "rituals-genie-1.local._esphomelib._tcp.local.", _Info({}))
    assert "esphome:rituals-genie-1" not in m._discovered_panels


def test_a_non_nspanel_project_is_filtered():
    """A device with a DIFFERENT declared project (an Athom plug: 'China
    Athom Technology.Garage Door Opener') is not an NSPanel."""
    m = _mgr()
    M.NSPanelCoreManager._record_esphome_panel(m, 
        "athom-plug.local._esphomelib._tcp.local.",
        _Info({"project_name": "China Athom Technology.Garage Door Opener"}))
    assert "esphome:athom-plug" not in m._discovered_panels


def test_a_new_nspanel_project_is_matched_by_the_token():
    """A FUTURE NSPanel ESPHome project ('author.nspanel-something') is
    matched by the declared token — not by the node name."""
    m = _mgr()
    M.NSPanelCoreManager._record_esphome_panel(m, 
        "my-living-panel.local._esphomelib._tcp.local.",
        _Info({"project_name": "someauthor.nspanel_pro_firmware"}))
    assert "esphome:my-living-panel" in m._discovered_panels
