"""P380 (user: "the layout shown in the studio is not the same as the one
from the panel"): the retained screensaver payload was published on SAVE
only - after a manager update/restart the panels kept consuming the STALE
retained payload (the old alignment/flags) while the studio rendered the
current model. The register path now re-asserts it on every accept."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core import manager as M  # noqa: E402
from nspanel_core.models import IntegrationConfig, PanelConfig  # noqa: E402


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_register_accept_republishes_the_screensaver_payload():
    mgr = MagicMock()
    cfg = IntegrationConfig()
    panel = PanelConfig(id=7, mac="aabbcc", name="Kitchen", room_id=1,
                        accepted=True)
    cfg.panels.append(panel)
    mgr.config = cfg
    mgr._panel_cmd_topic = MagicMock(return_value="nspanel/kitchen/command")
    mgr._register_accept_reply = MagicMock(return_value={"ok": 1})
    mgr._publish = AsyncMock()
    mgr._publish_panel_command = lambda pnl, payload: M.NSPanelCoreManager._publish_panel_command(mgr, pnl, payload)
    mgr._publish_panel_device_config = AsyncMock()
    mgr._publish_screensaver = AsyncMock()
    mgr._maybe_trigger_firmware_ota_cooled = AsyncMock()
    mgr.ui_bus = MagicMock()
    mgr.ui_bus.update_topic = MagicMock()
    mgr.ui_bus.set_retained = MagicMock()
    mgr._publish_panel_status = AsyncMock()

    _run(M.NSPanelCoreManager._send_panel_config(mgr, panel))

    # THE CONTRACT: the register re-asserts the retained screensaver payload
    mgr._publish_screensaver.assert_awaited_once_with(panel)
    # and everything the register already delivered stays
    mgr._publish_panel_device_config.assert_awaited_once_with(panel)
    topics = [c.args[0] for c in mgr._publish.await_args_list]
    assert any("command" in t for t in topics), topics
