"""P412 (the user: 'EVERY TIME I RESTART IT LOOKS LIKE THAT, I CLICK ON
ACCEPT AND IT BECOMES DRESSING PANEL... AFTER RESTART IT SHOWS THE
SAME!!!!'): the discovery re-offered ACCEPTED panels after every restart —
the mDNS/LWT advertisements continue after the accept, the in-memory
discovery resets, and the accepted panel was re-added. THE CONTRACT: an
accepted panel NEVER re-appears in the discovery, and the accept removes
the discovered entry."""
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import manager as M  # noqa: E402


def _mgr():
    m = SimpleNamespace(_discovered_panels={}, config=SimpleNamespace(panels=[]))
    m._is_accepted_identity = lambda node: M.NSPanelCoreManager._is_accepted_identity(m, node)
    m.clear_discovered_for = lambda h: M.NSPanelCoreManager.clear_discovered_for(m, h)
    m._record_esphome_panel = lambda name, info=None: (
        M.NSPanelCoreManager._record_esphome_panel(m, name, info))
    return m


def test_an_accepted_panel_is_never_re_discovered():
    m = _mgr()
    panel = SimpleNamespace(accepted=True, denied=False,
                            wifi_hostname="DressingRoom", name="DressingRoom",
                            mac="b0cbd8993754")
    m.config.panels = [panel]
    # the panel keeps advertising (the mDNS add_service fires after the restart)
    m._record_esphome_panel("DressingRoom.local", None)
    assert m._discovered_panels == {}, "the accepted panel re-appeared in the discovery"


def test_a_different_node_is_still_discovered():
    m = _mgr()
    m.config.panels = [SimpleNamespace(accepted=True, denied=False,
                                       wifi_hostname="DressingRoom",
                                       name="DressingRoom", mac="b0cbd8993754")]
    m._record_esphome_panel("nspanel-kitchen.local", None)
    assert "esphome:nspanel-kitchen" in m._discovered_panels


def test_the_clear_matches_the_hostname_case_insensitive():
    m = _mgr()
    m._discovered_panels["esphome:DressingRoom"] = {
        "hostname": "DressingRoom", "family": "esphome"}
    m.clear_discovered_for("dressingroom")
    assert m._discovered_panels == {}


def test_the_tasmota_accepted_topic_is_skipped():
    m = _mgr()
    m.config.panels = [SimpleNamespace(accepted=True, denied=False,
                                       wifi_hostname="dressing_tasmota",
                                       name="Dressing", mac="aabb")]
    # the LWT birth for the accepted topic — the handler must skip it
    msg = SimpleNamespace(topic="tele/dressing_tasmota/LWT", payload="Online")
    handler = M.NSPanelCoreManager._on_tasmota_lwt
    # the @callback wrapper schedules via hass — call the logic directly
    handler.__wrapped__(m, msg) if hasattr(handler, "__wrapped__") else handler(m, msg)
    assert m._discovered_panels == {}
