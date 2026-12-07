"""Config flow for TownGas.

The e-service now forces an email one-time code on every new login, so setup is
two steps: credentials, then the code that lands in the owner's inbox. The same
pair of steps backs reauth, because a dead session can only be replaced by
logging in again — which means another code.

Cookies are written into the config entry at the end of setup/reauth; the
coordinator keeps refreshed copies in its own Store on top of that. Entry data is
therefore the seed, not the live value — rewriting core.config_entries every
10 minutes just to rotate a cookie would be needless churn.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .client import (
    SESSION_COOKIE,
    TownGasAuthError,
    TownGasClient,
    TownGasError,
    TownGasOtpRequired,
    dump_cookies,
    load_cookies,
)
from .const import CONF_PASSWORD, CONF_USERNAME, DOMAIN

_LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD,
                               autocomplete="current-password")
        ),
    }
)

STEP_OTP_SCHEMA = vol.Schema(
    {vol.Required("code"): TextSelector(TextSelectorConfig())}
)


def _parse_cookie_string(raw: str) -> dict[str, str]:
    """Parse what a user actually pastes out of DevTools.

    Accepts any of:
        eService.Frontend.Cookie=abc; .AspNetCore.Session=def
        name=abc\nother=def
        {"eService.Frontend.Cookie": "abc", ...}     (a JSON dump)
    Splitting on both ; and newline covers the two common copy formats, and the
    JSON branch covers someone who ran a script instead.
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


class TownGasConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for TownGas."""

    VERSION = 1

    def __init__(self) -> None:
        self._client: TownGasClient | None = None
        self._session: aiohttp.ClientSession | None = None
        self._creds: dict[str, Any] = {}
        self._guid: str | None = None
        self._session_token: str | None = None

    async def _ensure_session(self) -> TownGasClient:
        if self._client is None:
            # Own jar: the flow must not borrow HA's shared cookie jar, or a
            # half-finished login would leak cookies into every other caller.
            self._session = aiohttp.ClientSession(
                cookie_jar=aiohttp.CookieJar(unsafe=True),
                timeout=aiohttp.ClientTimeout(total=45),
            )
            self._client = TownGasClient(self._session)
        return self._client

    async def _cleanup(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None
            self._client = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick how to authenticate.

        Credentials + emailed code is the flow a normal user wants. Pasting the
        browser's own cookies is kept for people who would rather not hand the
        integration their password — it is also the only route that works when
        the login page is mid-change on TownGas's side.
        """
        return self.async_show_menu(
            step_id="user", menu_options=["credentials", "cookies"]
        )

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            client = await self._ensure_session()
            self._creds = dict(user_input)
            try:
                await client.async_login_password(
                    user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
                )
            except TownGasOtpRequired as otp:
                self._guid = otp.guid
                self._session_token = otp.session_token
                info = await client.async_request_otp(otp.guid)
                if not info.get("sent"):
                    errors["base"] = "otp_send_failed"
                else:
                    await self._cleanup()
                    return self.async_show_form(
                        step_id="otp",
                        data_schema=STEP_OTP_SCHEMA,
                        description_placeholders={
                            "email": str(info.get("masked_email") or "已登記電郵"),
                            "minutes": str(info.get("expiry_minutes") or 5),
                        },
                    )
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
                # No OTP needed (a first-ever login): finish straight away.
                return await self._finish()
            finally:
                if not errors:
                    pass

        return self.async_show_form(
            step_id="credentials", data_schema=STEP_USER_SCHEMA, errors=errors
        )

    async def async_step_cookies(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Accept the browser's cookie string instead of a password.

        TownGas's session is entirely cookie-based, so a logged-in browser is
        already carrying everything needed. The user copies the value from
        DevTools → Application → Cookies, or just runs the one-liner in the
        field description.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            raw = str(user_input.get("cookies") or "").strip()
            cookies = _parse_cookie_string(raw)
            if not cookies.get(SESSION_COOKIE):
                # Without the session cookie every data call answers 400 and the
                # failure would look like "wrong password" a step later.
                errors["base"] = "cookie_missing_session"
            else:
                client = await self._ensure_session()
                load_cookies(self._session.cookie_jar, cookies)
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
                    saved = dump_cookies(self._session.cookie_jar)
                    await self._cleanup()
                    return await self._create(data, saved, {})

        return self.async_show_form(
            step_id="cookies",
            data_schema=vol.Schema({vol.Required("cookies"): str}),
            errors=errors,
            # The site address lives in the code, not the translation: hassfest
            # rejects URLs inside strings.json.
            description_placeholders={"site": "https://eservice.towngas.com"},
        )

    async def async_step_otp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Submit the emailed code."""
        errors: dict[str, str] = {}
        if user_input is not None:
            client = await self._ensure_session()
            code = str(user_input["code"]).strip()
            # The site sends "88 - 804392" in some templates; keep digits only.
            digits = "".join(ch for ch in code if ch.isdigit())[-6:]
            try:
                await client.async_verify_otp(
                    self._guid or "", digits, self._session_token or ""
                )
            except TownGasAuthError as err:
                _LOGGER.warning("TownGas 驗證碼被拒：%s", err)
                errors["base"] = "invalid_otp"
            except (TownGasError, aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.warning("TownGas 驗證連線失敗：%s", err)
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("TownGas 驗證未預期錯誤")
                errors["base"] = "unknown"
            else:
                return await self._finish()

        return self.async_show_form(
            step_id="otp",
            data_schema=STEP_OTP_SCHEMA,
            errors=errors,
            description_placeholders={"email": "已登記電郵", "minutes": "5"},
        )

    async def _finish(self) -> ConfigFlowResult:
        """Prove the session works, then create/replace the entry."""
        client = await self._ensure_session()
        try:
            data = await client.async_fetch()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("TownGas 登入後讀取失敗：%s", err)
            await self._cleanup()
            return self.async_show_form(
                step_id="credentials", data_schema=STEP_USER_SCHEMA,
                errors={"base": "cannot_connect"},
            )

        cookies = dump_cookies(self._session.cookie_jar) if self._session else {}
        await self._cleanup()
        return await self._create(data, cookies, self._creds)

    async def _create(self, data, cookies: dict[str, str],
                      creds: dict[str, Any]) -> ConfigFlowResult:
        """Shared tail for both auth routes: identity, uniqueness, entry."""
        await self.async_set_unique_id(data.account, raise_on_progress=False)
        self._abort_if_unique_id_configured()

        entry_data = {
            **creds,
            "account": data.account,
            "cookies": cookies,
        }

        if self.source == "reauth":
            entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
            if entry is not None:
                self.hass.config_entries.async_update_entry(entry, data=entry_data)
                await self.hass.config_entries.async_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_create_entry(title=f"TownGas {data.account}", data=entry_data)

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """A dead session needs a fresh login, which means a fresh code."""
        self._creds = {
            CONF_USERNAME: entry_data.get(CONF_USERNAME, ""),
            CONF_PASSWORD: entry_data.get(CONF_PASSWORD, ""),
        }
        client = await self._ensure_session()
        try:
            await client.async_login_password(
                self._creds[CONF_USERNAME], self._creds[CONF_PASSWORD]
            )
        except TownGasOtpRequired as otp:
            self._guid = otp.guid
            self._session_token = otp.session_token
            info = await client.async_request_otp(otp.guid)
            if info.get("sent"):
                return self.async_show_form(
                    step_id="otp",
                    data_schema=STEP_OTP_SCHEMA,
                    description_placeholders={
                        "email": str(info.get("masked_email") or "已登記電郵"),
                        "minutes": str(info.get("expiry_minutes") or 5),
                    },
                )
            return self.async_abort(reason="otp_send_failed")
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("TownGas 重新驗證失敗：%s", err)
            return self.async_abort(reason="reauth_failed")
        else:
            return await self._finish()
