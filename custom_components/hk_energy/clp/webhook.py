"""Receive CLP tokens pushed from the user's own browser.

CLP's gateway only hands a token to a real browser (see login.py), so the sign-in
itself cannot be automated from a server. What the server *can* do is receive
the result: a userscript running on clp.com.hk reads the `act` / `rct` keys out
of localStorage and POSTs them here; this module validates the access token
against CLP and writes the pair into the config entry — no F12, no copy/paste.

The webhook id is derived from the entry id rather than stored, so it survives a
re-auth (which rewrites the entry data) and leaves nothing extra in entry.data.
"""

from __future__ import annotations

import hashlib
import json
import logging

from aiohttp import web

from homeassistant.components import webhook
from homeassistant.core import HomeAssistant

from ..const import CONF_ACCESS_TOKEN, CONF_REFRESH_TOKEN, DOMAIN
from .flow_helpers import _normalize_token, _validate_access_token

_LOGGER = logging.getLogger(__name__)

WEBHOOK_PREFIX = "hk_energy_clp_"


def webhook_id_for(entry_id: str) -> str:
    """A stable per-entry webhook id, derived from the entry id."""
    digest = hashlib.sha256(f"{entry_id}:clp-tokens".encode()).hexdigest()
    return WEBHOOK_PREFIX + digest[:32]


def webhook_path_for(entry_id: str) -> str:
    """The path the browser must POST to (HA prefixes /api/webhook/)."""
    return webhook.async_generate_path(webhook_id_for(entry_id))


def _pick(payload: dict, request: web.Request, *names: str) -> str:
    for name in names:
        value = payload.get(name) or request.query.get(name)
        if value:
            return str(value).strip()
    return ""


async def _async_handle(
    hass: HomeAssistant, entry_id: str, request: web.Request
) -> web.Response:
    """Validate the pushed pair and persist it on the CLP entry."""
    raw = await request.text()
    payload = {}
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            # sendBeacon may arrive as text/plain; a query string still works.
            _LOGGER.debug("CLP token webhook: body is not JSON, relying on query")

    access = _pick(payload, request, "access_token", "act")
    refresh = _pick(payload, request, "refresh_token", "rct")
    # Always log the arrival at WARNING: HA's default logger level for custom
    # components is WARNING, so an INFO line is silently dropped — and then
    # "nothing happened in the browser" and "the request never reached HA" look
    # identical from the log.
    _LOGGER.warning(
        "CLP token webhook hit from %s (content-type=%s, body=%d bytes, act=%s, rct=%s)",
        request.remote,
        request.content_type,
        len(raw),
        bool(access),
        bool(refresh),
    )
    if not access or not refresh:
        _LOGGER.warning(
            "CLP token webhook: payload missing act/rct (body[:200]=%r)", raw[:200]
        )
        return web.json_response(
            {"ok": False, "error": "missing access_token/refresh_token"},
            status=400,
        )

    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None:
        return web.json_response({"ok": False, "error": "entry not found"}, status=404)

    token, error = await _validate_access_token(access)
    if not token:
        _LOGGER.warning("CLP token webhook rejected the access token: %s", error)
        return web.json_response({"ok": False, "error": error}, status=400)

    # The browser's localStorage holds `rct` as a JSON envelope
    # ({"data": "<base64 uuid>", ...}), while the API and the refresh call take
    # the bare UUID. The config flow runs _normalize_token on both inputs; the
    # webhook used to store the envelope verbatim, which made
    # /identity/manage/account/refresh_token answer 500 "System exception" the
    # moment the access token expired.
    refresh_token, refresh_error = _normalize_token(refresh)
    if not refresh_token:
        _LOGGER.warning("CLP token webhook: refresh token unusable (%s)", refresh_error)
        return web.json_response({"ok": False, "error": refresh_error}, status=400)

    data = {
        **entry.data,
        CONF_ACCESS_TOKEN: token,
        CONF_REFRESH_TOKEN: refresh_token,
    }
    hass.config_entries.async_update_entry(entry, data=data)
    _LOGGER.info("CLP tokens received via webhook; reloading %s", entry.title)
    await hass.config_entries.async_reload(entry_id)
    return web.json_response({"ok": True})


def async_register_token_webhook(hass: HomeAssistant, entry_id: str) -> None:
    """Register the token-receive webhook for one CLP entry."""
    webhook_id = webhook_id_for(entry_id)

    async def _handler(
        hass_: HomeAssistant, webhook_id_: str, request: web.Request
    ) -> web.Response:
        return await _async_handle(hass_, entry_id, request)

    try:
        webhook.async_register(
            hass,
            DOMAIN,
            "CLP tokens",
            webhook_id,
            _handler,
            allowed_methods=("POST", "GET"),
        )
    except ValueError:
        # Already registered by a previous setup of this entry.
        _LOGGER.debug("CLP token webhook already registered for %s", entry_id)
    else:
        # The URL is what a browser-side helper (tools/clp-token-sync.user.js)
        # needs, and the id is derived, not stored — so the log is where the
        # user reads it. WARNING because custom-component INFO lines are dropped.
        _LOGGER.warning(
            "CLP token webhook listening: %s (paste this id into the userscript CONFIG.WEBHOOK_ID)",
            webhook_path_for(entry_id),
        )


def async_unregister_token_webhook(hass: HomeAssistant, entry_id: str) -> None:
    webhook.async_unregister(hass, webhook_id_for(entry_id))
