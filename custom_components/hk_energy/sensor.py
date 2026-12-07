"""Sensor platform — one entry point, two utilities.

Both utility modules expose `async_setup_entry(hass, entry, async_add_entities)`,
so this module only has to pick the right one. Keeping the dispatch here (rather
than letting each utility register its own platform) is what lets both live under
a single integration domain without their entity classes colliding.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_SERVICE, SERVICE_CLP, SERVICE_TOWNGAS

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Route to the utility named on the entry."""
    service = entry.data.get(CONF_SERVICE)

    if service == SERVICE_CLP:
        from .clp.sensor import async_setup_entry as setup_clp

        await setup_clp(hass, entry, async_add_entities)
        return

    if service == SERVICE_TOWNGAS:
        from .towngas.sensor import async_setup_entry as setup_towngas

        await setup_towngas(hass, entry, async_add_entities)
        return

    _LOGGER.error("HK Energy: no sensor setup for service %r", service)
