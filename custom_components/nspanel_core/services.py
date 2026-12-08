"""P397: the app's OWN self-update — the instant path that bypasses the
Marketplace's per-file copy.

The user's evidence: the Marketplace install takes ~2 minutes REGARDLESS
of the payload (the 1.46MB zip = the same ~2m10s as the 11.5MB one) — the
duration is the PER-FILE copy: 628 files x ~190ms/file on the box's
storage. The other integrations: ~50 files = instant. The fix: the app
updates ITSELF in ONE bulk directory swap:

  1. download the release zip (the small asset) to a temp dir
  2. extract into a STAGING directory next to the live one
  3. RENAME the live dir out, RENAME the staging in (one op each —
     the file count becomes irrelevant)
  4. the reload prompt (the standard: the code loads at the restart)

The service: nspanel_core.update_app. The UI button rides it (the NSPanels
page header)."""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
import urllib.request
import zipfile

import homeassistant.helpers.config_validation as cv
from homeassistant.core import HomeAssistant, ServiceCall
import voluptuous as vol

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SERVICE_UPDATE_APP = "update_app"
SERVICE_UPDATE_ENGINE = "update_panel_engine"

# P403: the STABLE alias asset (release_app.sh uploads the versioned zip
# twice: nspanel_core-<ver>.zip for the Marketplace + nspanel_core.zip —
# latest/download/<fixed-name> always resolves to the newest release).
_LATEST_ASSET = ("https://github.com/ALeXXBody/NSPanelCore/"
                 "releases/latest/download/nspanel_core.zip")
_ENGINE_MANIFEST = ("https://github.com/ALeXXBody/NSPanelCore/"
                    "releases/latest/download/engine-manifest.json")
_APP_MANIFEST = ("https://github.com/ALeXXBody/NSPanelCore/"
                 "releases/latest/download/app-manifest.json")
_ENGINE_ASSET = ("https://github.com/ALeXXBody/NSPanelCore/"
                 "releases/latest/download/nspanel_core_engine.zip")


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register the self-update service."""

    async def _update_app(call: ServiceCall) -> None:
        component_dir = os.path.dirname(__file__)
        await hass.async_add_executor_job(_do_self_update, component_dir)
        _LOGGER.info("NSPanel Core self-update completed - reload the "
                     "integration (or restart HA) to activate the new code")

    hass.services.async_register(
        DOMAIN, SERVICE_UPDATE_APP, _update_app, schema=vol.Schema({}))

    # P403: the PANEL ENGINE channel — the engine (nxwright + the HMI kit +
    # the compiler runtime + the stock TFTs: ~620 files) updates through
    # the integration's own bulk swap, independently of the Marketplace.
    async def _update_engine(call: ServiceCall) -> None:
        component_dir = os.path.dirname(__file__)
        version = await hass.async_add_executor_job(_do_engine_update, component_dir)
        _LOGGER.info("NSPanel Core panel engine updated to %s — the next "
                     "compile uses it (no restart needed)", version)

    hass.services.async_register(
        DOMAIN, SERVICE_UPDATE_ENGINE, _update_engine, schema=vol.Schema({}))


def engine_fingerprint(engine_dir: str) -> str:
    """P407: the CONTENT digest of an engine dir — the version string alone
    cannot catch a stale same-version copy (the live trap: the runtime said
    0.4.4 but its UI files predated the fixes; equal versions = the refresh
    never fired)."""
    import hashlib

    h = hashlib.sha256()
    for root, dirs, files in os.walk(engine_dir):
        dirs.sort()
        for fn in sorted(files):
            fp = os.path.join(root, fn)
            rel = os.path.relpath(fp, engine_dir)
            try:
                with open(fp, "rb") as f:
                    h.update(rel.encode("utf-8"))
                    h.update(f.read())
            except OSError:
                h.update(rel.encode("utf-8"))
    return h.hexdigest()[:16]


def engine_version_at(engine_dir: str) -> str:
    """The manifest version of a GIVEN engine dir (no engine_loc fallback)."""
    import json
    try:
        with open(os.path.join(engine_dir, "manifest.json")) as f:
            return str(json.load(f).get("version", ""))
    except OSError:
        return ""


def engine_version(component_dir: str) -> str:
    """The on-disk engine version (the manifest inside the engine dir)."""
    import json
    from .engine_loc import get_engine_dir
    try:
        with open(os.path.join(get_engine_dir(component_dir),
                               "manifest.json")) as f:
            return str(json.load(f).get("version", ""))
    except OSError:
        return ""  # missing (a Marketplace update removed it) — P403


def latest_app_version() -> str:
    """The newest integration version published on the releases."""
    import json
    with urllib.request.urlopen(_bust(_APP_MANIFEST), timeout=30) as resp:
        return str(json.loads(resp.read().decode("utf-8")).get("version", ""))


def app_version(component_dir: str) -> str:
    """The on-disk integration version (the component manifest)."""
    import json
    try:
        with open(os.path.join(component_dir, "manifest.json")) as f:
            return str(json.load(f).get("version", ""))
    except OSError:
        return ""


def version_is_newer(latest: str, disk: str) -> bool:
    """True when latest > disk (the numeric semver-ish compare)."""
    try:
        lp = [int(x) for x in str(latest).split(".")]
        dp = [int(x) for x in str(disk).split(".")]
    except ValueError:
        return bool(latest and latest != disk)
    n = max(len(lp), len(dp))
    lp += [0] * (n - len(lp))
    dp += [0] * (n - len(dp))
    return lp > dp


def _bust(url: str) -> str:
    """The CDN cache-bust query — the re-released assets under the same
    URL must never serve a stale cached body (P407: the bare URL served
    the OLD engine bundle after the re-upload)."""
    import time
    return f"{url}?v={int(time.time())}"


def latest_engine_version() -> str:
    """The newest engine version published on the releases (a tiny asset)."""
    import json
    with urllib.request.urlopen(_bust(_ENGINE_MANIFEST), timeout=30) as resp:
        return str(json.loads(resp.read().decode("utf-8")).get("version", ""))


def _do_engine_update(component_dir: str) -> str:
    """The engine bulk update (the executor): the same download -> stage ->
    atomic-swap pattern as the self-update, scoped to the engine dir.

    Returns the new engine version. The engine runs as a SUBPROCESS (the
    nxwright compile) — the swap is live for the next compile, no restart."""
    latest = latest_engine_version()
    if not latest:
        raise RuntimeError("the latest engine version is not published")
    current = engine_version(component_dir)
    if current == latest:
        return current  # already current — the UI says so

    # 1. download the engine bundle (one HTTP op)
    tmp_zip = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    try:
        with urllib.request.urlopen(_bust(_ENGINE_ASSET), timeout=300) as resp, \
                open(tmp_zip.name, "wb") as f:
            shutil.copyfileobj(resp, f, 1024 * 1024)

        # 2. extract into a staging dir; the bundle root IS the engine dir
        from .engine_loc import get_engine_dir
        engine_dir = get_engine_dir(component_dir)
        staging = engine_dir + ".staging"
        if os.path.isdir(staging):
            shutil.rmtree(staging)
        os.makedirs(staging)
        with zipfile.ZipFile(tmp_zip.name) as zf:
            zf.extractall(staging)

        # 3. validate: the manifest matches the advertised version and the
        # compiler entry point exists (a truncated/corrupt bundle never swaps)
        import json
        with open(os.path.join(staging, "manifest.json")) as f:
            staged = str(json.load(f).get("version", ""))
        if staged != latest:
            raise RuntimeError(f"the engine bundle version mismatch: {staged} != {latest}")
        if not os.path.isfile(os.path.join(staging, "nxwright", "__main__.py")):
            raise RuntimeError("the engine bundle is incomplete (no nxwright)")

        # 4. the atomic-ish swap: the live engine out, the staging in
        backup = engine_dir + ".old"
        if os.path.isdir(backup):
            shutil.rmtree(backup)
        if os.path.isdir(engine_dir):
            os.rename(engine_dir, backup)
        os.rename(staging, engine_dir)
        if os.path.isdir(backup):
            shutil.rmtree(backup)
        _LOGGER.info("Panel engine swap done: %s -> %s", current or "missing", latest)
        return latest
    finally:
        try:
            os.unlink(tmp_zip.name)
        except OSError:
            pass


def _do_self_update(component_dir: str) -> str:
    """The bulk self-update (executor): download -> stage -> atomic swap.

    Returns the new version string. EVERY heavy step is one bulk
    operation - the file count is irrelevant to the duration."""
    # 1. download the latest release zip (one HTTP op)
    tmp_zip = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    try:
        with urllib.request.urlopen(_bust(_LATEST_ASSET), timeout=120) as resp, \
                open(tmp_zip.name, "wb") as f:
            shutil.copyfileobj(resp, f, 1024 * 1024)
        _LOGGER.info("Self-update: the release zip downloaded (%s bytes)",
                     os.path.getsize(tmp_zip.name))

        # 2. extract into a STAGING dir (one zip pass, no per-file logic)
        staging = component_dir + ".staging"
        if os.path.isdir(staging):
            shutil.rmtree(staging)
        os.makedirs(staging)
        with zipfile.ZipFile(tmp_zip.name) as zf:
            zf.extractall(staging)
        # the zip root: custom_components/nspanel_core -> the staging dir
        inner = os.path.join(staging, "custom_components", "nspanel_core")
        if not os.path.isdir(inner):
            raise RuntimeError("the release zip has an unexpected layout")
        shutil.rmtree(staging)
        os.rename(inner, staging)  # the staging = the new component dir

        # P403: the engine rides ACROSS the swap — the release zip excludes
        # the engine (its own update channel), so move the live engine dir
        # into the staging before the swap (one rename, no copies).
        engine_src = os.path.join(component_dir, "engine")
        engine_dst = os.path.join(staging, "engine")
        if os.path.isdir(engine_src) and not os.path.isdir(engine_dst):
            os.rename(engine_src, engine_dst)

        # 3. the atomic-ish swap: the live dir out, the staging in
        backup = component_dir + ".old"
        if os.path.isdir(backup):
            shutil.rmtree(backup)
        os.rename(component_dir, backup)
        os.rename(staging, component_dir)
        _LOGGER.info("Self-update: the directory swap done")

        # 4. read the new version from the swapped-in manifest
        import json
        with open(os.path.join(component_dir, "manifest.json")) as f:
            return str(json.load(f).get("version", ""))
    finally:
        try:
            os.unlink(tmp_zip.name)
        except OSError:
            pass
