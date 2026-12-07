"""Set up the TownGas half of HK Energy."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from ..const import DOMAIN as INTEGRATION_DOMAIN
from .const import DOMAIN
from .coordinator import TownGasCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up TownGas from a config entry."""
    coordinator = TownGasCoordinator(hass, entry)
    await coordinator.async_load_session()

    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryAuthFailed:
        # The session died between runs (e.g. HA was off for a day). Surface
        # ConfigEntryAuthFailed so HA shows Re-authenticate, which restarts the
        # OTP flow — that is the only way back in.
        await coordinator.async_close_session()
        raise
    except Exception as err:  # noqa: BLE001
        await coordinator.async_close_session()
        raise ConfigEntryNotReady(f"TownGas 首次讀取失敗：{err}") from err

    # Kept in both buckets: `towngas` is what the coordinator and its entities
    # look at, `hk_energy` is what the platform dispatcher can see at a glance.
    hass.data.setdefault(INTEGRATION_DOMAIN, {})[entry.entry_id] = coordinator
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload when the entry changes (e.g. after reauth)."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        coordinator: TownGasCoordinator | None = hass.data.get(DOMAIN, {}).pop(
            entry.entry_id, None
        )
        if coordinator is not None:
            await coordinator.async_close_session()
        hass.data.get(INTEGRATION_DOMAIN, {}).pop(entry.entry_id, None)
    return unloaded
