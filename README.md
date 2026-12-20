# HK Energy — CLP & TownGas for Home Assistant

One integration, two Hong Kong utilities:

| Service | What you get |
|---------|--------------|
| **CLP** (中華電力) | Hourly smart-meter readings into the Energy Dashboard, official tiered tariffs, projected bill, balance |
| **TownGas** (中華煤氣) | Monthly gas consumption, running estimate, amount due, balance, meter reading |

Install once, then add each service you use. They are separate config entries, so
an expired CLP token never takes TownGas down with it.

## Install

### Home Assistant Marketplace (2026.x, recommended)

Recent Home Assistant versions ship the **Marketplace** integration (the
built-in successor to HACS):

1. **Settings → Marketplace** (or the Marketplace sidebar entry)
2. Add the custom repository `nicklam1994/hacs-hkenergy`, category **Integration**
3. Install **HK Energy — CLP & TownGas** and restart Home Assistant

Updates are then offered inside HA as new releases are tagged.

### HACS (older installs)

1. **HACS → Integrations → ⋮ → Custom repositories**
2. URL `https://github.com/nicklam1994/hacs-hkenergy`, category **Integration**
3. Download **HK Energy** and restart Home Assistant

### Manual

Copy `custom_components/hk_energy` into your Home Assistant
`config/custom_components/` directory and restart.

## Setting up

**Settings → Devices & Services → Add Integration → HK Energy**, then pick the
service. Repeat the add for the second utility if you have both.

Nothing goes in `configuration.yaml`; credentials live in the config entry.

### CLP — why token paste is the default

CLP's site does offer passwordless sign-in, and this integration implements it
against CLP's own endpoints:

```
POST /ts1/ms/profile/accountManagement/passwordlesslogin/otp
POST /ts1/ms/profile/accountManagement/passwordlesslogin/otpverify
POST /ts1/ms/profile/accountManagement/loginByPassword
```

From a server, none of them can bootstrap a session:

* every `/ts1/ms/profile/*` call without an existing session answers
  `{"code": 100001, "message": "LR access_token error"}` — the gateway's blanket
  refusal, not a missing parameter, so there is no call that issues the first token;
* `loginByPassword` is additionally answered by Akamai with an HTML *Access Denied*
  page, because the request carries no browser sensor data.

So the credential route exists but will tell you, plainly, that CLP blocked it.
That error is deliberately **not** reported as a wrong password, so you are not
sent off resetting a password that is fine.

Token paste is the route CLP's session model leaves open, and a CLP refresh token
lasts about **two years**, so in practice it is typed once.

**How to get the tokens**

1. Open an incognito window and sign in at <https://www.clp.com.hk>
2. Press **F12 → Console** and run:

```js
console.log("Access Token:\n" + localStorage.getItem("act") + "\n\nRefresh Token:\n" + localStorage.getItem("rct"));
```

3. Paste the whole output into the **Paste tokens** step
4. **Close the incognito window — do not press Log out.** Logging out revokes the
   refresh token on CLP's side, and the pasted value then looks like a wrong one.

**Hands-free alternative — userscript or bookmarklet**

The integration registers a webhook per CLP entry
(`/api/webhook/hk_energy_clp_<id derived from the entry id>`). Anything that can
reach it — a Tampermonkey userscript, a bookmarklet, or `curl` — can hand over
the `act`/`rct` pair; the webhook validates the access token against CLP, writes
both into the CLP config entry and reloads it. No console, no copy/paste, no
incognito dance.

- [`tools/clp-token-sync.user.js`](tools/clp-token-sync.user.js) — userscript
  for `clp.com.hk` with a visible status badge (fill in `CONFIG.HA_URL` and
  `CONFIG.WEBHOOK_ID`).
- [`docs/CLP_TOKEN_SYNC.md`](docs/CLP_TOKEN_SYNC.md) — webhook id discovery, the
  bookmarklet variant, the Edge/Chrome "Allow User Scripts" step (without it the
  script is loaded but never injected), the security notes and a troubleshooting
  table.

The webhook id is derived from the CLP entry id (see
`clp/webhook.py:webhook_id_for`), so it survives a re-auth and is not stored in
the entry. The log line `CLP token webhook listening: /api/webhook/…` prints it
after setup. The webhook answers `400 {"ok": false, "error": ...}` when the
pushed token is missing or rejected.

### TownGas — account + code is the normal route

TownGas forces an email one-time code on **every new login**. It is not a
"remember this device" check: a fresh cookie jar needs one, and keeping only the
device cookies still needs one. The flow therefore asks for the code as step 2.

After setup it runs unattended: the 20-minute session is renewed by
`GET /Common/RefreshCookies` every 5 minutes, so **one code at setup, then no
further email**.

If Home Assistant is switched off long enough for the session to die, you
re-authenticate and get one more code — that is the site's design. The
integration says so explicitly instead of silently going blank: the entry turns
into **Re-authenticate** rather than a generic error.

The code screen is a menu with three choices, because a config-flow form has
only one submit button and a code that has expired needs a way out:

| Choice | What it does |
|--------|--------------|
| **Enter the code** | Opens the six-digit field |
| **Send a new code** | Mails a fresh code on the same login attempt and returns to the menu |
| **Back to the account form** | Returns to username + password, already prefilled |

A rejected code also lands back on this menu, with the verdict written above the
options, so a five-minute code going stale is never a dead end.

The account form carries a **Remember username and password** tick box. Ticked
(the default), the sign-in name and password are stored in the config entry and
prefill the next re-authentication. Unticked, the entry keeps no password and
the box starts empty next time.

The **Paste cookies** route asks for the browser's own cookie string instead of
your password. The session only lives 20 minutes, so submit immediately after
copying.

## Entities

**CLP** — 11 sensors, all named `sensor.clp*`:

| Entity | Meaning |
|--------|---------|
| `sensor.clp` | current hour's consumption (kWh) |
| `sensor.clp_current_period_consumption` | consumption this billing period |
| `sensor.clp_projected_consumption` / `_projected_cost` | what this period is heading for |
| `sensor.clp_tier_consumption` / `_tier_rates` | active tariff tier and rate |
| `sensor.clp_base_tariff_rate` / `_fuel_clause_adjustment` | official tariff components |
| `sensor.clp_last_bill_amount` / `_outstanding_amount` | billing state |

Hourly and daily usage and cost are written to Home Assistant long-term
statistics as `clphk:main_hourly_energy` / `_hourly_cost` / `_daily_energy` /
`_daily_cost`. That prefix is kept on purpose: it is what the Energy Dashboard
already references, and renaming it would orphan the history.

> TownGas sensors are transliterated from the Chinese device name, so they look
> like `sensor.zhong_hua_mei_qi_consumption`.

## Energy Dashboard

**Electricity:** Settings → Dashboards → Energy → Add consumption →
`clphk:main_daily_energy`, cost `clphk:main_daily_cost`.

Use the *daily* pair. CLP returns one month per request and the integration keeps
a rolling window of daily history, so these carry months of data and the year view
works. The *hourly* pair (`clphk:main_hourly_energy`) only covers the last couple
of days — it gives finer resolution for today at the cost of an empty year chart,
so it is the wrong choice for a long-range view.

### Backfilling more history

Settings → Devices & Services → HK Energy (the CLP entry) → **Configure** →
**Daily history to pull (months)**. Raise it (up to 12) and save; the entry reloads
and pulls that many months of official daily figures, then drops back to the
current month so the routine poll stays light. Each month is one request.

**Gas:** add `sensor.towngas_meter_reading` as a gas source. It is the meter
counter — a monotonic volume figure — which is the only shape Home Assistant's
Energy dashboard accepts for gas (the gas device class is volume-only: m³, ft³,
CCF, L). TownGas's monthly MJ figures cannot go there.

> **On the m³ label:** TownGas states that one unit on the meter is 48 MJ of gas,
> and the counter counts those units. Home Assistant calls that unit m³. The
> number shown is therefore the meter's own reading; no MJ→m³ conversion is
> invented here, and the figure is not an independently measured volume.
>
> Gas **cost** is not available in the dashboard: TownGas bills in tiers per MJ
> with a monthly standing charge, so there is no per-m³ price to hand Home
> Assistant, and no cumulative cost counter to chart.

### Why the gas chart looks empty on "today"

TownGas publishes one figure a month, and the meter only moves when the utility
reads it. On a day/week view the gas chart is therefore flat at zero — that is the
data being honest, not the integration failing. Pick **最近 12 個月** (or 今年) in the
date range selector to see the history.

The integration rebuilds that history automatically. Every time it reads the
account it converts the published months to meter units (TownGas defines one meter
unit as 48 MJ) and walks the counter backwards from the newest actual meter
reading, then publishes the series as long-term statistics. Nothing is estimated
and no conversion factor is invented: all 13 months in the published window divide
into whole meter units, which is what makes the reverse walk exact.

## Service

`hk_energy.refresh_clp_tariff` re-fetches CLP's official tariff and refreshes
every CLP entity immediately — useful the day CLP announces a change.

## Data sources

Nothing is scraped from HTML or estimated locally; every number comes from the
utilities' own JSON endpoints.

* **CLP** — `api.clp.com.hk` (`/ts1/ms/...`) plus the official tariff calculator at
  `www.clp.com.hk/bin/calculator/tariff/residential`. The published tiers, fuel
  clause adjustment and rebates are cross-checked against CLP's public tariff table.
* **TownGas** — `eservice.towngas.com` (`GetHostedTGAccountAsync`,
  `GetMeterReadingInfoForChat`, `GetNewsNoticeAsyncNew`).

## Known limitations

| Item | Detail |
|------|--------|
| CLP credential login | Blocked by CLP's gateway from a server; use token paste |
| CLP token lifetime | Access token ~1 hour (auto-refreshed), refresh token ~2 years |
| TownGas session | 20 minutes, kept alive by polling; a long HA outage needs a new code |
| **TownGas allows one session** | Logging in elsewhere (the website, the app, a script) can invalidate the session Home Assistant is holding, and the integration will then ask you to re-authenticate |
| TownGas history | Monthly granularity — the utility only publishes monthly |
| Both | Neither utility has a public API or developer agreement; these endpoints can change without notice |

## When it asks you to re-authenticate

TownGas sessions are single-use per account. If you sign in on the TownGas website
while Home Assistant is holding a session, or the session lapses during a long
outage, Home Assistant shows **Re-authenticate** on the TownGas entry.

Click it, enter the account password, and type the code that arrives by email.
The new session is stamped when it is saved, so it takes over from the previous
one — including over a newer copy the integration may have cached locally.

Nothing needs deleting, and the entities keep their ids and their history.


## Merged from two integrations

This repository used to ship `clphk` and `towngas` separately. They are now one
integration with two services. Existing installs migrate in place — config
entries, device and entity ids are preserved, including the `clphk:` statistics
prefix, so nothing in the Energy Dashboard needs re-linking.

## Credits

* CLP half derives from [thematrixdev/home-assistant-clp](https://github.com/thematrixdev/home-assistant-clp)
  (GPL-3.0) — the tariff engine, statistics import and endpoint groundwork are theirs.
* TownGas half is a rewrite of [thematrixdev/home-assistant-towngas](https://github.com/thematrixdev/home-assistant-towngas)
  against the rebuilt eService flow; the original targeted endpoints that no longer exist.

## Licence

GPL-3.0. See [LICENSE](LICENSE).
