"""CLP credential / OTP login attempt.

Why this is a separate module with a lot of caveats
--------------------------------------------------
CLP's website does support signing in with an account plus an emailed one-time
code, and its own JavaScript calls:

    POST https://api.clp.com.hk/ts1/ms/profile/accountManagement/passwordlesslogin/otp
    POST https://api.clp.com.hk/ts1/ms/profile/accountManagement/passwordlesslogin/otpverify
    POST https://api.clp.com.hk/ts1/ms/profile/accountManagement/loginByPassword

Measured from this integration's own environment, none of them can be driven:

  * every /ts1/ms/profile/* call without an existing session answers
        {"code": 100001, "message": "LR access_token error"}
    which is the gateway's blanket refusal, not a missing parameter — so there is
    no call that bootstraps the first token.
  * loginByPassword is additionally answered by Akamai with an HTML
    "Access Denied" page, because the request carries no browser sensor data.

That makes a fully unattended credential login impossible today: the token is
handed out by an identity service that only a real browser can reach. The flow is
kept because the endpoints are real and CLP may change the gate, and because the
error it raises tells the user precisely what to do instead (paste tokens).

Token paste is not a workaround for a missing feature — it is the flow CLP's own
session model leaves open, and a CLP refresh token lasts about two years, so in
practice it is typed once.
"""

from __future__ import annotations

import json
import logging

from curl_cffi.requests import AsyncSession

_LOGGER = logging.getLogger(__name__)

API = "https://api.clp.com.hk"
ORIGIN = "https://www.clp.com.hk"
LOGIN_PAGE = ORIGIN + "/services/en/login"

OTP_REQUEST = "/ts1/ms/profile/accountManagement/passwordlesslogin/otp"
OTP_VERIFY = "/ts1/ms/profile/accountManagement/passwordlesslogin/otpverify"
PASSWORD_LOGIN = "/ts1/ms/profile/accountManagement/loginByPassword"

BROWSER_HEADERS = {
    "Origin": ORIGIN,
    "Referer": LOGIN_PAGE,
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-site",
    "Device-Type": "WEB",
}


class ClpLoginError(Exception):
    """Base error."""


class ClpLoginBlocked(ClpLoginError):
    """CLP's gateway refused the call before it ever looked at the credentials.

    This is the one error worth its own class: it means "stop asking the user for
    their password, it is not the password", and the flow turns it into advice to
    paste tokens instead.
    """


class ClpLoginOtpRequired(ClpLoginError):
    """The account/password pair was accepted and a code has been sent."""

    def __init__(self, message: str = "") -> None:
        super().__init__(message or "OTP required")


def _looks_blocked(status: int, body: str) -> bool:
    """True when the response is the gateway's refusal, not a credential verdict."""
    if "LR access_token error" in body:
        return True
    if status == 403 and "<HTML>" in body.upper():
        return True
    if "Access Denied" in body:
        return True
    return False


def _json(body: str) -> dict:
    try:
        parsed = json.loads(body)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


class ClpLoginClient:
    """One short-lived session per login attempt."""

    def __init__(self, timeout: int = 30) -> None:
        self._timeout = timeout
        self._session: AsyncSession | None = None

    async def __aenter__(self) -> "ClpLoginClient":
        self._session = AsyncSession(impersonate="chrome131")
        # Loading the page first is what a browser does, and it hands out the
        # Akamai cookies (_abck / bm_sz) the XHR carries.
        try:
            await self._session.get(LOGIN_PAGE, timeout=self._timeout)
        except Exception as err:  # noqa: BLE001 - a missing warm-up is not fatal
            _LOGGER.debug("CLP login page warm-up failed: %s", err)
        return self

    async def __aexit__(self, *exc) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _post(self, path: str, payload: dict) -> tuple[int, str]:
        assert self._session is not None
        resp = await self._session.post(
            API + path, json=payload, headers=BROWSER_HEADERS,
            timeout=self._timeout,
        )
        return resp.status_code, resp.text

    async def async_request_otp(self, account: str, channel: str = "EMAIL") -> None:
        """Ask CLP to email a code. Raises ClpLoginBlocked when gated."""
        status, body = await self._post(
            OTP_REQUEST, {"loginName": account, "channel": channel}
        )
        if _looks_blocked(status, body):
            raise ClpLoginBlocked(
                f"CLP 拒絕程式化登入（HTTP {status}）：{_json(body).get('message') or body[:80]}"
            )
        payload = _json(body)
        if payload.get("code") not in (0, "0", None) and payload.get("message"):
            raise ClpLoginError(str(payload["message"]))

    async def async_verify_otp(self, account: str, code: str) -> tuple[str, str]:
        """Exchange the code for (access_token, refresh_token)."""
        status, body = await self._post(
            OTP_VERIFY, {"loginName": account, "otp": code}
        )
        if _looks_blocked(status, body):
            raise ClpLoginBlocked(f"驗證被 CLP 拒絕（HTTP {status}）")
        tokens = self._tokens_from(_json(body))
        if tokens:
            return tokens
        raise ClpLoginError(f"驗證失敗：{body[:140]}")

    async def async_login_password(self, account: str, password: str) -> tuple[str, str]:
        """One-shot password login, for accounts CLP does not challenge.

        Raises ClpLoginOtpRequired when CLP answers with a challenge id instead of
        tokens, so the caller can fall through to the code step rather than
        mis-report a successful password as a failure.
        """
        status, body = await self._post(
            PASSWORD_LOGIN, {"loginName": account, "password": password}
        )
        if _looks_blocked(status, body):
            raise ClpLoginBlocked(f"CLP 拒絕程式化登入（HTTP {status}）")
        payload = _json(body)
        tokens = self._tokens_from(payload)
        if tokens:
            return tokens
        data = payload.get("data")
        challenge = payload.get("guid")
        if not challenge and isinstance(data, dict):
            challenge = data.get("guid")
        if challenge:
            raise ClpLoginOtpRequired(str(challenge))
        raise ClpLoginError(f"登入失敗：{body[:140]}")

    @staticmethod
    def _tokens_from(payload: dict) -> tuple[str, str] | None:
        """Pull the two tokens out of whichever envelope CLP used."""
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        access = (
            data.get("accessToken") or data.get("access_token")
            or data.get("token")
        )
        refresh = data.get("refreshToken") or data.get("refresh_token")
        if access and refresh:
            return str(access), str(refresh)
        return None
