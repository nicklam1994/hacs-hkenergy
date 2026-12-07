# HK Energy — CLP & TownGas for Home Assistant

Two Hong Kong utility integrations in one HACS repository:

| Integration | Domain | What it brings |
|-------------|--------|----------------|
| **CLP** (中電) | `clphk` | Hourly smart-meter readings into the Energy Dashboard, official tiered tariffs, projected bill, balance |
| **TownGas** (中華煤氣) | `towngas` | Monthly gas consumption, the running estimate, amount due, balance, meter reading |

Both are custom integrations with a config flow — nothing goes in `configuration.yaml`.

## Install

### HACS (recommended)

1. **HACS → Integrations → ⋮ → Custom repositories**
2. URL `https://github.com/nicklam1994/hacs-hkenergy-clp-towngas`, category **Integration**
3. Find **CLP** and/or **TownGas** in the store and download
4. Restart Home Assistant

Both appear as separate entries in the store; install only what you need.

### Manual

Copy `custom_components/clphk` and/or `custom_components/towngas` into your
Home Assistant `config/custom_components/` directory and restart.

## Setting up

**Settings → Devices & Services → Add Integration**, then pick the utility.

Each one asks how you want to authenticate:

| | CLP | TownGas |
|---|---|---|
| **Account + password + one-time code** | offered (see the caveat below) | ✅ works, and is the normal route |
| **Paste tokens / cookies** | ✅ works, and is the normal route | ✅ works, for people who prefer not to share a password |

### CLP — why token paste is the default

CLP's site does offer passwordless sign-in, and the integration implements it
against CLP's own endpoints:

```
POST /ts1/ms/profile/accountManagement/passwordlesslogin/otp
POST /ts1/ms/profile/accountManagement/passwordlesslogin/otpverify
POST /ts1/ms/profile/accountManagement/loginByPassword
```

From a server, none of them can bootstrap a session:

* every `/ts1/ms/profile/*` call without an existing session answers
  `{"code": 100001, "message": "LR access_token error"}` — that is the gateway's
  blanket refusal, not a missing parameter, so there is no call that issues the
  first token;
* `loginByPassword` is additionally answered by Akamai with an HTML
  *Access Denied* page, because the request carries no browser sensor data.

So the credential route exists but will tell you, plainly, that CLP blocked it —
that is not a wrong password, and the flow says so instead of sending you off to
reset a password that is fine.

Token paste is not a workaround for a missing feature. It is the route CLP's
session model leaves open, and a CLP refresh token lasts about **two years**, so
in practice it is typed once.

**How to get the tokens**

1. Open an incognito window and sign in at <https://www.clp.com.hk>
2. Press **F12 → Console** and run:

```js
console.log("Access Token:\n" + localStorage.getItem("act") + "\n\nRefresh Token:\n" + localStorage.getItem("rct"));
```

3. Copy the whole output into the integration's **Paste tokens** step
4. **Close the incognito window — do not press Log out.** Logging out revokes the
   refresh token on CLP's side, and the pasted value then looks like a wrong one.

### TownGas — account + code is the normal route

TownGas forces an email one-time code on **every new login**. It is not a
"remember this device" check: a fresh cookie jar needs one, and keeping only the
device cookies still needs one. The flow therefore asks for the code as step 2.

After setup it runs unattended: the 20-minute session is renewed by
`GET /Common/RefreshCookies` every 5 minutes, so **one code at setup, then no
further email**. If Home Assistant is switched off long enough for the session to
die, you re-authenticate and get one more code — that is the site's design.

The **Paste cookies** route asks for the browser's own cookie string instead of
your password. The session only lives 20 minutes, so submit immediately after
copying.

## Entities

**CLP** (`clphk`) — around 11 sensors, including:

| Entity | Meaning |
|--------|---------|
| `sensor.clp` | current hour's consumption (kWh) |
| `sensor.clp_current_period_consumption` | consumption this billing period |
| `sensor.clp_projected_consumption` / `_projected_cost` | what this period is heading for |
| `sensor.clp_tier_consumption` / `_tier_rates` | active tariff tier and rate |
| `sensor.clp_base_tariff_rate` / `_fuel_clause_adjustment` | official tariff components |
| `sensor.clp_last_bill_amount` / `_outstanding_amount` | billing state |

Hourly and daily usage plus cost are written to Home Assistant long-term
statistics as `clphk:main_hourly_energy` / `_hourly_cost` / `_daily_energy` /
`_daily_cost`, which is what the **Energy Dashboard** reads.

**TownGas** (`towngas`) — 5 sensors:

| Entity | Meaning |
|--------|---------|
| `sensor.*_consumption` | last month with a real meter reading (MJ) |
| `sensor.*_projected_consumption` | open month's estimate (MJ) |
| `sensor.*_amount_due` | amount payable (HK$) |
| `sensor.*_account_balance` | account balance (HK$) |
| `sensor.*_meter_reading` | latest meter reading |

The consumption sensor carries the full month-by-month history, billing period,
meter reading and average temperature as attributes.

> TownGas entity ids are transliterated from the Chinese device name, so they look
> like `sensor.zhong_hua_mei_qi_consumption`.

## Energy Dashboard

CLP's hourly statistics can be added straight away:

**Settings → Dashboards → Energy → Add consumption → `clphk:main_hourly_energy`,
cost `clphk:main_hourly_cost`.**

## Data sources

Nothing here is scraped from HTML or estimated locally; every number comes from
the utilities' own JSON endpoints.

* **CLP** — `api.clp.com.hk` (`/ts1/ms/...`) for account data, plus the official
  tariff calculator at `www.clp.com.hk/bin/calculator/tariff/residential`. The
  published tiers, fuel clause adjustment and rebates are cross-checked against
  CLP's public tariff table.
* **TownGas** — `eservice.towngas.com` (`GetHostedTGAccountAsync`,
  `GetMeterReadingInfoForChat`, `GetNewsNoticeAsyncNew`).

## Known limitations

| Item | Detail |
|------|--------|
| CLP credential login | Blocked by CLP's gateway from a server; use token paste |
| CLP token lifetime | Access token ~1 hour (auto-refreshed), refresh token ~2 years |
| TownGas session | 20 minutes, kept alive by polling; a long HA outage needs a new code |
| TownGas history | Monthly granularity — the utility only publishes monthly |
| Both | Neither utility has a public API or developer agreement; these endpoints can change without notice |

## Credits

* `clphk` derives from [thematrixdev/home-assistant-clp](https://github.com/thematrixdev/home-assistant-clp)
  (GPL-3.0) — the tariff engine, statistics import and endpoint groundwork are theirs.
* `towngas` is a rewrite of [thematrixdev/home-assistant-towngas](https://github.com/thematrixdev/home-assistant-towngas)
  against the rebuilt eService flow; the original targeted endpoints that no longer exist.

## Licence

GPL-3.0. See [LICENSE](LICENSE).
