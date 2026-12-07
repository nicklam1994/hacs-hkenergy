"""TownGas (Hong Kong) eService client.

The upstream component (thematrixdev/home-assistant-towngas) targets endpoints
that no longer exist — every call now lands on /en/common/ErrorPage. The site was
rebuilt as an ASP.NET app behind Incapsula, with an email-OTP login, so this
client was written against the current flow, observed end to end:

  1. GET  /zh-HK/                                     -> meta[name=csrf-token]
  2. POST /EAccount/Login/SignIn  (LoginID/password)
        {message:"", guid, sessionToken}  when an OTP is needed
        {message:"", csrfToken}           first-ever login, no OTP
  3. POST /EAccount/Login/GetLoginEmailAddress {code:guid}   (masked address)
  4. POST /EAccount/Login/GenerateVerifyCode   {code:guid, language, emailAddress}
  5. POST /EAccount/Login/SignIn  {code:guid, verifyCode, sessionToken, language}
        {message:"", csrfToken}  -> logged in

Session lifetime is 20 minutes and does NOT slide on ordinary requests, but
`GET /Common/RefreshCookies` pushes expiry back to a full 20 minutes and needs
neither a CSRF header nor an XHR header. That is what makes this workable: one
OTP at setup, then a keep-alive poll every 10 minutes, and the session never
expires. Without it every refresh would cost another OTP email.

Data endpoints (POST, form-encoded, need a live session):
  /Common/GetHostedTGAccountAsync    {isSupportL:true} -> ["1000000000"]
  /Common/GetMeterReadingInfoForChat {accountNo, language, isAccountInfo, isHousehold}
  /NewsNotices/GetNewsNoticeAsyncNew {accountNo} -> bill amount, balance, address
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import aiohttp
from yarl import URL

_LOGGER = logging.getLogger(__name__)

BASE = "https://eservice.towngas.com"
PAGE = "/zh-HK/BillingUsage/NewsNotices"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

CSRF_RE = re.compile(r'<meta name="csrf-token" content="([^"]+)"')
MONTH_RE = re.compile(r"(\d{4})\D+(\d{1,2})")


class TownGasError(Exception):
    """Base error."""


class TownGasAuthError(TownGasError):
    """Session or credentials are dead; retrying alone cannot fix it."""


class TownGasOtpRequired(TownGasError):
    """SignIn asked for a one-time code; carries what the OTP step needs."""

    def __init__(self, guid: str, session_token: str) -> None:
        super().__init__("OTP required")
        self.guid = guid
        self.session_token = session_token


@dataclass
class MonthReading:
    """One month of gas use from chartBarList."""

    label: str                      # "2026年11月"
    billing: str                    # "2026/11", "2026/09-10", or "*2026/12"
    mj: float
    estimated: bool
    meter_reading: int | None = None
    avg_temp: float | None = None

    @property
    def sort_key(self) -> tuple[int, int]:
        m = MONTH_RE.search(self.label)
        return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


@dataclass
class TownGasData:
    """Everything one data refresh produced."""

    account: str | None = None
    address: str | None = None
    months: list[MonthReading] = field(default_factory=list)
    latest_actual: MonthReading | None = None
    current_estimate: MonthReading | None = None
    bill_amount: float | None = None
    balance: float | None = None
    bill_due: str | None = None
    autopay: bool = False
    history: list[dict] = field(default_factory=list)


def _f(value: Any) -> float | None:
    """Parse the e-service's numbers, which arrive as strings in places."""
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


class TownGasClient:
    """One client per config entry; it owns its cookie jar."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session
        self._csrf: str | None = None

    # ---------------------------------------------------------------- session

    async def async_prime(self) -> str | None:
        """Load the homepage for WAF cookies + a fresh antiforgery token."""
        async with self._session.get(
            BASE + "/zh-HK/", headers={"user-agent": USER_AGENT},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            html = await resp.text()
        match = CSRF_RE.search(html)
        self._csrf = match.group(1) if match else None
        return self._csrf

    async def _post(self, path: str, data: dict, *, accept: str = "application/json",
                    referer: str = PAGE) -> tuple[int, str]:
        headers = {
            "user-agent": USER_AGENT,
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
            "accept": f"{accept}, text/javascript, */*; q=0.01",
            "origin": BASE,
            "referer": BASE + referer,
        }
        if self._csrf:
            headers["RequestVerificationToken"] = self._csrf
        async with self._session.post(
            BASE + path, data=data, headers=headers, allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=40),
        ) as resp:
            return resp.status, await resp.text()

    async def async_login_password(self, username: str, password: str) -> None:
        """Step 1. Raises TownGasOtpRequired when the site wants a code."""
        await self.async_prime()
        status, body = await self._post(
            "/EAccount/Login/SignIn",
            {"LoginID": username, "password": password, "Language": "zh-HK"},
            referer="/zh-HK/",
        )
        payload = self._json(body)
        if payload is None:
            raise TownGasAuthError(f"登入回應無法解析（HTTP {status}）：{body[:120]}")
        if payload.get("message"):
            raise TownGasAuthError(str(payload["message"]))
        if payload.get("guid"):
            raise TownGasOtpRequired(str(payload["guid"]),
                                     str(payload.get("sessionToken") or ""))
        if payload.get("csrfToken"):
            self._csrf = payload["csrfToken"]
            return
        raise TownGasAuthError(f"登入回應未預期：{body[:160]}")

    async def async_request_otp(self, guid: str, email: str = "") -> dict:
        """Ask the site to email a code. Returns the masked address + expiry."""
        _status, body = await self._post(
            "/EAccount/Login/GetLoginEmailAddress", {"code": guid})
        info = self._json(body) or {}
        need_email = str(info.get("emailVerify", "")).upper() == "Y"
        masked = info.get("value")
        _status, body = await self._post(
            "/EAccount/Login/GenerateVerifyCode",
            {"code": guid, "language": "zh-HK", "emailAddress": email},
        )
        sent = self._json(body) or {}
        return {
            "sent": bool(sent.get("status")),
            "masked_email": masked,
            "need_email": need_email,
            "expiry_minutes": info.get("verifyCodeExpiryMinute"),
            "raw": body[:180],
        }

    async def async_verify_otp(self, guid: str, code: str, session_token: str,
                               email: str = "") -> None:
        """Step 2. Exchanges the emailed code for a session."""
        status, body = await self._post(
            "/EAccount/Login/SignIn",
            {"code": guid, "verifyCode": code, "emailAddress": email,
             "sessionToken": session_token, "language": "zh-HK"},
            referer="/zh-HK/billingUsage/Authentication",
        )
        payload = self._json(body)
        if payload is None:
            raise TownGasAuthError(f"驗證回應無法解析（HTTP {status}）：{body[:120]}")
        if payload.get("message"):
            raise TownGasAuthError(str(payload["message"]))
        if not payload.get("csrfToken"):
            raise TownGasAuthError(f"驗證失敗：{body[:160]}")
        self._csrf = payload["csrfToken"]

    async def async_refresh_session(self) -> bool:
        """Slide the 20-minute session forward. Cheap: plain GET, no CSRF.

        False means the session is already dead, so the caller can raise
        ConfigEntryAuthFailed and HA shows the Re-auth badge.
        """
        try:
            async with self._session.get(
                BASE + "/Common/RefreshCookies",
                headers={"user-agent": USER_AGENT, "referer": BASE + PAGE},
                timeout=aiohttp.ClientTimeout(total=25),
            ) as resp:
                text = (await resp.text()).strip()
                return resp.status == 200 and text.lower().startswith("success")
        except (aiohttp.ClientError, TimeoutError):
            return False

    # ------------------------------------------------------------------ data

    async def async_fetch(self) -> TownGasData:
        """Read account, meter chart and bill. Needs a live session."""
        # A fresh page load also renews the antiforgery token; the one captured
        # at login goes stale and every POST then answers 400 ErrorPage.
        csrf = await self.async_prime()
        if csrf is None:
            raise TownGasAuthError("無法取得 CSRF token（頁面沒有 meta）")

        status, body = await self._post("/Common/GetHostedTGAccountAsync",
                                        {"isSupportL": "true"})
        if status == 400 or body.strip() == "ErrorPage":
            raise TownGasAuthError("帳戶清單被拒（session 失效）")
        accounts = self._json(body)
        if not isinstance(accounts, list) or not accounts:
            # A dead session answers this call with an empty array, not an error
            # and not a 400 — measured: after the 20-minute session lapses, the
            # response is a plain `[]`. Classifying that as a generic failure made
            # the entry sit in setup_retry forever, so every entity disappeared and
            # the owner was never told to re-authenticate.
            raise TownGasAuthError(
                f"帳戶清單為空，session 應已失效：{body[:120]}"
            )
        account = str(accounts[0])

        data = TownGasData(account=account)

        # --- meter readings --------------------------------------------------
        _status, body = await self._post(
            "/Common/GetMeterReadingInfoForChat",
            {"accountNo": account, "language": "zh-HK",
             "isAccountInfo": "true", "isHousehold": "true"},
            accept="text/html",
        )
        chart = self._json(body) or {}
        for row in chart.get("chartBarList") or []:
            billing = str(row.get("strbillingdate") or "").lstrip("*")
            is_estimate_pair = bool(row.get("isEstimateMonth"))
            for idx in (1, 2):
                month = row.get(f"strMonth{idx}")
                mj = _f(row.get(f"consumption{idx}"))
                if not month or not mj:
                    continue
                data.months.append(MonthReading(
                    label=str(month),
                    billing=billing,
                    mj=mj,
                    estimated=is_estimate_pair and idx == 1,
                    meter_reading=int(_f(row.get(f"reading{idx}")) or 0) or None,
                    avg_temp=_f(row.get(f"temperature{idx}")),
                ))
            # The open month carries its forecast in a separate field.
            if is_estimate_pair:
                mj = _f(row.get("predictionConsumption"))
                month = row.get("strPredictionConsumptionMonth") or row.get("strMonth1")
                if mj and month:
                    data.current_estimate = MonthReading(
                        label=str(month), billing=billing, mj=mj, estimated=True,
                    )

        data.months.sort(key=lambda m: m.sort_key)
        actual = [m for m in data.months if not m.estimated]
        data.latest_actual = actual[-1] if actual else None

        if data.current_estimate is None and data.months:
            # No open month flagged: the newest actual is the best answer, and
            # saying so beats inventing a forecast.
            data.current_estimate = data.months[-1]

        data.history = [
            {"month": m.label, "mj": m.mj, "estimated": m.estimated,
             "billing": m.billing}
            for m in data.months
        ]

        # --- bill ------------------------------------------------------------
        _status, body = await self._post("/NewsNotices/GetNewsNoticeAsyncNew",
                                         {"accountNo": account})
        bill = self._json(body) or {}
        data.address = bill.get("gassupplyaddress")
        data.bill_amount = _f(bill.get("payAmt"))
        if data.bill_amount is None:
            data.bill_amount = _f(bill.get("billAmountDue"))
        data.balance = _f(bill.get("currentAccountBalance"))
        due = bill.get("billDueDate")
        data.bill_due = str(due)[:10] if due else None
        data.autopay = str(bill.get("isAutoPay") or "").upper() == "Y"

        return data

    # ----------------------------------------------------------------- utils

    @staticmethod
    def _json(body: str) -> Any:
        try:
            return json.loads(body)
        except (ValueError, TypeError):
            return None


def dump_cookies(jar: Any) -> dict[str, str]:
    """Flatten the cookie jar into {name: value} for persistence.

    Only the values matter across a restart: expiry is a client-side hint and
    the keep-alive poll resets it anyway.
    """
    out: dict[str, str] = {}
    for url in (BASE + "/", "https://towngas.com/"):
        try:
            for name, morsel in jar.filter_cookies(URL(url)).items():
                out[name] = morsel.value
        except Exception:  # noqa: BLE001 - a half-readable jar beats nothing
            continue
    return out


def load_cookies(jar: Any, cookies: dict[str, str]) -> None:
    """Put saved cookies back into a fresh jar."""
    if not cookies:
        return
    jar.update_cookies(cookies, response_url=URL(BASE + "/"))


SESSION_COOKIE = "eService.Frontend.Cookie"


def session_expiry(jar: Any) -> float | None:
    """Epoch seconds when the e-service session cookie expires, or None.

    This is the only trustworthy liveness signal available for free: the
    RefreshCookies endpoint answers "success" whether or not it actually renewed
    anything, so a dead session cannot be told apart from a healthy one by that
    response. The cookie's own expiry can.
    """
    from email.utils import parsedate_to_datetime

    try:
        cookies = jar.filter_cookies(URL(BASE + "/"))
    except Exception:  # noqa: BLE001
        return None
    morsel = cookies.get(SESSION_COOKIE)
    if morsel is None:
        return None
    raw = morsel["expires"]
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw).timestamp()
    except (TypeError, ValueError):
        return None
