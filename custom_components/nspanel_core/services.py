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

_LATEST_ASSET = ("https://github.com/ALeXXBody/NSPanelCore/"
                 "releases/latest/download/nspanel_core.zip")


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register the self-update service."""

    async def _update_app(call: ServiceCall) -> None:
        component_dir = os.path.dirname(__file__)
        await hass.async_add_executor_job(_do_self_update, component_dir)
        _LOGGER.info("NSPanel Core self-update completed - reload the "
                     "integration (or restart HA) to activate the new code")

    hass.services.async_register(
        DOMAIN, SERVICE_UPDATE_APP, _update_app, schema=vol.Schema({}))


def _do_self_update(component_dir: str) -> str:
    """The bulk self-update (executor): download -> stage -> atomic swap.

    Returns the new version string. EVERY heavy step is one bulk
    operation - the file count is irrelevant to the duration."""
    # 1. download the latest release zip (one HTTP op)
    tmp_zip = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    try:
        with urllib.request.urlopen(_LATEST_ASSET, timeout=120) as resp, \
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
