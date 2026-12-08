"""P401 (the user: "why is STOMP needed?!?" — it wasn't; "HCC doesnt
have a STOMP Server"): the STOMP server is RETIRED. The UI's live data
rides HA's OWN transport now:

- every update fires an HA event-bus event (``nspanel_core_ui`` with
  {topic, message}) — HA fans it out to every connected websocket
  client (the frontend subscribes through HA's own
  ``subscribe_events`` command);
- the last value of every topic is kept here; the frontend fetches it
  through the ``nspanel_core/get_topic`` websocket command (the
  retained-delivery semantics of the old STOMP server);
- the UI's sends arrive through the ``nspanel_core/publish`` websocket
  command, which routes through the same command bridge as before.

No private websocket server, no heartbeats, no CONNECT auth, no
session cookies — HA IS the transport."""
from __future__ import annotations

import logging
from typing import Callable

from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

EVENT_UI_UPDATE = "nspanel_core_ui"


class UIBus:
    """The UI's live data feed over HA's own event bus."""

    def __init__(self, hass: HomeAssistant | None = None) -> None:
        self.hass = hass
        # topic -> last value (the retained-delivery store)
        self.topics: dict[str, str] = {}
        # the UI's sends route through these (the command bridge)
        self.global_callbacks: list[Callable] = []

    def update_topic(self, topic: str, value: str, retain: bool = False) -> None:
        """Store the topic's last value and push it through HA's event bus."""
        self.topics[topic] = value
        if self.hass is not None:
            try:
                self.hass.bus.async_fire(EVENT_UI_UPDATE, {"topic": topic, "message": value})
            except Exception:  # noqa: BLE001 — the bus is best-effort
                _LOGGER.debug("UI event fire failed for %s", topic, exc_info=True)

    def set_retained(self, topic: str, retain: bool = True) -> None:
        """Compatibility with the old call sites: every topic's last value
        is delivered on subscribe, so retain is a no-op flag here."""

    def mirror_mqtt(self, topic: str, payload: str | bytes, retain: bool = False) -> None:
        """The MQTT mirror: the same feed the panels' traffic goes to."""
        if isinstance(payload, (bytes, bytearray)):
            try:
                payload = payload.decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                payload = str(payload)
        self.update_topic(topic, str(payload), retain)

    def attach_global_callback(self, cb: Callable) -> None:
        """A SEND from the UI (the websocket publish command) routes
        through every global callback (the command bridge)."""
        if cb not in self.global_callbacks:
            self.global_callbacks.append(cb)

    def ui_send(self, destination: str, body: str) -> None:
        """A publish from the UI — the same contract the STOMP SEND had."""
        for cb in list(self.global_callbacks):
            try:
                res = cb({"destination": destination, "body": body})
                if hasattr(res, "__await__"):
                    _LOGGER.error("UI send callback must be sync (got a coroutine)")
            except Exception:  # noqa: BLE001 — one bad callback must not kill the rest
                _LOGGER.exception("UI send callback failed for %s", destination)
