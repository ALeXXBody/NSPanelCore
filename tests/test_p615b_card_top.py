"""P615b: THE ENGINE CARD'S PLACE — RULE-R1's user-facing-path test.

The b33 violation: the card was claimed "at the top" while the template
rendered it last. The rendered order is now PINNED — a future edit that
moves it below the panel selector fails this test and the release gate."""
import re
from pathlib import Path


def test_the_engine_card_renders_before_the_panel_selector():
    src = (Path(__file__).resolve().parents[1] /
           "custom_components/nspanel_core/app/www/app.js").read_text()
    start = src.index("  _view_studio() {")
    end = src.index("  _lightenHex(", start)
    view = src[start:end]
    card = view.index("${engineCard}")
    note = view.index("${engineNote}")
    header = view.index('${this._top("Studio"')
    selector = view.index('id="studio_panel"')
    # the order: the header, then the card, then the notice, then the selector
    assert header < card < note < selector, (
        "the engine card must render at the TOP of the Studio: "
        f"header={header}, card={card}, notice={note}, selector={selector}")
    assert view.count("${engineCard}") == 1, "the card renders once, at the top"


def test_the_updates_page_is_gone():
    src = (Path(__file__).resolve().parents[1] /
           "custom_components/nspanel_core/app/www/app.js").read_text()
    assert 'data-v="updates"' not in src, "the Updates nav tab must stay deleted"
    assert "_view_updates" not in src, "_view_updates must stay deleted"
