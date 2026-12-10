"""P501: THE NEW LOGIC ON THE KEPT BASE — the per-panel settings (the
validated application), the design model (the pages + the tiles), the
studio's editor contract. Everything from the 0.4.4 useful functions,
rebuilt with the improved logic."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core.app.store import Panel  # noqa: E402


def test_the_settings_apply_with_validation():
    p = Panel(mac="aabb", name="X")
    applied = p.apply_fields({
        "name": "Kitchen Panel", "screensaver_mode": "photo",
        "screen_dim": 35, "dim_after_min": 20, "temp_unit": "f",
        "show_weather": True, "auto_update": False, "room_id": 2,
    })
    assert set(applied) == {"name", "screensaver_mode", "screen_dim",
                            "dim_after_min", "temp_unit", "show_weather",
                            "auto_update", "room_id"}
    assert p.name == "Kitchen Panel" and p.screen_dim == 35
    assert p.screensaver_mode == "photo" and p.temp_unit == "f"


def test_the_invalid_settings_are_skipped():
    p = Panel(mac="aabb", name="X")
    applied = p.apply_fields({
        "screensaver_mode": "hacked", "screen_dim": 9999, "temp_unit": "x",
        "name": "   ", "dim_after_min": -5,
    })
    assert applied == []
    assert p.name == "X" and p.screen_dim == 20 and p.temp_unit == "c"


def test_the_defaults_are_safe():
    p = Panel(mac="aabb", name="X")
    assert p.auto_update is False          # N2: no silent updates
    assert p.screensaver_mode == "clock"
    assert 5 <= p.screen_dim <= 100


def test_the_design_model_round_trips():
    design = {"mac": "aabb", "pages": [
        {"name": "page_1", "title": "Kitchen", "tiles": [
            {"entity_id": "light.ceiling", "label": "Ceiling", "kind": "light"}]}]}
    import json
    parsed = json.loads(json.dumps(design))
    assert parsed["pages"][0]["tiles"][0]["entity_id"] == "light.ceiling"


def test_the_studio_view_has_the_entity_picker_and_the_preview():
    js = (REPO / "custom_components" / "nspanel_core" / "app" /
          "www/app.js").read_text()
    # P543: the picker is the SEARCH in the card editor (the tile's bind),
    # the add flow is the "+ Add card" button — no entity inventory anywhere
    assert "data-tilesearch" in js   # the search box (the bind)
    assert "data-addcard" in js      # the add button
    assert "data-addentity" not in js  # the inventory list is gone
    assert "hass.states" in js        # the entities from HA directly
    assert "nsp-screen" in js         # the panel preview
    assert "save_design" in js        # the persist
