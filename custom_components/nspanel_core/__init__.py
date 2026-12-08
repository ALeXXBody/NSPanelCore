"""The NSPanel Core integration.

A Home Assistant-native replacement for the NSPanel Core add-on: manages
Sonoff NSPanel panels over MQTT using the same protobuf wire protocol the
panels' firmware already speaks, and exposes panel data as native HA entities.

Architecture:
- Panel <-> integration: MQTT, protobuf + JSON (same topics as the add-on)
- Integration <-> HA: event bus (state changes), service calls — no WebSocket
  client, no token, no separate process.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import DOMAIN, PLATFORMS
from .manager import NSPanelCoreManager

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up NSPanel Core from a config entry."""
    # The MQTT integration must be present and configured.
    if "mqtt" not in hass.config.components:
        raise ConfigEntryNotReady("The MQTT integration is required")

    # P208#11: single-instance guard — two entries both answer
    # nspanel/mqttmanager/command and the panels adopt alternating
    # manager addresses every 5 minutes (the accept-flicker symptom).
    existing = hass.data.get(DOMAIN)
    if existing:
        _LOGGER.error(
            "NSPanel Core is already set up (entry %s); refusing a second "
            "instance — two managers answering register requests makes the "
            "panels flip between manager addresses",
            list(existing.keys()),
        )
        raise ConfigEntryNotReady("NSPanel Core is already configured")

    manager = NSPanelCoreManager(hass, entry)
    # P394 (the test instance caught it): the manager MUST be stored
    # BEFORE async_start - the old order (async_start, then store) meant
    # ANY error inside the start (the MQTT client timing at the boot,
    # the discovery conflicts with other integrations) left the manager
    # UNSTORED: every view then died with KeyError('nspanel_core') and
    # the whole UI showed blank cards with "Unknown state!" (the user's
    # screenshot). The degraded start: the store FIRST, then the start
    # wrapped - the app survives any start failure and the panels still
    # render (the state/telemetry arrive with the next cycle).
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager
    # P397: the self-update service — the ONE bulk directory swap that
    # bypasses the Marketplace's per-file copy (the 628-file x ~190ms/file
    # = the user's 2-minute install; the other apps: ~50 files = instant).
    from .services import async_setup_services
    await async_setup_services(hass)
    try:
        await manager.async_start()
        _LOGGER.info("NSPanel Core integration started")
    except Exception as start_err:  # noqa: BLE001 — the degraded start
        _LOGGER.error(
            "NSPanel Core started DEGRADED (%s) - the UI works, the "
            "panel flows will retry; reload the integration after "
            "fixing the cause", start_err)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    manager: NSPanelCoreManager = hass.data[DOMAIN][entry.entry_id]
    await manager.async_stop()

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unload_ok


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)
