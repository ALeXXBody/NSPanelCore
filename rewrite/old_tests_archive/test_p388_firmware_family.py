"""P388 (user: 'NSPanel Core see the panel and accepts it but when pressing
firmware update is not updating. The app should recognise that the panel
has a different firmware and should give it a different status that can be
changed only after NSPanel Core firmware update').

THE DIAGNOSIS (verified against the NSPanelManager sources): the Dressing
panel runs the NSPanel Manager protobuf firmware - its command set is
protobuf-encoded and carries NO OTA command at all; the firmware updates
itself by polling its own manager's HTTP md5 endpoints. The Core's JSON
{"command": "firmware_update"} is simply not in its protocol: the button
publishes into the void.

THE CONTRACT:
  - the version shape separates the families (the Core x.y.z with the
    patch <= 99; the NSPanel Manager versions carry a 4-digit patch)
  - the OTA trigger SKIPS the nspanel_manager family (no useless command)
  - the edit page shows the migration notice instead of dead actions
  - the panel list shows the distinct status badge
  - accepting a foreign panel adds the honest inbox message"""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import manager as M  # noqa: E402
from nspanel_core.models import IntegrationConfig, PanelConfig  # noqa: E402

MAC = "e465b849a100"


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_firmware_family_detection():
    cases = {
        "0.2.11": "nspanel_core",      # the Core: the patch <= 99
        "1.4.7": "nspanel_core",
        "0.3.1102": "nspanel_manager",  # the NSPanel Manager: a 4-digit patch
        "UNKNOWN": "unknown",           # not reported yet: no claim
        "": "unknown",
    }
    for v, want in cases.items():
        p = PanelConfig(id=1, mac="a" * 12, name="t", version=v)
        assert p.firmware_family == want, (v, p.firmware_family)


def _mgr_with_panel(version):
    mgr = MagicMock()
    mgr.config.settings.auto_tft_updates = True
    mgr.ota_md5 = MagicMock(return_value="b2b6a2e3e53ab56405d2202d51c98a29")
    mgr._ota_md5 = {"tft/gui.tft": "x", "firmware/sonoff/firmware.bin": "x"}
    mgr.dash = None
    mgr._last_telemetry = {MAC: {"warnings": []}}
    mgr._last_panel_state = {MAC: ""}
    panel = PanelConfig(id=7, mac=MAC, name="Dressing", accepted=True,
                        version=version)
    published = []

    async def _publish(topic, payload, retain=False):
        published.append(payload)

    mgr._publish = _publish
    mgr._publish_panel_command = lambda pnl, payload: M.NSPanelCoreManager._publish_panel_command(mgr, pnl, payload)
    return mgr, panel, published


def test_ota_trigger_reaches_the_nspanel_manager_family_on_both_topics():
    # P387: the bridge - the NSPanel Manager firmware listens on the MAC
    # topic; the Core publishes on the hostname topic. The trigger must
    # publish on BOTH so the foreign panel receives it.
    mgr, panel, published = _mgr_with_panel("0.3.1102")
    _run(M.NSPanelCoreManager._maybe_trigger_firmware_ota(
        mgr, panel, {"md5_tft_file": "", "md5_firmware": ""}))
    # the hostname-topic publish + the MAC-topic publish both landed
    assert sum(1 for p in published if '"tft_update"' in p) == 2, published


def test_ota_trigger_still_works_for_the_core_family():
    mgr, panel, published = _mgr_with_panel("0.2.11")
    _run(M.NSPanelCoreManager._maybe_trigger_firmware_ota(
        mgr, panel, {"md5_tft_file": ""}))
    assert any('"tft_update"' in p for p in published), published


def test_edit_page_shows_the_migration_notice():
    import re
    html = (REPO / "custom_components" / "nspanel_core" / "engine" / "ui" /
            "templates" / "edit_nspanel.html").read_text()
    assert "NSPanel Manager firmware detected" in html
    # the dead actions are gated behind the family check
    i_notice = html.index("NSPanel Manager firmware detected")
    i_update = html.index("stomp_send('nspanel/{{ panel_info.data.mac_address }}/command', 'firmware_update')")
    i_if = html.rindex("{% if panel_info.data.firmware_family", 0, i_update)
    assert i_if < i_update, "the actions sit inside the family gate"
    assert "{% endif %}" in html[i_update:html.index("hx-delete", i_update)]


def test_panel_list_shows_the_distinct_status_badge():
    """P398 (user: the same-size cards): the badge block is GONE — the red
    status text in the status-text component IS the offer."""
    html = (REPO / "custom_components" / "nspanel_core" / "engine" / "ui" / "templates" /
            "components" / "nspanel_status_text.html").read_text()
    assert "Flash Special firmware" in html  # P399: the offer IS the button
    assert "firmware_update_force" in html  # the button flashes (the real action)
    assert "Different firmware" not in html  # the passive red text is gone
    partial = (REPO / "custom_components" / "nspanel_core" / "engine" / "ui" / "templates" /
               "partial" / "nspanel_index_view_htmx.html").read_text()
    assert "badge-error" not in partial  # the height-adding badge block is gone


def test_accept_adds_the_inbox_message_for_the_foreign_family():
    mgr = MagicMock()
    cfg = IntegrationConfig()
    panel = PanelConfig(id=7, mac=MAC, name="Dressing", room_id=1,
                        accepted=True, version="0.3.1102")
    cfg.panels.append(panel)
    mgr.config = cfg
    mgr._panel_cmd_topic = MagicMock(return_value="nspanel/dressing/command")
    mgr._register_accept_reply = MagicMock(return_value={"ok": 1})
    mgr._publish = AsyncMock()
    mgr._publish_panel_command = lambda pnl, payload: M.NSPanelCoreManager._publish_panel_command(mgr, pnl, payload)
    mgr._publish_panel_device_config = AsyncMock()
    mgr._publish_screensaver = AsyncMock()
    mgr._maybe_trigger_firmware_ota_cooled = AsyncMock()
    mgr._publish_panel_status = AsyncMock()
    mgr.add_message = MagicMock()

    _run(M.NSPanelCoreManager._send_panel_config(mgr, panel))
    mgr.add_message.assert_called_once()
    title, body = mgr.add_message.call_args.args
    assert "NSPanel Manager firmware" in title
    assert "USB" in body
