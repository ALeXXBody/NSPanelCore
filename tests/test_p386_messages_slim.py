"""P386 (user: "Messages opens a very big page, it should be more slimmer
and discrete"): the messages modal was w-6/12 with max-w-none (half the
screen, no width cap) and 2xl text. The contract: a compact card - the
normal modal width cap, small text, no oversized controls."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PARTIAL = REPO / "custom_components" / "nspanel_core" / "engine" / "ui" / "templates" / "partial" / "show_messages.html"


def test_modal_is_compact_not_page_sized():
    html = PARTIAL.read_text()
    # no half-screen width, no removed cap
    assert "max-w-none" not in html, "the modal must keep the normal width cap"
    assert "w-6/12" not in html, "the modal must not force half the screen"
    assert "max-w-md" in html, "a compact card width"


def test_text_is_discrete():
    html = PARTIAL.read_text()
    assert "text-2xl" not in html, "the oversized text is gone"
    assert "text-sm font-semibold" in html   # the titles
    assert "text-xs opacity-80" in html      # the bodies


def test_the_rendered_view_carries_the_slim_markup():
    import asyncio
    sys.path.insert(0, str(REPO / "custom_components"))
    from types import SimpleNamespace
    from nspanel_core import dashboard as D
    from nspanel_core.models import MessageConfig

    def _run(coro):
        return asyncio.new_event_loop().run_until_complete(coro)

    manager = SimpleNamespace(get_messages=lambda: [
        MessageConfig(id=1, title="Firmware", message="0.2.11 installed")])
    manager.mark_messages_read = lambda: None
    from nspanel_core.models import IntegrationConfig
    manager.config = IntegrationConfig()
    manager.config.settings.nspanel_sessions = {"sess": 9e18}

    class _Req(SimpleNamespace):
        # _manager reads hass.data[DOMAIN][entry_id]
        app = {"hass": SimpleNamespace(data={"nspanel_core_entry_id": "e",
                                             "nspanel_core": {"e": manager}})}
        query = {}
        match_info = {}
        headers = {"Cookie": "nspanel_session=sess"}

    resp = _run(D.MessagesView().get(_Req()))
    assert resp.status == 200
    body = resp.text
    assert "max-w-md" in body and "text-2xl" not in body
    assert "Firmware" in body
