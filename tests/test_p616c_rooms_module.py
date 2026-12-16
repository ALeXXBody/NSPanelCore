"""P616c/P616d: THE ROOMS PAGE GONE — the room create/delete/assign lives
in the panel detail's ROOMS TAB; the rooms are SHARED (a room created on
any panel appears on every panel); creating a room AUTO-ASSIGNS the panel
that created it. RULE-R1's pinning tests."""
from pathlib import Path


def test_the_rooms_page_is_gone():
    src = (Path(__file__).resolve().parents[1] /
           "custom_components/nspanel_core/app/www/app.js").read_text()
    assert 'data-v="rooms"' not in src, "the Rooms nav tab must stay deleted"
    assert "_view_rooms" not in src, "_view_rooms must stay deleted"


def test_the_rooms_tab_exists_in_the_panel_detail():
    src = (Path(__file__).resolve().parents[1] /
           "custom_components/nspanel_core/app/www/app.js").read_text()
    assert 'rooms: "Rooms"' in src, "the Rooms tab in the detail's tabs"
    assert "rooms: `" in src, "the rooms pane"
    pane_at = src.index("rooms: `")
    pane = src[pane_at:src.index("settings: `", pane_at)]
    assert "data-roomassign" in pane, "the assign button"
    assert "data-roomdelete" in pane, "the delete button"
    assert "panel(s) in it will be unassigned" in src, "the delete warning"
    assert "Assign this panel" in pane, "the assign wording"
    assert "SHARED between every panel" in pane, "the shared-module wording"


def test_the_assign_writes_the_panel_room():
    src = (Path(__file__).resolve().parents[1] /
           "custom_components/nspanel_core/app/www/app.js").read_text()
    assert "{room_id: parseInt(b.dataset.roomassign, 10)}" in src, (
        "the assign button saves the panel's room_id")


def test_creating_a_room_assigns_the_panel():
    """The user: 'what is the point of creating a new room if you can not
    assign the panel to it' — the creation auto-assigns the panel whose
    settings page created it."""
    src = (Path(__file__).resolve().parents[1] /
           "custom_components/nspanel_core/app/www/app.js").read_text()
    assert "{ room_id: room.id }" in src, (
        "the creation assigns the room to the creating panel")
    assert 'this._view === "detail"' in src, (
        "the auto-assign fires from the panel detail (the Rooms tab)")
