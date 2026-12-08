"""P391 (user: "the app should know about the special firmware... when it
finds a stray panel it will propose to flash the special firmware, and
when it will find a panel flashed with special firmware, it will propose
to flash Core firmware").

THE STATE MACHINE:
  stray (a foreign family) -> the offer: flash the Special (the panel's
  own update mechanism pulls it; the WiFi survives via the NVS adoption)
  -> special (the family 0.99.x) -> the offer: flash the Core firmware
  (completes the migration) -> nspanel_core (the normal panel)."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core.models import PanelConfig  # noqa: E402


def test_the_three_families_are_recognized():
    cases = {
        "0.2.11": "nspanel_core",
        "0.99.0": "special",
        "0.99.1": "special",
        "0.3.1102": "nspanel_manager",
        "UNKNOWN": "unknown",
    }
    for v, want in cases.items():
        p = PanelConfig(id=1, mac="a" * 12, name="t", version=v)
        assert p.firmware_family == want, (v, p.firmware_family)


def test_the_stray_panel_offer_is_the_special_firmware():
    html = (REPO / "custom_components" / "nspanel_core" / "engine" / "ui" /
            "templates" / "edit_nspanel.html").read_text()
    # the NSPanel Manager state: the offer = the Special firmware
    assert "Flash Special firmware (migration)" in html
    assert "keeps" in html and "WiFi" in html and "Special" in html


def test_the_special_panel_offer_is_the_core_firmware():
    html = (REPO / "custom_components" / "nspanel_core" / "engine" / "ui" /
            "templates" / "edit_nspanel.html").read_text()
    # the special state: the offer = the normal Core firmware
    assert "Flash Core firmware (complete the migration)" in html
    assert "NSPanel Core Special detected" in html


def test_the_panel_list_shows_both_offers():
    """P398 (user: the same-size cards): the badge block is GONE — the
    red status text in the status-text component IS the manager-family
    offer; the special-family offer lives on the edit page."""
    txt = (REPO / "custom_components" / "nspanel_core" / "engine" / "ui" /
           "templates" / "components" / "nspanel_status_text.html").read_text()
    assert "Flash Special firmware" in txt  # P399: the offer IS the button
    assert "firmware_update_force" in txt  # the button flashes
    edit = (REPO / "custom_components" / "nspanel_core" / "engine" / "ui" /
            "templates" / "edit_nspanel.html").read_text()
    assert "Flash Core firmware (complete the migration)" in edit
    partial = (REPO / "custom_components" / "nspanel_core" / "engine" / "ui" /
               "templates" / "partial" / "nspanel_index_view_htmx.html").read_text()
    assert "badge-error" not in partial  # the height-adding badge block is gone


def test_the_serving_is_family_aware():
    """P405: the SAFE rule — the Special is the DEFAULT for the OTA
    serving; only a positively-identified Core-family panel gets the
    normal build (the old manager-family-only match failed open when the
    panel's stored IP was empty and wedged a foreign panel)."""
    src = (REPO / "custom_components" / "nspanel_core" / "dashboard.py").read_text()
    assert 'pr.firmware_family in ("nspanel_core", "special")' in src
    assert 'identified_core is None and special' in src
    assert 'special-app.bin' in src


def test_the_stomp_bridge_reaches_the_foreign_panels():
    src = (REPO / "custom_components" / "nspanel_core" / "manager.py").read_text()
    # the UI actions (the stomp_send) route through the bridge for the
    # foreign families
    assert "_publish_panel_command" in src
