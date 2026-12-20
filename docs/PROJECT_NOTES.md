# Project notes — hk_energy

Operational knowledge that is not obvious from reading the code. Keep it short and
keep it true: every claim below was measured against the live services.

## Layout

```
custom_components/hk_energy/
├── __init__.py        dispatch on entry.data["service"] → clp/ or towngas/
├── config_flow.py     step 1 service menu; then namespaced clp_* / towngas_* steps
├── const.py           DOMAIN, SERVICE_CLP, SERVICE_TOWNGAS
├── sensor.py          platform router
├── services.yaml      refresh_clp_tariff
├── clp/               const, sensor, flow_helpers, login, setup
└── towngas/           client, coordinator, sensor, const, setup
```

Two services, two config entries, one integration. The failure domains stay apart:
an expired CLP token must never take TownGas down.

## Things that will bite you

### The `clphk:` statistics prefix is load-bearing

`clp/const.py` keeps `CONF_DOMAIN = "clphk"` on purpose. The Energy Dashboard
references `clphk:main_hourly_energy` and `clphk:main_hourly_cost`; renaming the
statistics id orphans the whole history. `PLATFORM_DOMAIN = "hk_energy"` exists for
the two places that need the owning domain instead.

### Entities are keyed by (domain, platform, unique_id)

Changing the platform name creates *new* entities and leaves the old ones
`unavailable`. That is how `sensor.clp` once became `unavailable` while
`sensor.clp_2` held the data. Fix the registry (rewrite `platform`, delete the
duplicates); never re-point the entity_id.

### `device_info` is read once, when the entity is first added

Anything that must appear on the device card later has to be persisted first — CLP
writes its account number into the entry the first time it is seen, and reads it
back in `device_info`. Without that, the serial-number row is empty after every
restart.

### Reauth must run before `_abort_if_unique_id_configured()`

That helper aborts whenever *any* entry already owns the unique id — in a reauth
that is the entry being repaired. Called before the reauth branch it ended every
re-authentication as `already_configured` without touching the entry, so the
entry kept its dead session. Handle `self.source == "reauth"` first, merge into
`entry.data`, and `async_schedule_reload` (not `await async_reload`: the reload
aborts in-progress reauth flows, this one included).

### CLP auth failure must raise `ConfigEntryAuthFailed` at setup

Persistent notifications are in-memory and vanish on the next restart, so a
cleared CLP token used to leave only `unavailable` sensors. `clp/setup.py`
raises `ConfigEntryAuthFailed` when the token pair is empty (HA then files the
`config_entry_reauth` Repairs issue and opens the flow), and `_handle_auth_failure`
calls `entry.async_start_reauth()`.

### A form's step_id needs a method of the same name

`async_show_form(step_id="towngas_options", ...)` requires
`async_step_towngas_options`. Delegating to a privately named helper looks tidier
and fails at submit time with `Handler ... doesn't support step towngas_options`.

### Translations: no leading/trailing whitespace, no URLs

hassfest rejects both. Put links in `description_placeholders` instead.

### Installed through Home Assistant's Marketplace (not HACS)

HA 2026.x replaced HACS with the built-in **Marketplace** integration. The CLP/
TownGas install on the NAS is a Marketplace custom repository
(`nicklam1994/hacs-hkenergy`), not a manual copy and not HACS. Manage it with the
websocket commands (`marketplace/repositories/list|add|remove`,
`marketplace/repository/install|uninstall|refresh`), or just the UI.

Swapping a custom repository for a renamed/new GitHub repo is blocked from the
UI in both directions:

* `repository/install` refuses when another installed repository owns the same
  domain directory (`integration_owned`: "The hk_energy directory belongs to …");
* `repository/uninstall` refuses while config entries for that domain exist
  (`repository_in_use`), and `repositories/remove` refuses while installed.

The workable order, done once with HA stopped: delete the old repository record
from `.storage/marketplace.repositories` (and from `custom_repositories` in
`.storage/marketplace.common`), start HA, then `marketplace/repositories/add`
the new repo, `repository/refresh`, `repository/install <id> <tag>` (this writes
`custom_components/hk_energy`), and restart. Config entries stay untouched.

### The webhook must normalise `localStorage.rct` before storing it

`clp/webhook.py` takes `act`/`rct` straight from the browser. `act` is a plain
UUID; `rct` is a JSON envelope (`{"data": "<base64 uuid>", …}`). The refresh
endpoint wants the bare UUID — storing the envelope quotes fine (the access token
works for its lifetime) and then `/identity/manage/account/refresh_token` answers
`500 {"code":500,"message":"System exception"}` and every CLP sensor goes
`unknown`. Run `_normalize_token` on it, as the config flow does.

## TownGas session rules

Measured, not assumed.

| Fact | Evidence |
|------|----------|
| Session lives 20 minutes | `GetLoginExpiresTime` |
| Plain requests do not slide it | cookie deadline +0s after API calls |
| `GET /Common/RefreshCookies` renews it only when < ~10 min remain | at 6.2 min → +827s; at 14.6 min → `success` but no change |
| It needs no CSRF header | plain GET works |
| A dead session answers the account list with `[]` and HTTP 200 | not a 400, not an error |
| `fail` from RefreshCookies means there is nothing left to renew | measured on an expired jar |
| `async_prime()` succeeding proves nothing | anonymous visitors also get a `csrf-token` meta |
| **One session per account** | signing in elsewhere invalidates the one HA holds |

Consequences baked into the code:

* keep-alive every 5 minutes, so two or three polls land inside the renewal window;
* cookies are persisted the moment they change, not only when the bills are re-read;
* the newer of `entry.data["cookies"]` (stamped `cookies_at`) and the Store wins —
  otherwise a fresh re-authentication is discarded in favour of the expired jar it
  replaced, and the user sees "login succeeded" followed immediately by failure;
* a dead session raises `ConfigEntryAuthFailed`, never a bare `UpdateFailed`, so HA
  shows Re-authenticate instead of sitting silently in `setup_retry`.

## Energy Dashboard

Gas accepts volume units only (m³, ft³, CCF, L, MCF), so monthly MJ consumption
cannot be used. `sensor.towngas_meter_reading` is the meter counter — monotonic,
which is the shape the dashboard wants — declared as `gas` in m³.

The m³ label is Home Assistant's name for the meter unit, not a measured volume:
TownGas states one meter unit is 48 MJ. No MJ→m³ coefficient is invented anywhere.

Gas cost is not available: TownGas bills in MJ tiers plus a monthly standing
charge, so there is no per-m³ price and no cumulative cost counter.

### Backfilling the gas history

`towngas/statistics.py` rebuilds the cumulative counter from the published months
and imports it as long-term statistics on every data read. Two things make it work:

* **The reverse walk is exact, not estimated.** One meter unit is 48 MJ by
  TownGas's own definition, and all 13 published months divide into whole units
  (672→14, 816→17, 576→12 …). So latest reading minus each month's units gives real
  past readings.
* **A row must be written at "now".** The recorder keeps its own running total
  starting from zero. Imported history that ends above the live value draws a cliff
  on the chart. The extra row at the current timestamp with the current reading
  keeps the two series agreeing, and future growth continues from there.

Rows are stamped at month-end 23:00 so the monthly bars line up with calendar
months. Stamping them at month *start* shifts every bar one month early — the
totals stay right, so it is easy to miss.

Do not import the same series by hand while HA is running: `core.config_entries`
is not re-read, and `async_import_statistics` is the supported path.

## WSD (water) — deliberately not built

The eSD portal has everything worth having (meter readings, water and sewage
charges, 24 months of payments, the bill as a PDF), and it is still not worth it:

* a 4-character image CAPTCHA on every login, not reliably solvable by OCR;
* five consecutive failures lock the account for 24 hours;
* 25-minute idle logout, no visible renewal endpoint;
* Struts 1 HTML tables and a PDF bill, zero JSON;
* the bill only changes every two months.

A manual "refresh" button with a human-typed code would work. It was declined on
effort-versus-value, not on feasibility.

## Writing session data into a running Home Assistant

`core.config_entries` is loaded into memory at startup and is **not** re-read. Writing
that file while HA runs is invisible to it, and the next save from HA overwrites the
change. Two ways to make a new session take effect:

* write `.storage/towngas.<entry_id>` instead — the Store **is** read from disk at
  load time, so a reload picks it up immediately; or
* stop HA, write the entry, then start it.

This cost an hour of chasing a "login succeeded but still dead" that was really the
store/entry precedence check working exactly as designed against a stale in-memory
entry.

## CLP daily history

`consumption/history` answers **one month per POST** (about 31 days) and is the only
source of official kWh. The window is the entry option `daily_backfill_months`
(1–12, default 2): the routine poll keeps it small, and setting it to 12 once pulls
a whole year. `_daily_backfill_done` collapses it back to the current month after a
successful read so the poll stays light.

The daily rows are imported as *cumulative* sums and `_import_daily_statistics`
finds the sum that precedes the earliest new row to use as a base — so backfilling
backwards does not reset the counter. That base lookup is why an older month can be
added later without corrupting the totals.

Use `clphk:main_daily_energy` / `_daily_cost` as the Energy dashboard's grid source.
The hourly pair only holds the last day or two, so a year view on hourly is empty
even though the data is fine. Hourly is for today's detail, daily is for history;
one source cannot be both.

`consumption/history` also answers `{"code":117003,"operation failed"}` when called
with a hand-rolled copy of the request from outside the integration, while
`consumption/info` answers 200 with the same token. Do not conclude the endpoint is
broken from that — the integration's own `AsyncSession` succeeds. Driving the
integration (set the option, reload) beats reimplementing the call.

## Verification habits

* Restarting HA destroys any config flow the browser has open — the UI then answers
  `Invalid flow specified`. Close and reopen the dialog.
* After changing a Lovelace resource, bump `?v=N`; HA caches aggressively.
* Prove entity work through the WebSocket API (`get_states`,
  `recorder/statistics_during_period`), not by reading `.storage` files — the WAL
  can serve a stale snapshot.
