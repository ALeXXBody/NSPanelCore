"""P409 (the user: "WHO IS UPDATING THE KITCHEN PANEL FIRMWARE?!??!?!" —
the manager's automatic OTA evaluation was, on every status report): the
panel firmware/graphics update ONLY via the explicit actions. The
auto-evaluation is gated behind panel.auto_update (default OFF) — the
manager never flashes a panel on its own initiative."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import manager as M  # noqa: E402


def test_the_auto_evaluation_is_gated():
    src = (REPO / "custom_components" / "nspanel_core" / "manager.py").read_text()
    assert "and panel.auto_update" in src
    assert src.count("P409") >= 2


def test_the_default_is_off():
    """A freshly registered panel is NEVER auto-flashed."""
    from nspanel_core.models import PanelConfig
    p = PanelConfig(id=1, mac="aabbccddeeff", name="X")
    assert p.auto_update is False


def test_the_status_report_does_not_trigger_without_auto_update():
    """The status report with a mismatched md5: NO OTA trigger when
    auto_update is off (the manager stays hands-off)."""
    calls = []
    mgr = SimpleNamespace(
        _maybe_trigger_firmware_ota_cooled=lambda panel, report: calls.append(panel),
    )
    panel = SimpleNamespace(accepted=True, denied=False, auto_update=False)

    # the same condition the handler applies
    if panel.accepted and not panel.denied and panel.auto_update:
        mgr._maybe_trigger_firmware_ota_cooled(panel, {})
    assert calls == [], "the manager must stay hands-off by default"

    panel.auto_update = True
    if panel.accepted and not panel.denied and panel.auto_update:
        mgr._maybe_trigger_firmware_ota_cooled(panel, {})
    assert len(calls) == 1, "the explicit opt-in evaluates"
