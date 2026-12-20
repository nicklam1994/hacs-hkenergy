---
name: hk-energy-clp-token-sync
description: Use when wiring CLP (HK) tokens into Home Assistant hk_energy.
version: 1.0.0
license: MIT
metadata:
  hermes:
    tags:
      - home-assistant
      - hk_energy
      - clp
      - userscript
      - webhook
      - config-flow
---

# CLP token sync for the hk_energy Home Assistant integration

A procedure skill, written so another AI agent can set this up on someone
else's Home Assistant without re-discovering the traps.

## When to use

- The CLP (中電) sensors of the `hk_energy` integration are `unavailable` and the
  CLP config entry says *could not authenticate* / *token cleared*.
- You are adding the "hands-free" re-authentication (browser pushes tokens to
  Home Assistant) on a fresh installation.
- You are debugging why a userscript / bookmarklet push never arrives.

The integration lives at
`https://github.com/nicklam1994/hacs-hkenergy-clp-towngas`
(`custom_components/hk_energy`). The relevant files:

| file | role |
|------|------|
| `custom_components/hk_energy/clp/webhook.py` | per-entry webhook: `hk_energy_clp_` + `sha256("<entry_id>:clp-tokens")[:32]`; validates `act` and writes `access_token`/`refresh_token` into the entry, then reloads |
| `custom_components/hk_energy/clp/setup.py` | registers that webhook **before** the empty-token `ConfigEntryAuthFailed` |
| `custom_components/hk_energy/clp/sensor.py` | `_refresh_access_token`, `_handle_auth_failure` |
| `tools/clp-token-sync.user.js` | Tampermonkey userscript: reads `localStorage.act` / `localStorage.rct` on `clp.com.hk` and POSTs them; `CONFIG.HA_URL` + `CONFIG.WEBHOOK_ID` at the top |
| `docs/CLP_TOKEN_SYNC.md` | user-facing deployment guide (webhook id, bookmarklet, Edge permission, troubleshooting) |

## Background: why a browser is required

CLP's gateway hands a session **only** to a real browser. From a server, every
`/ts1/ms/profile/accountManagement/passwordlesslogin/*` call answers
`{"code":100001,"message":"LR access_token error"}`, and `loginByPassword` is
answered by Akamai with an HTML *Access Denied* page (no browser sensor data).
So *do not try to automate the login itself*. The tokens the signed-in browser
holds in `localStorage` (`act` = access token, `rct` = refresh token, ~2 years)
are the only input a server can accept:

```
clp.com.hk tab (signed in)
  userscript / bookmarklet reads localStorage.act + .rct
      │ POST (JSON or text/plain) or GET ?act=&rct=
      ▼
/api/webhook/hk_energy_clp_<derived id>
      │ _validate_access_token(act)  → CLP  /ts1/ms/profile/accountdetails/myServicesCA
      │ config_entries.async_update_entry(entry, data={..., access_token, refresh_token})
      ▼
async_reload(entry) → sensors live
```

Holding the *refresh* token in the entry is what makes this durable: the
integration's `_refresh_access_token` renews `act` on its own afterwards.

## Deploying the few pieces that are not automatic

1. **Home Assistant side** — nothing to install beyond the integration. On setup
   the log prints (at `WARNING`):
   `CLP token webhook listening: /api/webhook/hk_energy_clp_<32 hex>`.
   Read the id with e.g. `docker logs homeassistant | grep "webhook listening"`,
   or compute it from the entry id
   (`python3 -c 'import hashlib,sys;print("hk_energy_clp_"+hashlib.sha256(f"{sys.argv[1]}:clp-tokens".encode()).hexdigest()[:32])' <entry_id>`
   where the entry id comes from `.storage/core.config_entries`, entry with
   `data.service == "clp"`).
2. **Browser side** — install `tools/clp-token-sync.user.js` in Tampermonkey /
   Violentmonkey, then edit the `CONFIG` block at the top:
   `HA_URL` = how *that browser* reaches HA (LAN IP, mDNS name, or https URL),
   `WEBHOOK_ID` = the id from step 1.
3. **Manifest V3 permission** — in Edge/Chrome, `edge://extensions` → Tampermonkey
   → Details → enable **Allow User Scripts**, then **fully restart the browser**
   (not just reload the page). Without it the script shows *Enabled*, injects
   nothing and logs nothing.
4. Sign in at `https://www.clp.com.hk`; the badge in the corner goes
   `loaded` → `token found, pushing…` → `synced ✓`.
5. Verify on the HA side (see below). Do **not** press *Log out* on the CLP site
   afterwards — logging out revokes the refresh token.

Fallbacks, in order: bookmarklet (same URL with `?act=…&rct=…`, top-level
navigation so mixed-content does not apply), then config flow → **Paste
tokens**.

## Verifying

```bash
# 1. Did the request arrive? (every hit is logged at WARNING, tokens never logged)
grep "CLP token webhook" <ha-config>/home-assistant.log | tail -5
#   -> CLP token webhook hit from <ip> (content-type=…, body=… bytes, act=True, rct=True)

# 2. Are the tokens in the entry?
#    .storage/core.config_entries -> CLP entry data: access_token / refresh_token non-empty

# 3. Are the sensors back?
#    get_states: sensor.clp*, sensor.clp_current_period_consumption, _projected_cost …
#    config_entries/get: "CLP" state == "loaded"
```

A quick probe of the webhook without touching real tokens:

```bash
curl -sS "http://<ha>:8123/api/webhook/<WEBHOOK_ID>"       # 400 missing access_token/refresh_token
```

## Pitfalls (each one cost a session)

- **The webhook id is derived, not stored.** Do not look for it in `entry.data`;
  read it from the log or recompute it.
- **Unknown webhook ids answer `200` with an empty body.** A typo looks like
  success to `curl`; trust the JSON body, or the absence of a log line.
- **Register the webhook before the `ConfigEntryAuthFailed` raise** in
  `clp/setup.py`. If it is registered after, the webhook does not exist in the
  exact state (empty tokens) when it is needed.
- **`fetch()` from an https page to a LAN `http://` URL is blocked as mixed
  content** (`mode:"no-cors"` does not help). Use `GM_xmlhttpRequest` (userscript
  requests are issued by the extension) or a top-level navigation (bookmarklet).
- **Custom-component `INFO` logs are dropped** — HA's default level is WARNING.
  Log diagnostics (webhook arrival) at `WARNING` or they are invisible.
- **Tampermonkey "Enabled" does not mean injected.** On MV3 browsers the
  extension needs the *Allow User Scripts* permission *and* a browser restart.
  A visible on-page badge (not only `console.log`) is the only way to tell
  "script did not run" from "nothing happened".
- **Readable evidence from outside the browser:** Tampermonkey keeps its store
  in plain LevelDB at
  `<Edge/Chrome profile>/Local Extension Settings/<tm-extension-id>/` — script
  records (`@version`, `enabled`, `grant`, `matches`) and config
  (`configMode` 0/50/100, `runtime_content_mode`) can be grepped straight from
  WSL; `misc.global_hints.items.developer_mode` still present means TM still sees
  `chrome.userScripts` as undefined, i.e. nothing is being injected.
- **Re-authentication bugs are silent.** In the config flow, handle
  `self.source == "reauth"` *before* `_abort_if_unique_id_configured()` (that
  helper aborts when any entry owns the unique id — i.e. the very entry being
  repaired), and use `async_schedule_reload` rather than `await async_reload`
  inside the flow (a reload aborts in-progress reauth flows, this one included).
- **Never commit a real `HA_URL` / `WEBHOOK_ID` / account number** into the
  userscript or docs; keep them as `CONFIG` placeholders.

## Related

- `docs/CLP_TOKEN_SYNC.md` — user-facing version of this document.
- `docs/PROJECT_NOTES.md` — measured TownGas session rules and integration
  pitfalls (statistics prefix, entity registry, `step_id` method names).
