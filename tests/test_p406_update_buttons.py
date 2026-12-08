"""P406 (the user: the Update integration button "is useless" — it showed
always; the engine button "should show only when there is an update"):
BOTH header buttons start HIDDEN and appear ONLY when their channel is
actually behind the published release. The release publishes the version
probe assets (app-manifest.json + engine-manifest.json); the
/api/update_status endpoint compares."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core.services import version_is_newer  # noqa: E402


def test_the_integration_has_NO_update_button():
    """P406 (the user: "WHAT DID I SAID ABOUT THE INTEGRATION UPDATE
    BUTTON?!?!?!?"): the integration's channel is the MARKETPLACE — no
    button exists for it AT ALL ("Update integration button is
    useless")."""
    t = (REPO / "custom_components" / "nspanel_core" / "engine" / "ui" / "templates" /
         "index_htmx.html").read_text()
    assert "app_update_btn" not in t
    assert "appSelfUpdate" not in t
    assert "Update integration</span>" not in t


def test_the_engine_button_hidden_until_update():
    t = (REPO / "custom_components" / "nspanel_core" / "engine" / "ui" / "templates" /
         "index_htmx.html").read_text()
    assert t.count('style="display:none"') == 1  # only the engine button
    assert "nspanelUpdateStatusCheck" in t
    assert "/api/update_status" in t
    assert "engineSelfUpdate" in t


def test_the_release_publishes_both_probe_assets():
    script = (REPO / "scripts" / "release_app.sh").read_text()
    assert "/tmp/app-manifest.json" in script
    assert "/tmp/engine-manifest.json" in script


def test_version_compare():
    assert version_is_newer("0.4.4", "0.4.3") is True
    assert version_is_newer("0.5.0", "0.4.3") is True
    assert version_is_newer("0.4.3", "0.4.3") is False
    assert version_is_newer("0.4.2", "0.4.3") is False
    assert version_is_newer("0.10.0", "0.9.9") is True   # numeric, not lexical
    assert version_is_newer("1.0", "0.4.3") is True      # the missing parts = 0


def test_the_status_endpoint_exists():
    src = (REPO / "custom_components" / "nspanel_core" / "dashboard.py").read_text()
    assert "UpdateStatusView" in src
    assert "/api/update_status" in src
    assert "version_is_newer" in src
