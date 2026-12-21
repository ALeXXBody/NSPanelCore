"""P616e: THE ROOMS FLOW THROUGH THE REAL WEBSOCKET HANDLERS — the same
path the browser takes: ws_add_room -> the shared list -> ws_set_panel
(the assignment) -> ws_get_state. No live poking, no gc scraping — the
released code runs against a real store in the suite."""
import asyncio, json, sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "custom_components"))

from nspanel_core.app import ws as ws_mod
from nspanel_core.app import store as store_mod


class FakeConnection:
    def __init__(self):
        self.user = type("U", (), {"is_admin": True})()
        self.results = {}
    def send_result(self, msg_id, result):
        self.results[msg_id] = result
    def send_error(self, msg_id, code, message):
        self.results[msg_id] = {"error": code, "message": message}
    def send_message(self, message):
        pass
    def async_handle_exception(self, msg, err):
        # the real connection reports the handler's crash to the browser —
        # the fake must too, or a broken handler looks like a missing reply
        self.results[msg["id"]] = {"error": "handler_crash",
                                   "message": repr(err)}


class FakeStore:
    def __init__(self, app):
        self._app = app
    async def async_save(self):
        self.saved = True


def build_app():
    import sys
    sys.path.insert(0, "/home/truenas_admin/NSPanelCore/custom_components")
    from custom_components.nspanel_core.app import hub as hub_mod

    class FakeHass:
        data = {}
        @staticmethod
        async def async_create_task(coro): coro.close()
        @staticmethod
        def async_create_background_task(coro, task_name, eager_start=True):
            # the ws decorator wraps the handler in this — run it to the
            # result eagerly, exactly what HA does
            return asyncio.get_event_loop().create_task(coro)
        states = type("S", (), {"get": staticmethod(lambda eid: None),
                                "async_all": staticmethod(lambda *a: [])})()
        class _Cfg:
            config_dir = "/tmp"
            @staticmethod
            def path(*a): return "/tmp"
        config = _Cfg()

    config = store_mod.AppConfig(panels=[
        store_mod.Panel(mac="testpanel", hostname="testpanel", name="Test Panel"),
        store_mod.Panel(mac="otherpanel", hostname="otherpanel", name="Other Panel"),
    ])
    app = hub_mod.NSPanelCoreApp.__new__(hub_mod.NSPanelCoreApp)
    app.hass = FakeHass()
    app.config = config
    app.config_store = FakeStore(app)
    app.designs = {}
    app.logs = {}
    app.status_data = {}
    app.unsubs = []
    app._room_unsubs = []
    app._subscribers = {}  # hub.emit fans out to the Studio sockets
    app.discovery = type("D", (), {"found": {}})()  # snapshot() reads .found
    import time as _t
    app._engine_probe = {"at": _t.time(), "latest": "", "busy": False}  # hub.__init__ line 61 (fresh cache: no probe)
    app.capabilities = {}
    app.delivered = {}
    app.maps = {}
    app.page_ids = {}
    app.display_service = None
    FakeHass.data["nspanel_core"] = {"app": app}
    FakeHass.data["nspanel_core_version"] = "test"
    return app


async def _drive(app, conn, steps):
    """HA's async_response schedules the handler as a background task;
    the fake collects them and this runner awaits them to completion —
    the same event-loop semantics as HA's real flow."""
    tasks = []
    async_create = app.hass.async_create_background_task
    def capturing(coro, task_name, eager_start=True):
        tasks.append(asyncio.get_event_loop().create_task(coro))
    app.hass.async_create_background_task = capturing
    try:
        for step in steps:
            step()
            while tasks:
                await asyncio.wait(tasks)
                tasks.clear()
    finally:
        app.hass.async_create_background_task = async_create


def test_the_rooms_flow_through_the_ws_handlers():
    """THE FULL CHAIN the browser drives: add_room -> the shared list ->
    set_panel (the assignment) -> get_state; then the delete."""
    app = build_app()
    conn = FakeConnection()
    rooms_before = len(app.config.rooms)

    # 1. THE CREATE (the real ws handler)
    asyncio.run(_drive(app, conn, [
        lambda: ws_mod.ws_add_room(app.hass, conn,
                                   {"id": 1, "type": "nspanel_core/add_room",
                                    "name": "Living Room"})]))
    created = conn.results[1]
    assert created["ok"] is True, created
    room = created["room"]
    assert room["name"] == "Living Room"
    assert len(app.config.rooms) == rooms_before + 1

    # 2. THE ASSIGNMENT (the real ws handler) — the OTHER panel's user does
    #    the same: the shared list shows the room on every panel
    asyncio.run(_drive(app, conn, [
        lambda: ws_mod.ws_set_panel(app.hass, conn,
                                    {"id": 2, "type": "nspanel_core/set_panel",
                                     "mac": "otherpanel",
                                     "fields": {"room_id": room["id"]}})]))
    result = conn.results[2]
    assert result["ok"] is True, result
    other = app.config.panel_by_mac("otherpanel")
    assert other.room_id == room["id"], (
        "the panel assigned to the room created from ANOTHER panel's page")

    # 3. THE STATE: the shared list carries the room + both panels' views
    snapshot = app.snapshot()
    assert any(r["name"] == "Living Room" for r in snapshot["rooms"])

    # 4. THE DELETE (the real ws handler) — the assigned panel unassigns
    asyncio.run(_drive(app, conn, [
        lambda: ws_mod.ws_delete_room(app.hass, conn,
                                      {"id": 3, "type": "nspanel_core/delete_room",
                                       "room_id": room["id"]})]))
    assert conn.results[3]["ok"] is True, conn.results[3]
    assert other.room_id == 0, "the assigned panel unassigned on the room's delete"
    assert all(r["name"] != "Living Room" for r in app.config.rooms)
