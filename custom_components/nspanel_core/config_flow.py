"""NSPanel Cockpit — the minimal config flow.

The cockpit needs no configuration data (the broker comes from HA's MQTT
integration) — the flow exists so the integration can be added from the
UI at all. One step, nothing to fill in.
"""
from __future__ import annotations

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult
import voluptuous as vol

from .const import DOMAIN


class NSPanelCoreConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """The minimal flow: add the cockpit, nothing to configure."""

    VERSION = 1

    async def async_step_user(self, user_input=None) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(title="NSPanel Core", data={})
        return self.async_show_form(step_id="user", data_schema=vol.Schema({}))
