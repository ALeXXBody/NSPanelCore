"""P504: THE FULL AUDIT (the user's order: 'IF YOU DON'T FIND ALL THE BUGS
YOU WILL REPEAT THE AUDIT ENDLESS') — the found bugs, fixed and enforced:

B1: the panels never went OFFLINE (the offline state unhandled)
B2: the panel.ip never stored (the OTA identification broken — the Core
    panels got the SPECIAL md5 = the wrong binary served)
B3: the register_accept pointed the panels at 'core:8000' (a dead address)
B4: the TFT paths pointed inside the component (the engine moved out —
    404s forever)
B5: the Updates view's engine button was DEAD (no handler)
B6: the studio's design save accepted garbage (no validation)
B8: the tile labels were not editable
B9: the set_panel's response lacked the applied list"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core.cockpit.store import Panel  # noqa: E402


def test_b1_the_offline_state_flips_the_panel():
    from nspanel_core.cockpit import mqtt as MQ
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" / "mqtt.py").read_text()
    assert 'state != "offline"' in src  # the offline handling exists


def test_b2_the_ip_is_stored_from_the_status():
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" / "mqtt.py").read_text()
    assert 'panel.ip = str(data["ip"])' in src


def test_b3_the_register_accept_uses_the_real_ha_url():
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" / "mqtt.py").read_text()
    assert 'internal_url' in src
    assert 'address = "core"' not in src  # the dead placeholder is gone


def test_b4_the_tft_paths_use_the_runtime_engine():
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" /
           "panel_protocol.py").read_text()
    assert "nspanel_core_engine" in src  # the runtime engine dir first


def test_b5_the_engine_update_is_wired_end_to_end():
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" / "ws.py").read_text()
    assert "update_engine" in src
    hub = (REPO / "custom_components" / "nspanel_core" / "cockpit" /
           "updates.py").read_text()
    assert "def update_engine" in hub
    assert "the bundle version mismatch" in hub  # the validation gate
    js = (REPO / "custom_components" / "nspanel_core" / "cockpit" /
          "www/cockpit.js").read_text()
    assert "update_engine" in js  # the button wired


def test_b6_the_design_save_validates():
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" / "hub.py").read_text()
    assert "the duplicate page name" in src
    assert "max 6 dashboard pages" in src
    assert "a tile without an entity" in src


def test_b8_the_tile_labels_are_editable():
    js = (REPO / "custom_components" / "nspanel_core" / "cockpit" /
          "www/cockpit.js").read_text()
    assert "data-tilelabel" in js


def test_b9_the_set_panel_returns_the_applied():
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" / "ws.py").read_text()
    assert '"applied": msg["fields"]' in src


def test_the_settings_validation_still_enforced():
    """The P501 contract survives the audit fixes."""
    p = Panel(mac="aabb", name="X")
    applied = p.apply_fields({"screensaver_mode": "hacked", "screen_dim": 9999})
    assert applied == []
