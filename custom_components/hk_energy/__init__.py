"""Set up HK Energy — one integration, two utilities.

Each utility is its own config entry, dispatched here by `entry.data["service"]`.
That keeps the failure domains apart (an expired CLP token must not take TownGas
down) while giving the user a single integration to install, configure and see in
the sidebar.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CONF_SERVICE, DOMAIN, SERVICE_CLP, SERVICE_TOWNGAS

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register the CLP tariff-refresh service once, not per entry."""
    # The CLP code registers its own service lazily; nothing to do here, but the
    # hook keeps the door open for cross-service actions later.
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Dispatch to the utility this entry is for."""
    service = entry.data.get(CONF_SERVICE)
    hass.data.setdefault(DOMAIN, {})

    if service == SERVICE_CLP:
        from .clp.setup import async_setup_entry as setup_clp

        ok = await setup_clp(hass, entry)
        hass.data[DOMAIN][entry.entry_id] = {"service": SERVICE_CLP}
        return ok

    if service == SERVICE_TOWNGAS:
        from .towngas.setup import async_setup_entry as setup_towngas

        ok = await setup_towngas(hass, entry)
        hass.data[DOMAIN][entry.entry_id] = {"service": SERVICE_TOWNGAS}
        return ok

    _LOGGER.error(
        "HK Energy: unknown service %r in entry %s", service, entry.entry_id
    )
    return False


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload whichever utility this entry belongs to."""
    service = entry.data.get(CONF_SERVICE)

    if service == SERVICE_CLP:
        from .clp.setup import async_unload_entry as unload_clp

        ok = await unload_clp(hass, entry)
    elif service == SERVICE_TOWNGAS:
        from .towngas.setup import async_unload_entry as unload_towngas

        ok = await unload_towngas(hass, entry)
    else:
        ok = True

    if ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return ok
