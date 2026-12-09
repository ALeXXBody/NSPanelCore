"""P500: THE REWRITE FOUNDATION — the tests enforcing the blueprint."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))


def test_the_architecture_files_exist():
    base = REPO / "custom_components" / "nspanel_core" / "cockpit"
    for f in ("__init__.py", "store.py", "mqtt.py", "ws.py",
              "discovery.py", "hub.py", "panel.py", "panel_protocol.py",
              "www/cockpit.js"):
        assert (base / f).exists(), f
    # the const lives at the package root (ONE const for the whole
    # integration — the cockpit/const shadowing was the live bug)
    assert (REPO / "custom_components" / "nspanel_core" / "const.py").exists()


def test_the_config_flow_exists():
    """HA requires the config_flow platform when the manifest declares
    config_flow: true — its absence failed the whole setup (P500 live)."""
    assert (REPO / "custom_components" / "nspanel_core" /
            "config_flow.py").exists()


def test_no_auth_code_anywhere_in_the_cockpit():
    base = REPO / "custom_components" / "nspanel_core" / "cockpit"
    for f in base.rglob("*.py"):
        src = f.read_text()
        for bad in ("_nspanel_auth_ok", "session_cookie", "ha_token",
                    "requires_auth = True", "Bearer"):
            assert bad not in src, f"{f.name} contains {bad!r}"


def test_no_stomp_no_private_servers():
    base = REPO / "custom_components" / "nspanel_core" / "cockpit"
    for f in base.rglob("*.py"):
        src = f.read_text().lower()
        assert "stomp" not in src, f"{f.name} mentions stomp"


def test_the_panel_registration_is_the_hcc_pattern():
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" /
           "panel.py").read_text()
    assert "panel_custom.async_register_panel" in src
    assert "Cache-Control" in src and "no-store" in src  # the cache guard
    assert "sha256" in src  # the hashed cache key


def test_n2_the_explicit_updates_only():
    """The cockpit publishes to a panel ONLY via send_command (the explicit
    user action) — no auto-trigger exists in the rewrite."""
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" /
           "mqtt.py").read_text()
    assert "def async_send_command" in src
    # no auto-trigger: the only publish is the explicit command + the accept reply
    assert src.count("async_publish") == 2  # the command + the register_accept


def test_n3_the_safe_ota_rule_is_in_the_protocol():
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" /
           "panel_protocol.py").read_text()
    assert "is not an identified Core panel" in src
    assert "_special_path" in src


def test_n4_the_provision_refuses_the_empty_broker():
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" /
           "panel_protocol.py").read_text()
    assert "the MQTT server is empty" in src


def test_n1_the_store_has_the_accepted_identity_guard():
    src = (REPO / "custom_components" / "nspanel_core" / "cockpit" /
           "store.py").read_text()
    assert "def is_accepted_identity" in src


def test_the_ui_has_no_discovery_page():
    """The user's graphics decision: the discovery page is NOT needed — the
    new panels show on the Panels screen."""
    js = (REPO / "custom_components" / "nspanel_core" / "cockpit" /
          "www/cockpit.js").read_text()
    assert "data-v=\"discovery\"" not in js
    assert "Studio" in js
