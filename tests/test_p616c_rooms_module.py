"""P616c: THE ROOMS PAGE GONE — the room create/delete lives in the panel
settings; the rooms are SHARED (a room created on any panel's settings
page appears on every panel's selector). RULE-R1's pinning tests."""
from pathlib import Path


def test_the_rooms_page_is_gone():
    src = (Path(__file__).resolve().parents[1] /
           "custom_components/nspanel_core/app/www/app.js").read_text()
    assert 'data-v="rooms"' not in src, "the Rooms nav tab must stay deleted"
    assert "_view_rooms" not in src, "_view_rooms must stay deleted"


def test_the_room_module_lives_in_the_panel_settings():
    src = (Path(__file__).resolve().parents[1] /
           "custom_components/nspanel_core/app/www/app.js").read_text()
    # the settings pane carries the room create + the delete next to the selector
    assert 'id="room_add"' in src and 'id="room_del"' in src
    settings_at = src.index('data-f="room_id"')
    add_at = src.index('id="room_add"')
    del_at = src.index('id="room_del"')
    assert settings_at < add_at < del_at + 200, (
        "the room create/delete must ride the settings pane's Room selector")
    # the delete keeps the assigned-panels warning
    assert "panel(s) in it will be unassigned" in src
    # the shared module: the selector reads the GLOBAL rooms list (no per-panel filter)
    sel = src[settings_at - 200:settings_at + 100]
    assert "this._data.rooms.map" in src, "the selector renders the shared rooms list"
