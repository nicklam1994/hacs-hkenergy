"""Coordinator for TownGas.

Two different rhythms, one timer:

  * every 10 minutes  -> GET /Common/RefreshCookies, which slides the 20-minute
    session forward. This is the whole reason the integration can run unattended
    after a single OTP at setup.
  * every 6 hours     -> read the meter chart and the bill. TownGas publishes
    monthly, so anything faster is load on their server for no new information.

Keeping the session alive is what gates everything: if the keep-alive starts
failing, the right answer is to ask the owner for a new OTP, not to keep hammering.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .client import (
    TownGasAuthError,
    TownGasClient,
    TownGasData,
    dump_cookies,
    load_cookies,
    session_expiry,
)
from .const import (
    CONF_COOKIES_AT,
    CONF_DATA_INTERVAL_HOURS,
    CONF_KEEPALIVE_MINUTES,
    DATA_INTERVAL_HOURS,
    DOMAIN,
    KEEPALIVE_MINUTES,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1


def _parse_dt(value: object) -> datetime | None:
    """Parse the ISO timestamps stored in the entry and the Store.

    A missing or malformed stamp returns None, so callers fall back to whichever
    source they can still trust instead of crashing on a hand-edited entry.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt_util.UTC)


class TownGasCoordinator(DataUpdateCoordinator[TownGasData]):
    """Keep the session alive, and read the data when it is worth reading."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._keepalive_minutes = int(
            entry.options.get(CONF_KEEPALIVE_MINUTES, KEEPALIVE_MINUTES)
        )
        self._data_interval_hours = int(
            entry.options.get(CONF_DATA_INTERVAL_HOURS, DATA_INTERVAL_HOURS)
        )
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(minutes=self._keepalive_minutes),
            config_entry=entry,
        )
        self.entry = entry

        # A dedicated session with its own cookie jar: the integration must not
        # share cookies with anything else HA does, and the jar has to be
        # dumpable so the session survives a restart.
        self._session = aiohttp.ClientSession(
            cookie_jar=aiohttp.CookieJar(unsafe=True),
            timeout=aiohttp.ClientTimeout(total=40),
        )
        self.client = TownGasClient(self._session)
        self._store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._last_data: TownGasData | None = None
        self._last_data_at = None
        self._saved_cookies: dict[str, str] = {}
        self._session_expires: float | None = None

    async def async_load_session(self) -> None:
        """Restore cookies saved by the last run.

        Two sources on purpose: the config entry holds the cookies captured at
        setup/reauth (that is all a fresh install has), while the Store holds the
        ones rotated since. The newer one wins — see below.
        """
        stored = await self._store.async_load() or {}
        store_cookies = stored.get("cookies") or {}
        entry_cookies = self.entry.data.get("cookies") or {}

        # The newest session wins, not simply the Store. After a re-authentication
        # the entry holds cookies that are seconds old while the Store still holds
        # the previous, expired jar; preferring the Store threw the fresh login
        # away and the very next read failed with an empty account list — which is
        # why re-authenticating appeared to succeed and then fail immediately.
        if store_cookies and entry_cookies:
            store_at = _parse_dt(stored.get("saved_at"))
            entry_at = _parse_dt(self.entry.data.get(CONF_COOKIES_AT))
            if entry_at is not None and (store_at is None or entry_at >= store_at):
                cookies = entry_cookies
                source = "config entry（較新）"
            else:
                cookies = store_cookies
                source = "store"
        else:
            cookies = entry_cookies or store_cookies
            source = "config entry" if entry_cookies else "store"

        self._saved_cookies = dict(cookies)
        load_cookies(self._session.cookie_jar, self._saved_cookies)
        self._session_expires = session_expiry(self._session.cookie_jar)
        if self._saved_cookies:
            _LOGGER.debug(
                "TownGas: 還原 %d 個 cookie（來源 %s）", len(self._saved_cookies), source
            )

    async def async_save_session(self) -> None:
        """Persist cookies (and the last data) so a restart does not cost an OTP."""
        cookies = dump_cookies(self._session.cookie_jar)
        if not cookies:
            return
        changed = cookies != self._saved_cookies
        self._saved_cookies = cookies
        payload = {
            "cookies": cookies,
            "saved_at": dt_util.utcnow().isoformat(),
        }
        if self._last_data is not None:
            payload["data"] = {
                "account": self._last_data.account,
                "address": self._last_data.address,
                "history": self._last_data.history,
                "bill_amount": self._last_data.bill_amount,
                "balance": self._last_data.balance,
                "bill_due": self._last_data.bill_due,
                "autopay": self._last_data.autopay,
            }
        await self._store.async_save(payload)
        if changed:
            _LOGGER.debug("TownGas: cookie 已更新並儲存")

    async def async_close_session(self) -> None:
        await self._session.close()

    def _data_is_stale(self) -> bool:
        if self._last_data is None or self._last_data_at is None:
            return True
        age = dt_util.utcnow() - self._last_data_at
        return age >= timedelta(hours=self._data_interval_hours)

    def _session_dead(self) -> bool:
        """True when the session cookie has passed its expiry.

        RefreshCookies answers "success" even when it renews nothing, so its
        response cannot be trusted as a liveness check. The cookie expiry can: if
        the deadline passed without being pushed forward, the session is gone.
        """
        if self._session_expires is None:
            return False
        return time.time() > self._session_expires + 60

    async def _async_update_data(self) -> TownGasData:
        # 1. Keep the session alive. A dead session cannot be revived by polling.
        #
        # RefreshCookies only renews once the remaining life is low, so an
        # occasional "success" that changes nothing is normal, not an error. Only
        # the cookie deadline decides whether the session actually survived.
        # RefreshCookies answers "fail" only when there is no session left to
        # renew — measured: with time remaining it answers "success" whether or
        # not it actually moved the deadline. So a failure here is the earliest
        # honest signal that the session is gone, and it arrives before the
        # account-list call has to be made.
        renewed = await self.client.async_refresh_session()
        expiry = session_expiry(self._session.cookie_jar)
        if expiry is not None:
            self._session_expires = expiry

        # Persist renewed cookies straight away. Saving only on a data read meant
        # a renewal made at 09:00 was still unsaved at a 09:05 restart, so HA
        # reloaded the previous (now expired) jar and the session was lost even
        # though nothing had actually gone wrong.
        if dump_cookies(self._session.cookie_jar) != self._saved_cookies:
            await self.async_save_session()

        if not renewed or self._session_dead():
            # ConfigEntryAuthFailed, not a bare UpdateFailed: only this one makes
            # HA raise the Re-authenticate badge. A plain error left the entry in
            # setup_retry with every entity gone and no way for the owner to know
            # that a fresh OTP was what it wanted.
            raise ConfigEntryAuthFailed(
                "TownGas session 已失效，請在 HA 重新驗證（煤氣同一時間只允許一個"
                "登入，重新驗證前請勿在網頁或其他工具登入同一帳戶）"
            )

        # 2. Read the data only when it is worth reading, and reuse the previous
        #    snapshot otherwise so entities never flap to unknown between reads.
        if not self._data_is_stale() and self._last_data is not None:
            return self._last_data

        try:
            data = await self.client.async_fetch()
        except TownGasAuthError as err:
            # Includes the empty-account-list case, which is how a lapsed session
            # actually presents itself.
            raise ConfigEntryAuthFailed(str(err)) from err
        except Exception as err:  # noqa: BLE001
            if self._last_data is not None:
                # Keep serving the last good numbers rather than blanking the UI
                # because one request timed out.
                _LOGGER.warning("TownGas 讀取失敗，沿用上次資料：%s", err)
                return self._last_data
            raise UpdateFailed(f"讀取失敗：{err}") from err

        self._last_data = data
        self._last_data_at = dt_util.utcnow()
        await self.async_save_session()

        # Rebuild the long-term counter from the published months. Done here rather
        # than once at setup so a corrected month is picked up on the next read.
        from .statistics import async_import_towngas_statistics

        await async_import_towngas_statistics(self.hass, data)
        _LOGGER.debug("TownGas: 已更新 %d 個月資料，賬單 %s",
                      len(data.months), data.bill_amount)
        return data

    @callback
    def async_note_login(self) -> None:
        """Called right after a fresh OTP login so the snapshot is re-read."""
        self._last_data_at = None
