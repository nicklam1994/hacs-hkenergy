# CLP token sync — hands-free re-authentication

CLP's gateway only issues a session to a real browser. Every passwordless / OTP /
password endpoint answers a server with `{"code": 100001, "message": "LR
access_token error"}` (and the password call gets an Akamai *Access Denied* page),
so the integration cannot log in by itself — but it does not have to.

The tokens are already sitting in the browser that did log in:

| key | meaning |
|-----|---------|
| `localStorage.act` | CLP access token (short-lived) |
| `localStorage.rct` | CLP refresh token (about two years) |

The integration exposes a webhook that accepts that pair, validates the access
token against CLP, writes both into the CLP config entry and reloads it. A small
browser-side helper pushes them automatically after sign-in; the manual
**Paste tokens** step in the config flow remains the fallback.

```
clp.com.hk tab (signed in)                     Home Assistant
┌───────────────────────────┐   POST {act,rct}  ┌────────────────────────────────┐
│ userscript / bookmarklet  │ ────────────────▶ │ /api/webhook/hk_energy_clp_…   │
│ reads localStorage act/rct│                   │  ├ validate act against CLP    │
└───────────────────────────┘                   │  ├ write tokens into entry     │
                                                │  └ reload entry → sensors live │
                                                └────────────────────────────────┘
```

## 1. Home Assistant side — nothing to deploy

The webhook is registered whenever a **CLP** config entry is set up (and again
before the "token is empty" check raises `ConfigEntryAuthFailed`, so a broken
entry can still receive a fresh pair). Its id is derived from the entry id, so it
survives re-authentication and nothing extra is stored in the entry.

**Find the webhook id.** After Home Assistant starts, the log contains:

```
WARNING (MainThread) [custom_components.hk_energy.clp.webhook]
CLP token webhook listening: /api/webhook/hk_energy_clp_<32 hex chars> (paste this id …)
```

`WEBHOOK_ID` for the helper scripts is the last path segment, e.g.
`hk_energy_clp_abc123…` — copy it without the `/api/webhook/` prefix.

If you cannot read the log, compute it from the CLP entry id
(`.storage/core.config_entries`, `entry_id` of the entry whose `data.service` is
`clp`):

```bash
python3 -c 'import hashlib,sys; print("hk_energy_clp_"+hashlib.sha256(f"{sys.argv[1]}:clp-tokens".encode()).hexdigest()[:32])' <entry_id>
```

The webhook accepts `POST` (JSON or `text/plain` body) and `GET` (query string):

```bash
# shape check — returns {"ok": false, "error": "missing access_token/refresh_token"}
curl -sS "http://<HA>:8123/api/webhook/<WEBHOOK_ID>"
```

Responses: `200 {"ok": true}` (tokens accepted, entry reloaded) ·
`400 {"ok": false, "error": "missing access_token/refresh_token" | "token_format_invalid" | "<CLP error>"}`.
Every request is logged at `WARNING` (`CLP token webhook hit from <ip> (… act=…, rct=…)`),
so "did the browser actually send it?" is always answerable from the log.

## 2. Browser side — pick one

### A. Tampermonkey userscript (automatic)

file: [`tools/clp-token-sync.user.js`](../tools/clp-token-sync.user.js)

1. Install Tampermonkey (or Violentmonkey) in the browser where you log in to CLP.
2. Create a new script and paste the contents of the file, **or** point the
   extension at the raw GitHub URL.
3. Edit the two lines at the top:

   ```js
   const CONFIG = {
     HA_URL: "http://<HA>:8123",   // whatever reachable URL this browser uses
     WEBHOOK_ID: "hk_energy_clp_…", // from the HA log line above
   };
   ```

4. Enable the extension's user-script permission, or the script is *loaded but
   never injected* and stays silent:
   - **Edge / Chrome (manifest v3):** `edge://extensions` → Tampermonkey →
     **Details** → turn on **Allow User Scripts** (older builds: Developer mode),
     then **fully quit and restart the browser** (the service worker picks the
     permission up on restart, not on reload).
   - Firefox: nothing extra.
5. Open <https://www.clp.com.hk> and sign in. A badge in the bottom-right corner
   shows what is happening:

   | badge | meaning |
   |-------|---------|
   | `loaded` (grey) | script injected, waiting for a token |
   | `no CLP token in localStorage (signed in?)` | page has no `act`/`rct` yet |
   | `token found, pushing…` (blue) | POST in flight |
   | `synced ✓` (green) | HA answered `200 {"ok": true}` |
   | `HA rejected: 400 …` (red) | payload or token refused — see the HA log |
   | `push failed (network?)` (red) | could not reach `HA_URL` |
   | `edit CONFIG first` (red) | `CONFIG` still has the placeholders |

   A pair is pushed once: the localStorage key `ha_clp_sent` remembers a
   fingerprint, so only a *new* login sends again (2-second poll for the SPA
   redirect, also on window focus).
6. Do **not** press "Log out" on the CLP site afterwards — logging out revokes
   the refresh token on CLP's side. Close the tab instead.

Why `GM_xmlhttpRequest` and not `fetch()`: the page is `https://`, the webhook is
usually `http://` on the LAN, and browsers block that as mixed content
(`mode: "no-cors"` does not help). A userscript request is issued by the
extension, so neither mixed-content nor CORS applies — and the status code can be
read back. The `@connect *` line lets the script reach an arbitrary HA host; it
triggers a one-time "allow this domain" prompt in Tampermonkey, or replace `*`
with your host to avoid the prompt.

### B. Bookmarklet (no extension, one click after login)

Create a bookmark whose URL is the following, with `HA` and `WEBHOOK_ID`
replaced. Pressing it on clp.com.hk navigates to the webhook with the tokens in
the query string (a top-level navigation is not subject to mixed-content rules);
the page answers `{"ok":true}` — press Back and carry on.

```javascript
javascript:(function(){var h=localStorage.getItem("act"),r=localStorage.getItem("rct");if(!h||!r){alert("no CLP token in localStorage — sign in first");return}location.href="http://<HA>:8123/api/webhook/<WEBHOOK_ID>?act="+encodeURIComponent(h)+"&rct="+encodeURIComponent(r)})()
```

### C. Manual (always works)

Config flow → **Paste tokens** ⏵ paste

```js
console.log("Access Token:\n" + localStorage.getItem("act") + "\n\nRefresh Token:\n" + localStorage.getItem("rct"));
```

run in the DevTools console of the signed-in clp.com.hk tab. Because the URL
carries tokens in case A/B, prefer A where possible.

## 3. Troubleshooting

| symptom | cause / fix |
|---------|-------------|
| Badge never appears | script not injected → Edge/Chrome **Allow User Scripts** (see step 4), then restart the browser and reload the page. Check the console for `[hk_energy] userscript … loaded`. |
| `edit CONFIG first` | `CONFIG.HA_URL` / `CONFIG.WEBHOOK_ID` still placeholders. |
| `push failed (network?)` | this browser cannot reach `HA_URL`; try the LAN IP, `homeassistant.local`, or the external URL. |
| `HA rejected: 400 missing access_token/refresh_token` | payload didn't carry act/rct — localStorage empty or keys changed. |
| `HA rejected: 400 token_format_invalid` | `act` is not a CLP token (wrong key, or truncated). |
| `HA rejected: 400 access_token_expired` | server clock / stale token; sign in again. |
| nothing in the HA log | request never reached HA. The webhook logs every hit at `WARNING`; an unknown webhook id answers `200` with an empty body, so test with `curl` to confirm the URL. |
| sensors stay `unavailable` after `synced ✓` | HA log will show `Config entry 'CLP' … could not authenticate` or a reload error; reload the entry (Settings → Devices & services → HK Energy → ⋮ → Reload). |

## 4. Security notes

- The webhook id is **derived**, not a secret: it is
  `hk_energy_clp_` + `sha256("<entry_id>:clp-tokens")[:32]`. Anyone who knows the
  id and can reach HA can POST a token pair, but the pair is validated against
  CLP before it is written — a bogus pair only produces a 400.
- HA answers `200` with an empty body for unknown webhook ids, so a typo looks
  like success to `curl`; use the JSON body (or the log line) to tell.
- The webhook path lives under `/api/webhook/`, which HA exposes without a user
  session. If HA is reachable from the internet, put the reverse proxy in front
  of everything else (or use the https URL and the Authelia gate as usual).
- Token values are never logged. The arrival line only logs booleans and byte
  counts.
- `GET` exists only for the bookmarklet's benefit (top-level navigation). On a
  shared machine the URL — and therefore the tokens — may end up in browser
  history; use the userscript or the config flow there.
