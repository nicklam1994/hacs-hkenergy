"""Config flow for HK Energy.

One integration, two utilities, each keeping its own credentials and its own
entry. Step 1 is a service menu; everything after that belongs to the chosen
service, which is why the steps are namespaced (`clp_*`, `towngas_*`) rather than
shared — the two authenticate in genuinely different ways and a shared form would
have to lie about that.

CLP offers paste-tokens (the only route CLP's gateway leaves open to a server) and
account+password+OTP. TownGas offers account+password+emailed-code and paste
browser-cookies. Both are explained in the README.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_NAME
from homeassistant.util import dt as dt_util
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .clp.const import (
    CONF_COMBINED_TOKENS,
    DEFAULT_NAME,
    parse_combined_tokens,
)
from .clp.flow_helpers import (
    CONF_ACCESS_TOKEN,
    CONF_REFRESH_TOKEN,
    _build_options_schema,
    _build_setup_schema,
    _build_tokens_schema,
    _normalize_token,
    _validate_access_token,
)
from .clp.login import (
    ClpLoginBlocked,
    ClpLoginClient,
    ClpLoginError,
    ClpLoginOtpRequired,
)
from .const import (
    CONF_ACCOUNT,
    CONF_COOKIES,
    CONF_PASSWORD,
    CONF_REMEMBER,
    CONF_SERVICE,
    DOMAIN,
    SERVICE_CLP,
    SERVICE_TOWNGAS,
)
from .towngas.client import (
    SESSION_COOKIE,
    TownGasAuthError,
    TownGasClient,
    TownGasError,
    TownGasOtpRequired,
    dump_cookies,
    load_cookies,
)
from .towngas.const import (
    CONF_COOKIES_AT,
    CONF_DATA_INTERVAL_HOURS,
    CONF_KEEPALIVE_MINUTES,
    DATA_INTERVAL_HOURS,
    KEEPALIVE_MINUTES,
    MAX_DATA_INTERVAL_HOURS,
    MAX_KEEPALIVE_MINUTES,
    MIN_DATA_INTERVAL_HOURS,
    MIN_KEEPALIVE_MINUTES,
)
from .towngas.const import (
    CONF_PASSWORD as TG_PASSWORD,
)
from .towngas.const import (
    CONF_USERNAME as TG_USERNAME,
)

_LOGGER = logging.getLogger(__name__)

STEP_CREDENTIALS = vol.Schema(
    {
        vol.Required(CONF_ACCOUNT): TextSelector(
            TextSelectorConfig(autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD,
                               autocomplete="current-password")
        ),
    }
)

STEP_OTP = vol.Schema({vol.Required("code"): TextSelector(TextSelectorConfig())})


def _parse_cookie_string(raw: str) -> dict[str, str]:
    """Parse whatever the user copied out of DevTools.

    Accepts a `;`-separated string, a newline-separated one, or a JSON dump, since
    those are the three things people actually paste.
    """
    raw = (raw or "").strip()
    if not raw:
        return {}
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return {
                    str(k).strip().lstrip("."): str(v).strip()
                    for k, v in parsed.items() if v
                }
        except (ValueError, TypeError):
            pass
    out: dict[str, str] = {}
    for part in re.split(r"[;\n\r]+", raw):
        if "=" not in part:
            continue
        name, _, value = part.partition("=")
        name = name.strip().lstrip(".")
        value = value.strip()
        if name and value:
            out[name] = value
    return out


class HkEnergyConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pick a utility, then authenticate to it."""

    VERSION = 1

    def __init__(self) -> None:
        self._service: str = ""
        self._pending: dict[str, Any] = {}
        self._creds: dict[str, Any] = {}
        # CLP OTP
        self._login: ClpLoginClient | None = None
        self._clp_account: str = ""
        # TownGas OTP
        self._tg_client: TownGasClient | None = None
        self._tg_session: aiohttp.ClientSession | None = None
        self._tg_guid: str | None = None
        self._tg_session_token: str | None = None
        # What the last OTP send told us, so a resend does not lose the address
        # shown in the form.
        self._tg_masked_email: str | None = None
        self._tg_expiry: int | None = None
        # Line shown above the OTP menu after a resend or a rejected code.
        self._tg_notice: str = ""

    # ------------------------------------------------------------- step 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the utility."""
        return self.async_show_menu(step_id="user", menu_options=["clp", "towngas"])

    # ------------------------------------------------------------- CLP

    async def async_step_clp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._service = SERVICE_CLP
        return self.async_show_menu(
            step_id="clp", menu_options=["clp_tokens", "clp_credentials"]
        )

    async def async_step_clp_tokens(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            combined = (user_input.get(CONF_COMBINED_TOKENS) or "").strip()
            if combined:
                access_in, refresh_in = parse_combined_tokens(combined)
            else:
                access_in = user_input.get(CONF_ACCESS_TOKEN)
                refresh_in = user_input.get(CONF_REFRESH_TOKEN)

            access, error_key = await _validate_access_token(token=access_in, timeout=30)
            if not access:
                errors["base"] = error_key
            else:
                refresh, refresh_error = _normalize_token(refresh_in)
                if not refresh:
                    errors["base"] = refresh_error
                else:
                    self._pending[CONF_ACCESS_TOKEN] = access
                    self._pending[CONF_REFRESH_TOKEN] = refresh
                    if self.source == "reauth":
                        # Re-auth only replaces the token pair. The tariff options
                        # already live in the entry, and walking the setup form
                        # again would overwrite them with its defaults.
                        entry = self.hass.config_entries.async_get_entry(
                            self.context["entry_id"]
                        )
                        name = (
                            (entry.data.get(CONF_NAME) if entry else None)
                            or DEFAULT_NAME
                        )
                        return await self._create_entry(
                            name,
                            {
                                CONF_NAME: name,
                                CONF_ACCESS_TOKEN: access,
                                CONF_REFRESH_TOKEN: refresh,
                                CONF_SERVICE: SERVICE_CLP,
                            },
                        )
                    return await self.async_step_clp_options()

        return self.async_show_form(
            step_id="clp_tokens", data_schema=_build_tokens_schema({}), errors=errors
        )

    async def async_step_clp_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Account + password. CLP usually blocks this from a server."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._clp_account = (user_input.get(CONF_ACCOUNT) or "").strip()
            password = user_input.get(CONF_PASSWORD) or ""
            if not self._clp_account or not password:
                errors["base"] = "credentials_incomplete"
            else:
                try:
                    async with ClpLoginClient() as client:
                        access, refresh = await client.async_login_password(
                            self._clp_account, password
                        )
                except ClpLoginBlocked as err:
                    _LOGGER.warning("CLP 阻擋程式化登入：%s", err)
                    # Not "invalid_auth": the password was never checked, so
                    # saying otherwise would send the user to reset a fine password.
                    errors["base"] = "clp_blocked"
                except ClpLoginOtpRequired as challenge:
                    # CLP accepted the password and wants an emailed code. Keep the
                    # client open so the OTP step can reuse its session.
                    self._login = ClpLoginClient()
                    await self._login.__aenter__()
                    try:
                        await self._login.async_request_otp(str(challenge))
                    except ClpLoginError as err:
                        _LOGGER.warning("CLP OTP 派發失敗：%s", err)
                        errors["base"] = "cannot_connect"
                    else:
                        return self.async_show_form(
                            step_id="clp_otp",
                            data_schema=STEP_OTP,
                            description_placeholders={
                                "email": "已登記電郵",
                                "minutes": "5",
                            },
                        )
                except ClpLoginError as err:
                    _LOGGER.warning("CLP 帳密登入失敗：%s", err)
                    errors["base"] = "invalid_auth"
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("CLP 帳密登入未預期錯誤")
                    errors["base"] = "unknown"
                else:
                    self._pending[CONF_ACCESS_TOKEN] = access
                    self._pending[CONF_REFRESH_TOKEN] = refresh
                    return await self.async_step_clp_options()

        return self.async_show_form(
            step_id="clp_credentials", data_schema=STEP_CREDENTIALS, errors=errors
        )

    async def async_step_clp_otp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            code = str(user_input.get("code") or "")
            digits = "".join(ch for ch in code if ch.isdigit())[-6:]
            if self._login is None:
                return await self.async_step_clp_credentials()
            try:
                access, refresh = await self._login.async_verify_otp(
                    self._clp_account, digits
                )
            except ClpLoginBlocked as err:
                _LOGGER.warning("CLP 阻擋 OTP 驗證：%s", err)
                errors["base"] = "clp_blocked"
            except ClpLoginError as err:
                _LOGGER.warning("CLP OTP 驗證失敗：%s", err)
                errors["base"] = "invalid_otp"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("CLP OTP 驗證未預期錯誤")
                errors["base"] = "unknown"
            else:
                await self._login.__aexit__(None, None, None)
                self._login = None
                self._pending[CONF_ACCESS_TOKEN] = access
                self._pending[CONF_REFRESH_TOKEN] = refresh
                return await self.async_step_clp_options()

        return self.async_show_form(
            step_id="clp_otp", data_schema=STEP_OTP, errors=errors
        )

    async def async_step_clp_options(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            access = self._pending.get(CONF_ACCESS_TOKEN)
            refresh = self._pending.get(CONF_REFRESH_TOKEN)
            if not access or not refresh:
                return await self.async_step_clp_tokens()

            name = (user_input.get(CONF_NAME) or "").strip() or DEFAULT_NAME
            data = {
                **user_input,
                CONF_NAME: name,
                CONF_ACCESS_TOKEN: access,
                CONF_REFRESH_TOKEN: refresh,
                CONF_SERVICE: SERVICE_CLP,
            }
            return await self._create_entry(name, data)

        return self.async_show_form(
            step_id="clp_options", data_schema=_build_setup_schema({}), errors={}
        )

    # --------------------------------------------------------- TownGas

    async def async_step_towngas(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._service = SERVICE_TOWNGAS
        return self.async_show_menu(
            step_id="towngas",
            menu_options=["towngas_credentials", "towngas_cookies"],
        )

    async def _tg_ensure_client(self) -> TownGasClient:
        if self._tg_client is None:
            self._tg_session = aiohttp.ClientSession(
                cookie_jar=aiohttp.CookieJar(unsafe=True),
                timeout=aiohttp.ClientTimeout(total=45),
            )
            self._tg_client = TownGasClient(self._tg_session)
        return self._tg_client

    async def _tg_cleanup(self) -> None:
        if self._tg_session is not None:
            await self._tg_session.close()
            self._tg_session = None
            self._tg_client = None

    async def async_step_towngas_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            client = await self._tg_ensure_client()
            creds = {
                TG_USERNAME: user_input[TG_USERNAME],
                TG_PASSWORD: user_input[TG_PASSWORD],
            }
            # "Remember" is a stored fact, not a UI convenience: unchecked means
            # the entry keeps no username or password to prefill from.
            self._creds = creds if user_input.get(CONF_REMEMBER, True) else {}
            self._tg_notice = ""
            try:
                await client.async_login_password(
                    user_input[TG_USERNAME], user_input[TG_PASSWORD]
                )
            except TownGasOtpRequired as otp:
                self._tg_guid = otp.guid
                self._tg_session_token = otp.session_token
                info = await client.async_request_otp(otp.guid)
                if not info.get("sent"):
                    errors["base"] = "otp_send_failed"
                else:
                    self._tg_masked_email = str(
                        info.get("masked_email") or "已登記電郵"
                    )
                    self._tg_expiry = int(info.get("expiry_minutes") or 5)
                    return await self.async_step_towngas_otp()
            except TownGasAuthError as err:
                _LOGGER.warning("TownGas 登入被拒：%s", err)
                errors["base"] = "invalid_auth"
            except (TownGasError, aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.warning("TownGas 連線失敗：%s", err)
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("TownGas 未預期錯誤")
                errors["base"] = "unknown"
            else:
                return await self._tg_finish()

        return self.async_show_form(
            step_id="towngas_credentials",
            data_schema=self._tg_credentials_schema(),
            errors=errors,
        )

    def _tg_credentials_schema(self) -> vol.Schema:
        """Credentials form, prefilled from whatever the entry still holds.

        The last checkbox decides whether these are written back into the entry
        at all, so "not remembered" is a real choice and not just a prefilled
        field. A brand-new setup defaults to remembering; after the box has been
        cleared once, the entry has no password left and the box starts empty.
        """
        creds = self._creds or {}
        remembered = bool(creds.get(TG_PASSWORD))
        return vol.Schema(
            {
                vol.Required(
                    TG_USERNAME, default=str(creds.get(TG_USERNAME) or "")
                ): TextSelector(TextSelectorConfig(autocomplete="username")),
                vol.Required(
                    TG_PASSWORD, default=str(creds.get(TG_PASSWORD) or "")
                ): TextSelector(
                    TextSelectorConfig(
                        type=TextSelectorType.PASSWORD,
                        autocomplete="current-password",
                    )
                ),
                vol.Optional(
                    CONF_REMEMBER, default=True if not creds else remembered
                ): BooleanSelector(),
            }
        )

    async def async_step_towngas_otp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The code screen, as a menu so it can carry two extra actions.

        A config-flow form has exactly one submit button. The two things a user
        needs when a code goes wrong — send a new one, go back to the account
        form — therefore sit here as menu options next to "enter the code".
        """
        return self.async_show_menu(
            step_id="towngas_otp",
            menu_options=[
                "towngas_otp_enter",
                "towngas_otp_resend",
                "towngas_credentials",
            ],
            description_placeholders=self._tg_otp_placeholders(),
        )

    def _tg_otp_placeholders(self) -> dict[str, str]:
        return {
            "email": self._tg_masked_email or "已登記電郵",
            "minutes": str(self._tg_expiry or 5),
            "notice": self._tg_notice,
        }

    async def async_step_towngas_otp_enter(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            client = await self._tg_ensure_client()
            code = str(user_input.get("code") or "")
            digits = "".join(ch for ch in code if ch.isdigit())[-6:]
            try:
                await client.async_verify_otp(
                    self._tg_guid or "", digits, self._tg_session_token or ""
                )
            except TownGasAuthError as err:
                _LOGGER.warning("TownGas 驗證碼被拒：%s", err)
                # Straight back to the menu with the verdict in its text: that is
                # where the resend and back options live.
                self._tg_notice = "驗證碼不正確或已過期。\n\n"
                return await self.async_step_towngas_otp()
            except (TownGasError, aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.warning("TownGas 驗證連線失敗：%s", err)
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("TownGas 驗證未預期錯誤")
                errors["base"] = "unknown"
            else:
                return await self._tg_finish()

        return self.async_show_form(
            step_id="towngas_otp_enter",
            data_schema=STEP_OTP,
            errors=errors,
            description_placeholders=self._tg_otp_placeholders(),
        )

    async def async_step_towngas_otp_resend(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Mail a fresh code on the same guid, then land back on the menu."""
        client = await self._tg_ensure_client()
        await self._tg_resend_otp(client)
        return await self.async_step_towngas_otp()

    async def _tg_resend_otp(self, client: TownGasClient) -> None:
        """Ask for another code and record what the menu should say about it.

        The guid stays valid; GenerateVerifyCode only refuses once the daily send
        cap is hit, which deserves its own sentence rather than silence.
        """
        try:
            info = await client.async_request_otp(self._tg_guid or "")
        except (TownGasError, aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("TownGas 重發驗證碼失敗：%s", err)
            self._tg_notice = "重發驗證碼失敗，請稍後再試。\n\n"
            return
        if not info.get("sent"):
            _LOGGER.warning("TownGas 重發驗證碼被拒：%s", info.get("raw"))
            self._tg_notice = "重發驗證碼失敗（可能已達每日發送上限）。\n\n"
            return
        if info.get("masked_email"):
            self._tg_masked_email = str(info["masked_email"])
        if info.get("expiry_minutes"):
            self._tg_expiry = int(info["expiry_minutes"])
        self._tg_notice = "已重新發送新驗證碼。\n\n"

    async def async_step_towngas_cookies(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Take the browser's own cookies instead of a password."""
        errors: dict[str, str] = {}
        if user_input is not None:
            cookies = _parse_cookie_string(str(user_input.get(CONF_COOKIES) or ""))
            if not cookies.get(SESSION_COOKIE):
                # Without the session cookie every data call answers 400 and the
                # failure would otherwise surface later as "wrong password".
                errors["base"] = "cookie_missing_session"
            else:
                client = await self._tg_ensure_client()
                load_cookies(self._tg_session.cookie_jar, cookies)
                try:
                    data = await client.async_fetch()
                except TownGasAuthError:
                    errors["base"] = "cookie_invalid"
                except (TownGasError, aiohttp.ClientError, TimeoutError):
                    errors["base"] = "cannot_connect"
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("TownGas cookie 匯入未預期錯誤")
                    errors["base"] = "unknown"
                else:
                    saved = dump_cookies(self._tg_session.cookie_jar)
                    await self._tg_cleanup()
                    return await self._tg_create(data, saved, {})

        return self.async_show_form(
            step_id="towngas_cookies",
            data_schema=vol.Schema({vol.Required(CONF_COOKIES): str}),
            errors=errors,
            description_placeholders={"site": "https://eservice.towngas.com"},
        )

    async def _tg_finish(self) -> ConfigFlowResult:
        client = await self._tg_ensure_client()
        try:
            data = await client.async_fetch()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("TownGas 登入後讀取失敗：%s", err)
            await self._tg_cleanup()
            return self.async_show_form(
                step_id="towngas_credentials",
                data_schema=self._tg_credentials_schema(),
                errors={"base": "cannot_connect"},
            )
        cookies = dump_cookies(self._tg_session.cookie_jar) if self._tg_session else {}
        await self._tg_cleanup()
        return await self._tg_create(data, cookies, self._creds)

    async def _tg_create(
        self, data, cookies: dict[str, str], creds: dict[str, Any]
    ) -> ConfigFlowResult:
        entry_data = {
            **creds,
            CONF_ACCOUNT: data.account,
            CONF_COOKIES: cookies,
            # Stamped so the coordinator can tell these cookies are newer than
            # whatever the Store still holds from the session being replaced.
            CONF_COOKIES_AT: dt_util.utcnow().isoformat(),
            CONF_SERVICE: SERVICE_TOWNGAS,
        }
        return await self._create_entry(f"TownGas {data.account}", entry_data)

    # ------------------------------------------------------------ shared

    async def _create_entry(self, title: str, data: dict[str, Any]) -> ConfigFlowResult:
        """Set the unique id, honour reauth, and create the entry.

        The unique id is namespaced by service so a CLP account number and a
        TownGas account number can never collide.
        """
        identifier = data.get(CONF_ACCOUNT) or data.get(CONF_NAME) or title
        await self.async_set_unique_id(
            f"{data.get(CONF_SERVICE)}:{identifier}", raise_on_progress=False
        )

        if self.source == "reauth":
            # Deliberately before any `_abort_if_unique_id_configured()` call:
            # that helper aborts whenever *any* entry already owns the unique id,
            # and in a reauth the entry that owns it is the one being fixed. It
            # aborted every re-authentication with "already_configured" — the
            # flow then ended cleanly, so the entry kept its dead session and
            # the owner only saw "setup failed".
            entry: ConfigEntry | None = self.hass.config_entries.async_get_entry(
                self.context["entry_id"]
            )
            if entry is None:
                return self.async_abort(reason="reauth_failed")
            merged = {**entry.data, **data}
            # Credentials the user chose not to remember must leave the entry,
            # not linger from the previous round.
            if (
                data.get(CONF_SERVICE) == SERVICE_TOWNGAS
                and not self._creds.get(TG_PASSWORD)
            ):
                merged.pop(TG_USERNAME, None)
                merged.pop(TG_PASSWORD, None)
            self.hass.config_entries.async_update_entry(entry, data=merged)
            # Not awaited: the reload aborts in-progress reauth flows (including
            # this one) in its own task, and the flow must be allowed to return
            # `reauth_successful` first. The entry's update listener is not a
            # reliable substitute — a failed entry has already dropped it.
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return self.async_abort(reason="reauth_successful")

        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=title, data=data)

    # ------------------------------------------------------------ reauth

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Re-authenticate whichever utility the entry belongs to."""
        self._service = entry_data.get(CONF_SERVICE, "")
        self._creds = dict(entry_data)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Re-run the entry's own login route, without the service menu.

        CLP entries re-paste tokens; TownGas entries redo password + code. A dead
        session can only be replaced by logging in again, and these are the two
        logins the user originally used.
        """
        if self._service == SERVICE_CLP:
            return await self.async_step_clp_tokens(user_input)
        if self._service == SERVICE_TOWNGAS:
            return await self.async_step_towngas_credentials(user_input)
        return self.async_abort(reason="reauth_failed")

    # ----------------------------------------------------------- options

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return HkEnergyOptionsFlow()


class HkEnergyOptionsFlow(OptionsFlow):
    """Tariff options for CLP; session scheduling for TownGas.

    TownGas has nothing tariff-shaped to configure (billing tiers live at the
    utility), but its two intervals are worth owning: the keep-alive cadence
    decides whether the session renews before it lapses, and the data cadence
    decides how often the bills are re-read. Leaving the gear icon empty was a
    dead end for the user.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        if entry.data.get(CONF_SERVICE) == SERVICE_TOWNGAS:
            return await self.async_step_towngas_options(user_input)
        if entry.data.get(CONF_SERVICE) != SERVICE_CLP:
            return self.async_abort(reason="no_options")

        errors: dict[str, str] = {}
        defaults = {**entry.data, **entry.options}

        if user_input is not None:
            combined = (user_input.get(CONF_COMBINED_TOKENS) or "").strip()
            access_in = (user_input.get(CONF_ACCESS_TOKEN) or "").strip()
            refresh_in = (user_input.get(CONF_REFRESH_TOKEN) or "").strip()
            new_access = new_refresh = None

            if combined:
                access_in, refresh_in = parse_combined_tokens(combined)

            if not errors and (access_in or refresh_in):
                if not access_in or not refresh_in:
                    errors["base"] = "token_format_invalid"
                else:
                    access, error_key = await _validate_access_token(
                        token=access_in, timeout=30
                    )
                    refresh, refresh_error = _normalize_token(refresh_in)
                    if not access:
                        errors["base"] = error_key
                    elif not refresh:
                        errors["base"] = refresh_error
                    else:
                        new_access, new_refresh = access, refresh

            if not errors:
                clean = {
                    k: v
                    for k, v in user_input.items()
                    if k not in (CONF_COMBINED_TOKENS, CONF_ACCESS_TOKEN,
                                 CONF_REFRESH_TOKEN)
                }
                name = (clean.get(CONF_NAME) or "").strip() or DEFAULT_NAME
                clean[CONF_NAME] = name

                if new_access and new_refresh:
                    data = dict(entry.data)
                    data[CONF_ACCESS_TOKEN] = new_access
                    data[CONF_REFRESH_TOKEN] = new_refresh
                    self.hass.config_entries.async_update_entry(entry, data=data)
                return self.async_create_entry(title="", data=clean)

        return self.async_show_form(
            step_id="init",
            data_schema=_build_options_schema(defaults),
            errors=errors,
        )

    async def async_step_towngas_options(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        current = {**entry.data, **entry.options}

        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={
                    CONF_KEEPALIVE_MINUTES: int(user_input[CONF_KEEPALIVE_MINUTES]),
                    CONF_DATA_INTERVAL_HOURS: int(
                        user_input[CONF_DATA_INTERVAL_HOURS]
                    ),
                },
            )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_KEEPALIVE_MINUTES,
                    default=int(current.get(CONF_KEEPALIVE_MINUTES, KEEPALIVE_MINUTES)),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_KEEPALIVE_MINUTES,
                        max=MAX_KEEPALIVE_MINUTES,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="分鐘",
                    )
                ),
                vol.Required(
                    CONF_DATA_INTERVAL_HOURS,
                    default=int(
                        current.get(CONF_DATA_INTERVAL_HOURS, DATA_INTERVAL_HOURS)
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_DATA_INTERVAL_HOURS,
                        max=MAX_DATA_INTERVAL_HOURS,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="小時",
                    )
                ),
            }
        )

        return self.async_show_form(
            step_id="towngas_options",
            data_schema=schema,
            description_placeholders={
                "account": str(current.get(CONF_ACCOUNT) or "—"),
                "username": str(current.get(TG_USERNAME) or "—"),
            },
        )


# Home Assistant resolves the flow class by name; keep the conventional alias so
# the discovery code finds it without guessing at subclasses.
ConfigFlow = HkEnergyConfigFlow
