import asyncio
import logging

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import (
    CONF_DOMAIN,
    PLATFORM_DOMAIN,
)
from .webhook import async_register_token_webhook, async_unregister_token_webhook

_LOGGER = logging.getLogger(__name__)


async def _async_cleanup_orphaned_devices(hass: HomeAssistant, entry_id: str) -> None:
    """Remove any devices belonging to this config entry that have no entities."""
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    devices = dr.async_entries_for_config_entry(dev_reg, entry_id)
    for dev in devices:
        entities = er.async_entries_for_device(ent_reg, dev.id)
        if not entities:
            _LOGGER.info(
                "Removing orphaned CLP device without entities: %s (id: %s)",
                dev.name,
                dev.id,
            )
            dev_reg.async_remove_device(dev.id)


async def async_setup(hass: HomeAssistant, config: dict):
    hass.data.setdefault(CONF_DOMAIN, {})

    async def handle_refresh_tariff(call):
        for entry_data in hass.data.get(CONF_DOMAIN, {}).values():
            if isinstance(entry_data, dict):
                sensors = entry_data.get("sensors", [])
                for sensor in sensors:
                    if hasattr(sensor, "async_fetch_monthly_tariff"):
                        await sensor.async_fetch_monthly_tariff(force=True)
                        if getattr(sensor, "hass", None):
                            sensor.async_write_ha_state()
                        for sub in getattr(sensor, "_sub_sensors", []):
                            if getattr(sub, "hass", None):
                                sub.async_write_ha_state()

    # Registered under the integration's own domain, and only once: with several
    # entries (e.g. one CLP plus one TownGas) async_setup still runs only once,
    # but guarding costs nothing and makes re-setup idempotent.
    if not hass.services.has_service(PLATFORM_DOMAIN, "refresh_clp_tariff"):
        hass.services.async_register(
            PLATFORM_DOMAIN, "refresh_clp_tariff", handle_refresh_tariff
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry):
    # Register the token-receive webhook *before* the token check below. The
    # check raises ConfigEntryAuthFailed when the pair is empty, and an empty
    # pair is exactly when the browser has to be able to push a fresh one — a
    # webhook registered after the raise never existed when it was most needed.
    async_register_token_webhook(hass, entry.entry_id)
    if not (entry.data.get("access_token") and entry.data.get("refresh_token")):
        # Nothing to poll without a token, and a sensor that just sits
        # `unavailable` tells the owner nothing. Raising ConfigEntryAuthFailed
        # is what makes HA mark the entry "authentication failed", open the
        # reauth flow and raise the Repairs issue — including on a restart
        # hours after the token was rejected, when the original notification
        # is long gone (persistent notifications do not survive a restart).
        raise ConfigEntryAuthFailed(
            "CLP token 已失效並被清除，請重新驗證（貼上 access_token / refresh_token，"
            "或讓瀏覽器 userscript 自動推送）"
        )
    hass.data.setdefault(CONF_DOMAIN, {})
    hass.data[CONF_DOMAIN][entry.entry_id] = {
        "access_token": entry.data.get("access_token"),
        "refresh_token": entry.data.get("refresh_token"),
        "access_token_expiry_time": entry.data.get("access_token_expiry_time"),
        "token_lock": asyncio.Lock(),
        "sensors": [],
        "options": dict(entry.options),
    }
    # Keep top-level keys for backwards compatibility with any external calls
    hass.data[CONF_DOMAIN]["access_token"] = entry.data.get("access_token")
    hass.data[CONF_DOMAIN]["refresh_token"] = entry.data.get("refresh_token")
    hass.data[CONF_DOMAIN]["access_token_expiry_time"] = entry.data.get("access_token_expiry_time")
    hass.data[CONF_DOMAIN]["token_lock"] = hass.data[CONF_DOMAIN][entry.entry_id]["token_lock"]

    # Register update listener so options flow updates take effect immediately
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
    await _async_cleanup_orphaned_devices(hass, entry.entry_id)
    return True


async def async_unload_entry(hass: HomeAssistant, entry):
    """Unload a config entry."""
    async_unregister_token_webhook(hass, entry.entry_id)
    unload_ok = await hass.config_entries.async_unload_platforms(entry, ["sensor"])
    if unload_ok and CONF_DOMAIN in hass.data:
        hass.data[CONF_DOMAIN].pop(entry.entry_id, None)
    return unload_ok


async def async_reload_entry(hass: HomeAssistant, entry):
    """Reload config entry when options change."""
    domain_data = hass.data.get(CONF_DOMAIN, {}).get(entry.entry_id, {})
    old_options = domain_data.get("options")
    # If options didn't change (e.g. only data/tokens were updated by background refresh), skip reload
    if old_options is not None and old_options == dict(entry.options):
        _LOGGER.debug("Entry data updated (tokens persisted) without options change; skipping reload.")
        return
    await hass.config_entries.async_reload(entry.entry_id)
