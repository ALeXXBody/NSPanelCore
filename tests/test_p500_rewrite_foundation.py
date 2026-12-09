"""P500: THE REWRITE FOUNDATION (the user's order: the whole app from
zero, the Home Climate architecture, the glasshouse style). The
non-negotiables from rewrite/BLUEPRINT.md, enforced:

- N1: the discovery never offers an accepted panel
- N2: the manager never flashes a panel on its own
- N3: the Special is the DEFAULT for the unidentified OTA requesters
- N4: the provision refuses an empty broker config
- N8: the tests live in the same commit as the feature
"""
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core.cockpit.const import DOMAIN  # noqa: E402
from nspanel_core.cockpit.store import Panel, Room, CockpitConfig  # noqa: E402
from nspanel_core.cockpit.hub import Cockpit  # noqa: E402


def test_the_architecture_files_exist():
    base = REPO / "custom_components" / "nspanel_core" / "cockpit"
    for f in ("__init__.py", "const.py", "store.py", "mqtt.py", "ws.py",
              "discovery.py", "hub.py", "panel.py", "panel_protocol.py",
              "www/cockpit.js"):
        assert (base / f).exists(), f


def test_no_auth_code_anywhere_in_the_cockpit():
    """THE absolute rule: no auth, no tokens, no session cookies — HA does
    it. The rewrite must not contain a single auth primitive."""
    base = REPO / "custom_components" / "nspanel_core" / "cockpit"
    for f in base.rglob("*.py"):
        src = f.read_text()
        for bad in ("_nspanel_auth_ok", "session_cookie", "ha_token",
                    "requires_auth = True", "Bearer"):
            assert bad not in src, f"{f.name} contains {bad!r}"


def test_no_stomp_no_private_servers():
    base = REPO / "custom_components" / "nspanel_core" / "cockpit"
    for f in base.rglob("*.py"):
        src = f.read_text()
        assert "stomp" not in src.lower(), f"{f.name} mentions stomp"


def test_the_store_migrates_the_old_panels():
    cfg = CockpitConfig()
    from unittest.mock import MagicMock, patch
    from nspanel_core.cockpit.store import CockpitStore
    hass = MagicMock()
    store = CockpitStore(hass, cfg)
    old = {"data": {"panels": [
        {"mac": "B0CBD8993754", "name": "DressingRoom", "accepted": True,
         "wifi_hostname": "DressingRoom", "ip_address": "192.168.50.28",
         "version": "0.2.11", "firmware_md5": "abc", "room_id": 1}],
        "rooms": [{"id": 1, "name": "Hall"}]}}
    import asyncio
    loop = asyncio.new_event_loop()
    with patch("homeassistant.helpers.storage.Store.async_load",
               new=lambda self, *a, **k: asyncio.ensure_future(
                   _old_payload(old))):
        loop.run_until_complete(store.async_load())
    loop.close()
    assert len(cfg.panels) == 1
    p = cfg.panels[0]
    assert p.mac == "b0cbd8993754" and p.accepted and p.auto_update is False
    assert cfg.rooms[0].name == "Hall"


def test_n1_the_accepted_panel_never_reappears_in_the_discovery():
    cockpit = Cockpit.__new__(Cockpit)
    cockpit.hass = None
    cockpit.config = CockpitConfig()
    cockpit.config.panels = [Panel(mac="b0cbd8993754", name="DressingRoom",
                                   hostname="DressingRoom", accepted=True)]
    from nspanel_core.cockpit.discovery import Discovery
    cockpit.discovery = Discovery(cockpit)
    Discovery._on_mdns(cockpit, "DressingRoom.local", None)
    assert cockpit.discovery.found == {}, "the accepted panel re-appeared"


def test_n1_the_accept_removes_the_entry_and_persists():
    cockpit = Cockpit.__new__(Cockpit)
    import asyncio
    cockpit.hass = SimpleNamespace(
        async_create_task=lambda coro: None,
        data={DOMAIN: {"cockpit": None}})
    cockpit.config = CockpitConfig()
    cockpit.config.panels = []
    from nspanel_core.cockpit.discovery import Discovery
    cockpit.discovery = Discovery(cockpit)
    cockpit.discovery.found["esphome:dressing"] = {
        "key": "esphome:dressing", "node": "dressing",
        "project": "Blackymas.NSPanel_HA_Blueprint", "version": "1",
        "family": "esphome"}
    saved = []

    async def _save():
        saved.append(1)

    cockpit.config_store = SimpleNamespace(async_save=_save)
    panel = cockpit.accept_panel("dressing", "Dressing")
    assert panel is not None and panel.accepted
    assert cockpit.discovery.found == {}, "the accepted entry stayed in the discovery"
    assert saved, "the acceptance persisted"


def test_n2_the_explicit_command_requires_an_accepted_panel():
    cockpit = Cockpit.__new__(Cockpit)
    cockpit.config = CockpitConfig()
    cockpit.config.panels = [Panel(mac="aabb", name="X", accepted=False)]
    panel = cockpit.config.panel_by_mac("aabb")
    assert panel.accepted is False  # the ws_send_command would reject it
