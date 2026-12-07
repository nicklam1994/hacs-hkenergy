"""Sensors for TownGas.

Five figures, each one a number the e-service actually publishes:

  consumption    上一個有實讀的月份用氣量 (MJ)
  projected      本期（未結算）預計用氣量 (MJ)
  bill           應繳金額 (HK$)
  balance        帳戶結餘 (HK$)
  meter_reading  最新錶讀數

No `device_class` on the consumption sensors: HA's GAS class is *volume*
(m³/ft³/CCF/L) and TownGas bills in megajoules, which HA rejects for that class.
The upstream component paired GAS with MJ and would now fail validation.

`meter_reading` is the exception, because the meter counter is a volume meter and
Home Assistant's Energy dashboard only accepts gas in volume units. TownGas states
that one meter unit is 48 MJ of gas, and that is the unit the counter counts in;
HA calls that unit m³. The figure is therefore the meter's own reading, not a
separately measured volume — no MJ→m³ conversion is invented here.

`state_class` is MEASUREMENT rather than TOTAL: a monthly consumption figure is
a reading, not a monotonic counter, and TOTAL would make HA try to treat drops
between months as counter resets.
"""

from __future__ import annotations

import logging

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CURRENCY_DOLLAR, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION, DOMAIN, MANUFACTURER
from .coordinator import TownGasCoordinator

_LOGGER = logging.getLogger(__name__)

MEGAJOULE = "MJ"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the TownGas sensors."""
    coordinator: TownGasCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([
        TownGasConsumptionSensor(coordinator, entry),
        TownGasProjectedSensor(coordinator, entry),
        TownGasBillSensor(coordinator, entry),
        TownGasBalanceSensor(coordinator, entry),
        TownGasMeterSensor(coordinator, entry),
    ])


class TownGasBase(CoordinatorEntity[TownGasCoordinator], SensorEntity):
    """Shared device info, attribution and unique_id wiring."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION

    def __init__(self, coordinator: TownGasCoordinator, entry: ConfigEntry,
                 key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        data = coordinator.data
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="TownGas",
            manufacturer=MANUFACTURER,
            model="eService 帳戶",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://eservice.towngas.com",
            serial_number=data.account if data else None,
        )
    @property
    def _d(self):
        return self.coordinator.data

    @property
    def extra_state_attributes(self) -> dict:
        data = self._d
        if not data:
            return {}
        return {
            "account": data.account,
            "address": data.address,
        }


class TownGasConsumptionSensor(TownGasBase):
    """Last month with an actual meter reading."""

    _attr_translation_key = "consumption"
    _attr_icon = "mdi:fire"
    _attr_native_unit_of_measurement = MEGAJOULE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: TownGasCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "consumption")

    @property
    def native_value(self) -> float | None:
        data = self._d
        if not data or not data.latest_actual:
            return None
        return data.latest_actual.mj

    @property
    def extra_state_attributes(self) -> dict:
        attrs = super().extra_state_attributes
        data = self._d
        if not data:
            return attrs
        latest = data.latest_actual
        attrs.update({
            "month": latest.label if latest else None,
            "billing_period": latest.billing if latest else None,
            "meter_reading": latest.meter_reading if latest else None,
            "average_temperature": latest.avg_temp if latest else None,
            "history": data.history,
        })
        return attrs


class TownGasProjectedSensor(TownGasBase):
    """The open month's forecast, which TownGas labels as an estimate."""

    _attr_translation_key = "projected"
    _attr_icon = "mdi:chart-bell-curve-cumulative"
    _attr_native_unit_of_measurement = MEGAJOULE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: TownGasCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "projected")

    @property
    def native_value(self) -> float | None:
        data = self._d
        if not data or not data.current_estimate:
            return None
        return data.current_estimate.mj

    @property
    def extra_state_attributes(self) -> dict:
        attrs = super().extra_state_attributes
        data = self._d
        if not data or not data.current_estimate:
            return attrs
        cur = data.current_estimate
        attrs.update({
            "month": cur.label,
            "billing_period": cur.billing,
            "is_estimate": cur.estimated,
        })
        return attrs


class TownGasBillSensor(TownGasBase):
    """Amount payable on the current bill."""

    _attr_translation_key = "bill"
    _attr_icon = "mdi:receipt-text"
    _attr_native_unit_of_measurement = CURRENCY_DOLLAR
    _attr_device_class = SensorDeviceClass.MONETARY

    def __init__(self, coordinator: TownGasCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "bill")

    @property
    def native_value(self) -> float | None:
        data = self._d
        return data.bill_amount if data else None

    @property
    def extra_state_attributes(self) -> dict:
        attrs = super().extra_state_attributes
        data = self._d
        if not data:
            return attrs
        attrs.update({
            "due_date": data.bill_due,
            "autopay": data.autopay,
        })
        return attrs


class TownGasBalanceSensor(TownGasBase):
    """Account balance; negative means credit on the account."""

    _attr_translation_key = "balance"
    _attr_icon = "mdi:cash-multiple"
    _attr_native_unit_of_measurement = CURRENCY_DOLLAR
    _attr_device_class = SensorDeviceClass.MONETARY

    def __init__(self, coordinator: TownGasCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "balance")

    @property
    def native_value(self) -> float | None:
        data = self._d
        return data.balance if data else None


class TownGasMeterSensor(TownGasBase):
    """Latest meter reading — a cumulative volume counter.

    This is the one TownGas figure the Energy dashboard can take: a monotonic
    counter in a volume unit. Monthly MJ consumption cannot go there, because
    Home Assistant's gas device class is volume-only.
    """

    _attr_translation_key = "meter_reading"
    _attr_icon = "mdi:meter-gas"
    _attr_device_class = SensorDeviceClass.GAS
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator: TownGasCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "meter_reading")

    @property
    def native_value(self) -> int | None:
        data = self._d
        if not data or not data.latest_actual:
            return None
        return data.latest_actual.meter_reading

    @property
    def extra_state_attributes(self) -> dict:
        attrs = super().extra_state_attributes
        data = self._d
        if data and data.latest_actual:
            attrs["month"] = data.latest_actual.label
        return attrs
