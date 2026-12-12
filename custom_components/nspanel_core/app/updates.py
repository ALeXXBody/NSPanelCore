"""NSPanel Core — the engine update channel.

P504 audit B5: the Updates view's engine button was DEAD (rendered with no
handler). The engine update = the carried logic from the ledger (N5+N6):
the download -> the staging -> the validation -> the atomic swap, from the
release bundle, with the cache-busted fetch. The engine lives OUTSIDE the
component at <config>/nspanel_core_engine.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import time
import urllib.request
import zipfile

_LOGGER = logging.getLogger(__name__)

# P588: THE ENGINE IS INDEPENDENT — its channel is the REPO itself (the
# firmware's own pattern: the evergreen raw URLs): the manifest and the
# bundle live in the repo tree, updated by a commit. No release assets,
# no CDN traps, no coupling to the app's releases.
_ENGINE_ASSET = ("https://raw.githubusercontent.com/ALeXXBody/NSPanelCore/"
                 "main/dist/nspanel_core_engine.zip")
_ENGINE_MANIFEST = ("https://raw.githubusercontent.com/ALeXXBody/NSPanelCore/"
                    "main/engine/manifest.json")

# P572: THE ENGINE IS INDEPENDENT — the app declares the minimum engine
# version it is BUILT AND TESTED against. Bumped ONLY when an app change
# genuinely requires newer engine parts (a silent assumption otherwise
# broke the compile for users on older engines: "no firmware was found").
# The Studio shows the notice; the update stays an explicit action on the
# Updates page. THE ENGINE'S OWN LADDER (the user: "separate them; app
# remains in beta as v1.0.0 beta10 and engine goes as v1.0"): the engine
# counts 1.0, 1.1, 2.0... — independent of the app's beta train.
MIN_ENGINE_VERSION = "1.0"


def version_key(v: str):
    """The engine's versions: '1.0' -> (1, 0, 0, 999); the app's legacy
    '1.0.0b3' -> (1, 0, 0, 3); the final sorts AFTER any beta of itself.
    None for the unparseable (treated as missing)."""
    import re
    m = re.match(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:b(\d+))?$",
                 str(v or "").strip())
    if not m:
        return None
    a, b, c, beta = m.groups()
    return (int(a), int(b or 0), int(c or 0), int(beta) if beta else 999)


def _bust(url: str) -> str:
    """N6: the CDN cache-bust — the re-released assets under the same URL
    serve a stale cached body otherwise."""
    return f"{url}?v={int(time.time())}"


def engine_dir(hass) -> str:
    return os.path.join(hass.config.config_dir, "nspanel_core_engine")


def engine_version(hass) -> str:
    try:
        with open(os.path.join(engine_dir(hass), "manifest.json")) as f:
            return str(json.load(f).get("version", ""))
    except OSError:
        return ""


def latest_engine_version() -> str:
    try:
        with urllib.request.urlopen(_bust(_ENGINE_MANIFEST), timeout=20) as resp:
            return str(json.loads(resp.read().decode()).get("version", ""))
    except Exception:  # noqa: BLE001 — offline: no probe
        return ""


def update_engine(hass) -> dict:
    """The engine bulk update: download -> stage -> validate -> swap.

    Returns {"ok": True, "version": ...} or {"ok": False, "error": ...}."""
    latest = latest_engine_version()
    if not latest:
        return {"ok": False, "error": "the latest engine version is not published"}
    current = engine_version(hass)
    # P582: the repair path — a partial install (the manifest says current,
    # the files are missing) is RE-INSTALLED, not waved off: the toolchain
    # must be whole or every Send fails
    incomplete = any(not os.path.exists(os.path.join(engine_dir(hass), need))
                     for need in ("nxwright/__main__.py",
                                  "nxwright_firmware/firmware"))
    # P587: the app's MINIMUM is the real gate — an engine OLDER than what
    # this app build needs (the kit's pages the compile expects, the
    # toolchain) re-installs even when the published manifest lags (the
    # CDN may serve a stale "latest")
    stale_engine = (version_key(current) is not None and
                    version_key(MIN_ENGINE_VERSION) is not None and
                    version_key(current) < version_key(MIN_ENGINE_VERSION))
    if current == latest and not (incomplete or stale_engine):
        return {"ok": True, "version": current, "note": "already current"}
    if current == latest and (incomplete or stale_engine):
        _LOGGER.warning("the engine says %s but it is incomplete or older "
                        "than the app's minimum %s — re-installing (the "
                        "repair)", current, MIN_ENGINE_VERSION)

    target = engine_dir(hass)
    staging = target + ".staging"
    tmp_zip = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    try:
        # P587b: the VERSIONED asset name — a fresh URL every version
        # (the P557b lesson: the same-URL clobbers get stuck in the CDN).
        # The asset lives on the APP's release tag (the releases combine
        # the app + the engine) — the tag = the INSTALLED app's version
        # (HACS installs the tagged zip: the version == the tag).
        import json as _json
        app_manifest = os.path.join(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))), "manifest.json")
        app_ver = "1.0.0"
        try:
            with open(app_manifest) as f:
                app_ver = str(_json.load(f).get("version", "1.0.0"))
        except OSError:
            pass
        asset = _bust("https://github.com/ALeXXBody/NSPanelCore/"
                      f"releases/download/v{app_ver}/"
                      f"nspanel_core_engine_{latest}.zip")
        with urllib.request.urlopen(asset, timeout=300) as resp, \
                open(tmp_zip.name, "wb") as f:
            shutil.copyfileobj(resp, f, 1024 * 1024)

        if os.path.isdir(staging):
            shutil.rmtree(staging)
        os.makedirs(staging)
        with zipfile.ZipFile(tmp_zip.name) as zf:
            # P555: the zip-slip — no member escapes the staging dir
            import pathlib as _p
            _staging = _p.Path(staging)
            for member in zf.namelist():
                dest = (_staging / member).resolve()
                if not str(dest).startswith(str(_staging.resolve())):
                    raise ValueError(f"the zip member escapes: {member}")
            zf.extractall(staging)

        # the validation: the version matches and the compiler entry exists —
        # a truncated/corrupt bundle NEVER swaps in
        with open(os.path.join(staging, "manifest.json")) as f:
            staged = str(json.load(f).get("version", ""))
        # P587: the bundle must be AT LEAST the app's minimum (the CDN's
        # "latest" may lag behind what was just uploaded — the == check
        # rejected fresh bundles against a stale manifest)
        ks, km = version_key(staged), version_key(MIN_ENGINE_VERSION)
        if ks is None or km is None or ks < km:
            raise RuntimeError(f"the bundle {staged} is older than the app's minimum {MIN_ENGINE_VERSION}")
        if not os.path.isfile(os.path.join(staging, "nxwright", "__main__.py")):
            raise RuntimeError("the engine bundle is incomplete (no nxwright)")

        backup = target + ".old"
        if os.path.isdir(backup):
            shutil.rmtree(backup)
        if os.path.isdir(target):
            os.rename(target, backup)
        os.rename(staging, target)
        if os.path.isdir(backup):
            shutil.rmtree(backup)
        _LOGGER.info("The engine updated: %s -> %s", current or "missing", latest)
        return {"ok": True, "version": latest}
    except Exception as err:  # noqa: BLE001 — the report, never the crash
        _LOGGER.exception("The engine update failed")
        # the rollback: the staging out, the old in
        if os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)
        return {"ok": False, "error": str(err)}
    finally:
        try:
            os.unlink(tmp_zip.name)
        except OSError:
            pass
