"""Put TownGas's monthly history into long-term statistics.

Home Assistant's Energy dashboard needs a cumulative counter that only goes up.
TownGas publishes one consumption figure per month plus the meter reading at the
time, so the counter can be rebuilt exactly:

  * the meter counts whole units, and one unit is 48 MJ (TownGas's own definition);
  * 13 months of published MJ therefore convert to 13 whole numbers of units;
  * subtracting each month's units from the latest meter reading walks the counter
    backwards, so every row is anchored to a real reading rather than invented.

The rebuild is published to the entity's own statistic every time fresh data
arrives, including a row stamped "now". That last row matters: the recorder keeps
its own running total starting from zero, so without it the imported history ends
above the live value and the chart draws a cliff. Writing the current reading at
the current time makes the imported series and the live series agree.
"""

from __future__ import annotations

import logging
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING

from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

if TYPE_CHECKING:
    # Imported for annotations only: the coordinator imports this module, so a
    # runtime import here would be circular.
    from .coordinator import TownGasData

_LOGGER = logging.getLogger(__name__)

# TownGas: one unit on the meter is 48 MJ of gas.
MJ_PER_METER_UNIT = 48.0

STATISTIC_ID = "sensor.towngas_meter_reading"


def _hour_floor(moment: datetime) -> datetime:
    """Truncate to the top of the hour.

    The recorder rejects any statistics row whose minutes or seconds are not
    zero ("Invalid timestamp: timestamps must be from the top of the hour"), so
    every row goes through here rather than relying on each caller being exact.
    """
    return moment.replace(minute=0, second=0, microsecond=0)


def _month_end(moment: datetime) -> datetime:
    """Last hour of the month `moment` falls in, in local time."""
    first = moment.replace(day=1)
    nxt = (first + timedelta(days=32)).replace(day=1)
    return _hour_floor(
        datetime.combine((nxt - timedelta(days=1)).date(), time(23, 0), first.tzinfo)
    )


def _parse_month(label: str) -> datetime | None:
    """Turn TownGas's `2026年11月` into the first instant of that month."""
    if not label or "年" not in label or "月" not in label:
        return None
    try:
        year = int(label.split("年")[0])
        month = int(label.split("年")[1].split("月")[0])
        return datetime(year, month, 1, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    except (TypeError, ValueError):
        return None


def build_rows(data: TownGasData) -> list[StatisticData]:
    """Rebuild the cumulative meter counter from the published monthly figures.

    Returns [] when the figures cannot be anchored, so a partial or estimated
    series is never published as if it were measured.
    """
    latest = data.latest_actual
    if latest is None or not latest.meter_reading:
        return []

    measured = [
        m
        for m in data.months
        if not m.estimated and m.mj and _parse_month(m.label) is not None
    ]
    if not measured:
        return []

    # Walk backwards from the newest actual reading, subtracting each month's use.
    running = float(latest.meter_reading)
    rows: list[StatisticData] = []
    for month in reversed(measured):
        start = _parse_month(month.label)
        units = month.mj / MJ_PER_METER_UNIT
        rows.append(
            StatisticData(start=_month_end(start), state=running, sum=running)
        )
        running -= units

    rows.reverse()

    # Pin the live value to now, so the recorder's own zero-based running total
    # cannot draw a cliff under the imported history.
    now = _hour_floor(dt_util.utcnow())
    rows.append(
        StatisticData(start=now, state=float(latest.meter_reading),
                      sum=float(latest.meter_reading))
    )
    return rows


async def async_import_towngas_statistics(
    hass: HomeAssistant, data: TownGasData
) -> None:
    """Publish the rebuilt counter. Safe to call on every refresh."""
    rows = build_rows(data)
    if not rows:
        _LOGGER.debug("TownGas: 沒有可用歷史，跳過統計匯入")
        return

    metadata = StatisticMetaData(
        # Required as of HA 2026.6: a metadata blob without mean_type is rejected
        # with "Statistics metadata must specify mean_type" and the import is
        # silently skipped. NONE is correct for a counter that has no mean.
        mean_type=StatisticMeanType.NONE,
        has_mean=False,
        has_sum=True,
        name=None,
        source="recorder",
        statistic_id=STATISTIC_ID,
        unit_class="volume",
        unit_of_measurement="m³",
    )
    try:
        async_import_statistics(hass, metadata, rows)
    except Exception as err:  # noqa: BLE001
        # Statistics are a convenience; a recorder hiccup must not fail the setup.
        _LOGGER.warning("TownGas: 統計匯入失敗（%s），實體仍會正常更新", err)
        return

    _LOGGER.debug(
        "TownGas: 已匯入 %d 個月統計，最新累積 %.0f m³",
        len(rows), rows[-1]["sum"],
    )


def total_units(data: TownGasData) -> float | None:
    """Sum of the published months, in meter units. Used by tests and diagnostics."""
    vals: list[float] = [m.mj for m in data.months if m.mj]
    return sum(vals) / MJ_PER_METER_UNIT if vals else None


__all__ = [
    "MJ_PER_METER_UNIT",
    "STATISTIC_ID",
    "async_import_towngas_statistics",
    "build_rows",
    "total_units",
]
