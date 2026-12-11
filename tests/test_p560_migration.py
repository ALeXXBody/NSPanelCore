def test_the_044_migration_carries_the_panels(tmp_path, monkeypatch):
    """P560: a 0.4.4 user's update MUST carry the panels — the migration
    used to crash on Panel.id (the rewrite's Panel has no numeric id) and
    the app was dead on arrival: nothing registered."""
    import asyncio
    import sys
    from pathlib import Path as _P
    REPO = _P(__file__).resolve().parent.parent
    sys.path.insert(0, str(REPO / "custom_components"))
    from nspanel_core.app.store import AppStore
    from nspanel_core.app.hub import NSPanelCoreApp, AppConfig

    old = {"version": 1, "data": {
        "panels": [{
            "id": 1, "mac": "e465b849a100", "name": "KitchenPanel",
            "model": "sonoff", "version": "0.99.0", "room_id": 0,
            "accepted": True, "denied": False, "screensaver_mode": "with_background",
            "wifi_hostname": "KitchenPanel", "ip_address": "192.168.50.23",
            "firmware_md5": "706a9e9d71321aa1c682216b91f9c136",
            "is_us_panel": False}],
        "rooms": [], "next_id": 2}}

    import nspanel_core.app.store as store_mod
    saved = {}

    class FakeStore:
        def __init__(self, *a, **k):
            pass
        async def async_load(self):
            return saved.get("loaded", old)
        async def async_save(self, data):
            saved["written"] = data

    # P560: the patch goes on the STORE'S OWN binding (store.py imported the
    # storage module's Store at its top — patching the storage module does
    # not reach the already-imported reference)
    monkeypatch.setattr(store_mod, "Store", FakeStore)

    class FakeHass:
        data = {}
        class config:
            config_dir = "."  # the store paths resolve under it
            @staticmethod
            def path(*parts):
                return "/".join(parts)
        @staticmethod
        def async_create_task(coro):
            coro.close()

    app = NSPanelCoreApp.__new__(NSPanelCoreApp)
    app.hass = FakeHass()
    app.config = AppConfig()
    app.unsubs = []
    store = AppStore(FakeHass(), app.config)
    asyncio.run(store.async_load())
    panels = app.config.panels
    assert len(panels) == 1, panels
    kitchen = panels[0]
    assert kitchen.mac == "e465b849a100"
    assert kitchen.name == "KitchenPanel"
    assert kitchen.hostname == "KitchenPanel"
    assert kitchen.ip == "192.168.50.23"
    assert kitchen.accepted is True
    assert kitchen.fw_md5 == "706a9e9d71321aa1c682216b91f9c136"
    assert "written" in saved
    migrated = saved["written"]["data"]["data"] if "data" in saved["written"].get("data", {}) else saved["written"]
    assert migrated["data"]["panels"][0]["mac"] == "e465b849a100"
