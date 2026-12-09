"""P403 (the user: "split the update process in 2... 1 for the
integration and the other for panel app (graphics)... 1 will be updated
via Marketplace and 2 via integration" — clarified: the PANEL ENGINE,
the big numerous-files part): the engine (nxwright + nxwright_firmware +
hmi_kit + tft) lives under engine/ and has its OWN update channel — the
integration's bulk swap. The Marketplace zip EXCLUDES the engine (the
copy drops 562 -> 225 files); the release publishes the engine bundle +
its manifest + the stable zip alias for the self-update."""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def test_the_engine_lives_under_engine():
    base = REPO / "custom_components" / "nspanel_core"
    for d in ("nxwright", "nxwright_firmware", "hmi_kit", "tft"):
        assert (base / "engine" / d).exists(), d
    assert (base / "nxwright").exists() is False
    assert (base / "hmi_kit").exists() is False
    manifest = json.loads((base / "engine" / "manifest.json").read_text())
    assert manifest.get("version"), "the engine carries its own version"


def test_the_marketplace_zip_excludes_the_engine():
    """The release zip is built with the engine exclusion — the Marketplace
    copy is ~225 files instead of 562."""
    script = (REPO / "scripts" / "release_app.sh").read_text()
    assert ":(exclude)custom_components/nspanel_core/engine*" in script
    assert "nspanel_core_engine-" in script      # the engine bundle asset
    assert "engine-manifest.json" in script      # the version probe asset
    assert "nspanel_core.zip" in script          # the stable alias


def test_the_self_update_preserves_the_engine():
    src = (REPO / "custom_components" / "nspanel_core" / "services.py").read_text()
    # the engine rides across the swap (one rename, no copies)
    assert 'os.path.join(component_dir, "engine")' in src
    assert 'os.path.join(staging, "engine")' in src
    assert "os.rename(engine_src, engine_dst)" in src


def test_the_engine_update_is_validate_gated():
    src = (REPO / "custom_components" / "nspanel_core" / "services.py").read_text()
    assert "the engine bundle version mismatch" in src
    assert "no nxwright" in src  # the truncated bundle never swaps


def test_the_engine_endpoints_exist():
    src = (REPO / "custom_components" / "nspanel_core" / "dashboard.py").read_text()
    assert "EngineStatusView" in src and "/api/engine_status" in src
    assert "EngineUpdateView" in src and "/api/engine_update" in src


def test_the_boot_restores_a_missing_engine():
    src = (REPO / "custom_components" / "nspanel_core" / "manager.py").read_text()
    assert "The panel engine restored from the release" in src


def test_the_header_has_both_channels():
    t = (REPO / "custom_components" / "nspanel_core" / "engine" / "ui" / "templates" /
         "index_htmx.html").read_text()
    assert "Update integration" in t
    assert "Update panel engine" in t
    assert "engineSelfUpdate" in t


def test_no_stale_engine_path_references():
    """The production code must resolve the engine paths through engine/."""
    import subprocess
    bad = subprocess.run(
        ["grep", "-rn", '-e "nspanel_core/nxwright"', '-e \'hmi_kit"\\)$\'',
         str(REPO / "custom_components"), "--include=*.py"],
        capture_output=True, text=True).stdout
    # (the fixtures above may still legitimately mention engine/)
    for line in bad.splitlines():
        assert "engine/" in line or "engine\\\\" in line, line


def test_the_stale_same_version_engine_refreshes():
    """P407 (the live trap): the runtime engine said 0.4.4 but its UI files
    predated the fixes — the version-equal compare never refreshed it. The
    refresh is driven by the CONTENT fingerprint (the version-guarded: a
    NEWER downloaded engine is never reverted)."""
    src = (REPO / "custom_components" / "nspanel_core" / "manager.py").read_text()
    assert "engine_fingerprint" in src
    assert "content_drift" in src
    assert "version_is_newer" in src
    services = (REPO / "custom_components" / "nspanel_core" / "services.py").read_text()
    assert "def engine_fingerprint" in services


def test_the_engine_update_resets_the_render_cache():
    """The engine swap replaces the UI files IN PLACE (the same dir path) —
    the Jinja env/template cache must be dropped or the studio serves the
    OLD templates forever."""
    src = (REPO / "custom_components" / "nspanel_core" / "dashboard.py").read_text()
    assert "def reset_render_cache" in src
    upd = src[src.find("class EngineUpdateView"):]
    assert "reset_render_cache()" in upd
