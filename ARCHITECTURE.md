# Architecture

How `ha-postnl` is built and why it is built that way. `AGENTS.md` is the short
list of things not to get wrong; this file is the reasoning behind it. API
mechanics — endpoints, payload shapes, the Dutch status strings and the
`observationCode` vocabulary — live in the private `carrier-research/postnl/api/`
and are never copied here.

Three things make this integration unlike the rest of the suite. It is a
**fork** of `arjenbos/ha-postnl` rather than a template bootstrap. It talks to
**three separate APIs behind one bearer token** instead of a single client. And
it ships **MyMail letters with per-letter image entities**, making it the only
carrier in the suite with an `image` platform.

## Project layout

```
custom_components/postnl/
├── __init__.py          setup, runtime_data, first refresh
├── auth.py              PKCE login, token refresh, the auth-error split
├── graphql.py           PostNLGraphql — profile + shipment list
├── jouw_api.py          PostNLJouwAPI — Track & Trace, letters, image bytes
├── login_api.py         PostNLLoginAPI — userinfo
├── extra_common.py      shared half of the `extra` field lists
├── *extra_fields.py     published/withheld fields: account list, Track & Trace, letters
├── raw_usage.py         repair issue for automations/scripts that read `raw`; goes with `raw`
├── letters.py           pure MyMail letter parsing — no I/O, no HA objects
├── parcels.py           pure parcel mapping/normalization — no I/O, no HA objects
├── coordinator.py       poll cycle, caches, dynamic polling, event firing
├── tracking_api.py      PostNLTrackingAPI — anonymous public Track & Trace
├── tracking_coordinator.py  the tracking hub's poll (codes from its options)
├── const.py             domain, polling constants, option keys
├── config_flow.py       Account / Tracking codes menu, login, reauth, options
├── sensor.py            summary, per-parcel, letters and diagnostic sensors
├── image.py             PostNLLetterImage — one entity per announced letter
├── button.py            refresh button
├── calendar.py          read-only deliveries calendar
├── device.py            device registry helpers
├── device_trigger.py    six no-code triggers
├── diagnostics.py       redacted diagnostics
├── contents.py          user-set parcel contents, one store per entry
└── services.py          track_parcel / untrack_parcel / update_contents
```

There is no `api.py`. The transport is split by API rather than gathered behind
one client. `update_contents` (with `contents.py`, the per-entry store of the
user's own parcel contents) serves every entry; `track_parcel` /
`untrack_parcel` exist only while a tracking hub is loaded, because an
account's feed is its own source of parcels.

## Two kinds of entry

The config flow opens with a menu: **Account** (the login flow) or **Tracking
codes**. `entry.data[source]` tells them apart; an entry without it predates the
menu and is an account — account entries are never migrated, so their stored data
stays byte-for-byte what it was.

A **tracking hub** is one delivery address (country + postcode, unique id
`tracking_{country}_{postcode}`): PostNL's public Track & Trace looks a code
up by barcode, destination country and postcode, with no login, and answers with the same `colli` shape the account path reads — so
`parcels.transform_tracked_colli` reuses `normalize_parcel`. There is no GraphQL
shipment beside it, so the colli's own delivered flag and delivery date play the
GraphQL flag's part, with the observation codes behind them. A code PostNL does
not know comes back as no colli, which is how `track_parcel` and the options flow
refuse a typo before storing it. Endpoint mechanics live in
`carrier-research/postnl/api/`.

`track_parcel` reads the hub's code list again *after* the lookup's `await` and
writes it in the same step, so two quick calls (the parcel card adding two codes)
cannot overwrite each other. Removing a code, by `untrack_parcel` or in the hub's
options, clears its stored contents too.

`PostNLTrackingCoordinator` subclasses the account coordinator and publishes the
same `{"receiver", "sender"}` data, so the sensors, calendar, button, events and
diagnostics need no hub branch beyond skipping the outgoing/letters sensors and
the image platform. The platforms key on `userinfo`; a hub gets one from
`hub_userinfo` (`account_id = tracking_{cc}_{postcode}`, device "PostNL
({postcode})", and a Belgian hub's device links to jouw.postnl.be — decided
there, never in the shared `build_device_info`, so an account always links to
jouw.postnl.nl), so entity ids read `sensor.postnl_2000_incoming_parcels` and the
parcel card sends that postcode back as `postal_code`. Unlike the account it knows
every code it follows, so it stops polling (`update_interval = None`) once all are
delivered and never re-fetches a delivered code; its update listener (hubs only —
the account keeps `OptionsFlowWithReload`) refreshes when codes change.

A failed lookup serves the code's last answer from `_colli_cache`. A code with no
answer yet — its first lookup after a restart failed, or PostNL does not know it
— shows as an `unknown` placeholder and fires no events, and neither does its
first real answer: after a restart that answer can be a parcel delivered long
ago, and a hop from the placeholder would page the user with a false
`postnl_parcel_delivered`. That answer is recorded silently, as everything is on
the first refresh.

`parcels.py` and `letters.py` are deliberately free of I/O and HA objects (beyond
the config entry's options) so the mapping logic stays unit-testable without Home
Assistant.

## The three APIs

All three carry the same bearer token minted by `auth.py`.

| Client | Module | Serves |
|---|---|---|
| `PostNLGraphql` | `graphql.py` | `profile()`, `shipments()` — the account's receiver + sender lists |
| `PostNLJouwAPI` | `jouw_api.py` | `track_and_trace(key)`, `letters()`, `image(url)` |
| `PostNLLoginAPI` | `login_api.py` | `userinfo()` |

**`jouw.postnl.nl` is the universal backend — never route to `.be`.** The
GraphQL inbox is account-scoped, not domain-scoped (`.be` returns a
byte-identical list), and MyMail on `.be` returns HTTP 400 because letters are an
NL-only feature. A NL/BE dropdown would therefore be a no-op for parcels and
would break letters — **do not add one.** Belgian accounts are already covered.
The tracking hub's country is not that dropdown: it is part of the lookup itself,
and the call still goes to `jouw.postnl.nl` (`jouw.postnl.be` serves the same
app and answers).

### Why `requests` and not aiohttp

The API clients use `requests` via executor jobs. This is a deliberate,
documented divergence from the Platinum `async-dependency` / `inject-websession`
rules: converting them would be a large refactor for marginal gain on an
integration that polls a handful of times an hour. Two consequences follow.

**Every `requests` call carries an explicit `(connect, read)` timeout** —
`(10, 60)` on `jouw_api`, `(10, 30)` on `login_api`. `requests` has no
session-level default, so a hanging server would block an executor thread — and
with it the whole refresh — indefinitely. `login_api.userinfo()` runs inside
`async_setup_entry`, where the same hang left setup waiting forever instead of
failing into HA's retry (#50).

**`login.postnl.nl` is only answered with a browser `User-Agent`.** The constant
lives in `const.py` because both the `auth.py` login flow and `login_api.py`
need it; a default `python-requests` agent is where the userinfo call stalled
(#50).

**API clients are reused across polls**, rebuilt only when the access token
changes (`_api_token`). Each owns a `requests.Session` connection pool that would
otherwise leak on every poll. Every client is built in the executor, never in the
event loop: a new `requests.Session` imports urllib3 modules on first use, which
HA reports as a blocking call (#71).

`aiohttp` is only used by `auth.py`, which turns its network errors into
`PostNLConnectionError`, so setup, polling and the config flow need no handling
of their own. `requests` errors are caught in the coordinator, because executor
jobs re-raise them.

### `async_get_jouw_api()` exists because of the image entity

**Anything calling `jouw_api` outside the poll cycle must go through
`coordinator.async_get_jouw_api()`, never read `coordinator.jouw_api`
directly.**

`PostNLLetterImage.async_image()` is the reason. It runs on demand, whenever a
client requests the photo, independently of the poll cycle — so `jouw_api`'s
baked-in bearer token can have expired since the last poll (30 min default
interval; PostNL's own access tokens are not guaranteed to live that long).
Reading the cached client directly produced a 401 on every fetch until the next
poll happened to refresh it. The refresh-then-maybe-rebuild logic used to live
inline in `_async_update_data`; it now lives in `async_get_jouw_api()`, which
`_async_update_data` simply awaits.

`_delivered_history` and `transform_shipment` do read `coordinator.jouw_api`
directly, but only ever run synchronously inside `_async_update_data`'s own call
chain, right after that method's refresh. They are part of the poll cycle, not
an exception to the rule.

## Authentication

**PKCE login with a re-login fallback** (`auth.py`): try a refresh-token
exchange first; on failure re-run the full username/password login; reauth is
the last resort. **The order matters — do not reorder.** This deliberately
avoids HA's `OAuth2Session`, which would re-introduce the browser-extension
onboarding the fork dropped.

`check_and_refresh_token` **preserves the old refresh token** when PostNL's
response omits a new one, and holds an `asyncio.Lock` with a re-check inside, so
two callers never spend the same rotating token twice.

**An outage skips the re-login.** When the token service can't be reached, times
out or answers with something that is not JSON, `auth.py` raises
`PostNLConnectionError` and `check_and_refresh_token` stops there with a
retryable error. The refresh token was not refused, so sending the password
would gain nothing. Without this, an expired token during an outage at startup
left the entry in a setup error until the user reloaded it.

**The auth-error split is load-bearing.** Only a definitive credential rejection
(`PostNLInvalidAuth`) escalates to `ConfigEntryAuthFailed` and reauth. Every
other `PostNLAuthError` — a captcha, rate-limit, a changed login page, a network
blip — becomes a generic `HomeAssistantError` and so a retryable `UpdateFailed`
or `ConfigEntryNotReady`. This is what stopped the "logged out roughly once a
day" bug; **do not collapse the two paths.**

**The login is the website's own** (#46). `login.postnl.nl` hosts two identity
systems: the Universal Login that postnl.nl sends people to, and an older
Hosted Login under the tenant path. The integration used the older one until
accounts and passwords made after PostNL's move turned out not to exist there —
it answered `invalidCredentials` to credentials that work on the website. The
client settings in `auth.py` are the website's and belong together; changing
one without the others ends in an error on the callback.

**Only the login page's own verdict counts as a credential rejection.** A
refused sign-in re-renders the form with a `data-error-code` on the field it
belongs to. `wrong-email-credentials` and its siblings in
`_CREDENTIAL_ERROR_CODES` mean the password was wrong; any other code, a mix of
codes, or a page with no code at all stays retryable. Treating every failed
sign-in as "wrong password" is what made a captcha or a rate limit look like a
bad password and drop the session (#46).

**What the flow has not seen is logged, once.** Apart from a wrong password,
the page's answers are inferred from how this kind of login page is built. An
error code outside `_CREDENTIAL_ERROR_CODES`, or a screen the redirects stop at,
logs a one-shot `WARNING` with the new-issue link; in the config flow it would
otherwise reach DEBUG only, which is why reporters of #46 found nothing in
their logs.

**Userinfo is cut down where it is fetched.** PostNL answers with the whole
profile — name, phone number, address, date of birth. `login_api.userinfo()`
keeps `account_id` and `email`, the two fields the platforms read, so nothing
else reaches `runtime_data` or the diagnostics download, including fields
PostNL adds later.

**A captcha is not answered.** When the login page carries a `captcha` field
the flow stops before sending the password: it cannot pass, and a submit
without the answer only counts as another failed attempt.

**A token from the retired login is replaced, not refreshed.** Every token this
flow mints carries `issuer`. An entry set up before the move holds one without
it: the current login knows neither that access token nor its refresh token,
so `check_and_refresh_token` treats it as expired and signs in again with the
stored credentials.

A missing login form means the authorize GET did not return the login page at
all — an error page, or a bot challenge in front of `login.postnl.nl`. The
error carries the HTTP status and body size, because that is the only clue a
user can report back.

Reauth guards the account: `reauth_confirm` uses `async_set_unique_id` plus
`_abort_if_unique_id_mismatch`, so a *different* account's credentials abort
rather than silently rebinding. The address is stripped first; an older entry
whose unique id still holds a space keeps that id and is matched without it.

The config and reauth flows mirror the same split: `PostNLInvalidAuth` shows
`invalid_auth` ("Invalid email or password"), `PostNLConnectionError` shows
`cannot_connect`, every other `PostNLAuthError`
shows `login_failed` ("PostNL could not complete the sign-in… try again").
One subclass gets its own message: when the redirects after the password lead
to a consent screen instead of back to the redirect URI, PostNL is holding the
sign-in until the account accepts new terms (#51). That raises
`PostNLConsentRequired` and shows `consent_required`, which sends the user to
postnl.nl — a private window, because a remembered browser session can skip
the prompt. At runtime it stays retryable like any other `PostNLAuthError`.

## Dynamic polling

There is no user-facing polling interval — a deliberate suite-wide choice, not
a gap. Rolled out as an opt-in `"auto"` dropdown value on 2026-08-30, then
converged to unconditional: the `refresh_interval` option is gone entirely, and
an entry that still carries a stale value in its stored options is simply never
read for one.

The coordinator's initial interval is merely a starting point — the hot cadence,
so the first poll after setup happens promptly — and `_async_update_data`
recomputes it every refresh via `_next_update_interval`:

- **Quiet window** (`QUIET_WINDOW_START_HOUR` 0 → `QUIET_WINDOW_END_HOUR` 6):
  no polling between those local hours except two daily anchors (00:00 and
  06:00) for overnight and end-of-day catch-up. A candidate time landing inside
  the window is clamped forward to the next anchor — including when *now* is
  already inside it, which is how an anchor poll computes its own follow-up.
- **Hot tier** (`HOT_INTERVAL_MINUTES` 15) when at least one active receiver
  parcel is `out_for_delivery` within `HOT_LOOKAHEAD_HOURS` (1) of its
  `planned_from`, or has no `planned_from` at all. Note that `planned_from`
  may be the sharpened ETA rather than the window start (see below), so the
  hot tier follows PostNL's own expectation.
- **Mid tier** (`MID_INTERVAL_MINUTES` 45) for anything else still in flight.
- **It never fully stops.** This is the account-based model: one account call
  returns the full receiver, sender *and* letters state, so the mid-tier poll
  is also the only way a new shipment or letter gets discovered. Unlike a
  barcode-based coordinator, `_hottest_tier_minutes` never returns `None`.
- **Stagger** (`STAGGER_MINUTES` 7): a deterministic per-install offset — a
  SHA-256 hash of the config entry id, not random — added to every computed
  interval so installs don't all hit an anchor or tier boundary at the same
  second.

## MyMail letters and images

**Letter image URLs require auth**, so `PostNLLetterImage` fetches the bytes
server-side and serves them through HA's authenticated image proxy. **Do not
switch to a redirect scheme.** MyMail also needs app-identification headers that
occasionally need bumping when PostNL ships a new app version, plus an
`accept-language` header: without it the letter endpoint answers 500.

`postnl_letter_announced` fires per new letter. `_known_letter_ids` mirrors
`_known_state` and is reset only after a *successful* letters fetch.

An image entity is removed when its letter leaves the list. A letter that left
while HA was down was never seen by the running listener, so setup also prunes
the registry: every `letter_image` entity whose letter id is not in the list,
but only when a letters fetch succeeded (`letters_fetched`) and the list is not
empty, so a failed or empty fetch never wipes the letters.

The first refresh running in `__init__.py` is what guarantees
`coordinator.letters` is populated before `image.py` registers its initial
entities.

## Status mapping

**`map_parcel_status` prefers `observationCode` over the Dutch human string.**
`delivered` short-circuits first; then `derive_observation_status` (in
`parcels.py`) walks the same observation list `build_history` uses — milestone
and meta carry-forward included — and returns the current stage.

That derivation runs on **every** active-path poll, independently of the opt-in
`CONF_INCLUDE_HISTORY`. That option gates only whether the full timeline is
*exposed* on `history`; the underlying observations are always fetched and
always consulted for status.

**`delivered` follows `status`, not only GraphQL.** GraphQL's `delivered` flag
can lag behind Track & Trace (`false`, no `deliveredTimeStamp`, while T&T
already has `I01`). `normalize_parcel` therefore treats a parcel as delivered
when either GraphQL says so or the mapped status is `delivered`, and fills
`delivered_at` from the newest delivered milestone when GraphQL has no
timestamp. Without that, the parcel reads `status: delivered` but stays in the
incoming list forever. `raw.delivered` keeps GraphQL's own value.

Only when the derivation returns `None` — no observations, or none recognised —
does it fall back to **ordered substring patterns, more specific first**,
against `statusPhase.message`. The raw string lives on `raw_status`, never
`status`, on either path. Unmapped on both paths gives `ParcelStatus.UNKNOWN`.

This changed after hki-parcels-card discussion #17: PostNL's free text drifts in
wording — five closed "unrecognised status" issues, all the same root cause —
and `observationCode` does not have that failure mode.

Unknown-status warnings fire once per distinct value (parcel status and history
`observationCode` separately), each with an `issues/new` link, tracked in
`_LOGGED_UNKNOWN_STATUSES` / `_LOGGED_UNKNOWN_OBSERVATION_CODES`.

### Milestone vs meta, and carry-forward

Only milestone codes carry a movement status. Meta codes — ETA recalculations,
enrichment events — inherit the previous milestone's stage, so the timeline never
bounces backward on a cosmetic event. The baseline before the first milestone is
`registered`. The one legitimate step back is a real delay or failure. Unmapped
codes stay `null` and do **not** carry forward.

**Do not undo this**, and do not assign a fixed status to ETA codes — that is
wrong by construction.

## The delivery window and PostNL's own ETA

Track & Trace gives up to three timestamps for the same delivery:
`plannedDeliveryTimeWindow.startDateTime`/`.endDateTime` (the two-hour window
PostNL communicates) and, once the parcel is on a route,
`routeInformation.expectedDeliveryTime` — a far narrower estimate that follows the
courier and can leave that window when the route runs ahead or late.

`_delivery_window` (`parcels.py`) puts that estimate on **`planned_from`**
rather than in a field of its own. Deliberately: `planned_from` is what every
consumer already reads — the calendar event start, the sort order, the
**Next delivery** sensor here and in the aggregator, Assist, and the hot-tier
poll lookahead. A separate canonical key would mean a suite-wide contract
change plus an aggregator change for a value only this carrier can fill, while
every existing surface kept showing the vaguer number.

Two constraints keep it honest:

- An early estimate keeps `planned_to`, so the window keeps a real span; a late
  one (past `planned_to`) drops it, and the window runs to the end of that day
  rather than ending before it starts (#54).
- The estimate is only adopted when it parses **and** falls on the window's
  own day. Anything else is a payload shape we have not seen, and PostNL's own
  window is kept.

Nothing is lost: `raw` is the untransformed intermediate dict, so the original
window start remains as `raw.planned_from` alongside `raw.expected_datetime`,
and as `extra.planned_delivery_time_window_start` once the parcel is on a route.

A consequence worth knowing: `postnl_parcel_delivery_time_changed` now also
fires when PostNL only shifts its estimate within an unchanged window. That is
the event doing its job — at the 15-minute hot cadence it is at most four
observations an hour, and only while the parcel is actually out for delivery.

## Resilience and caching

**One broken parcel no longer fails the refresh.** The active-path Track & Trace
call degrades per parcel: reuse the last good transform from `_parcel_cache`
(pruned each poll, against the receiver and sender lists together), else fall
back to GraphQL-only fields. `UpdateFailed` is the last resort, for when there is
nothing to show at all.

An HTTP error and a JSON answer without `colli` both count as a failed call. An
empty `colli` is different: that is how PostNL answers for a code it does not
know, so for a delivered parcel it is cached like any other answer. An active
parcel PostNL did know before keeps its previous data.

**Delivered parcels get history too.** The delivered short-circuit makes the
extra T&T call via `_delivered_history`. It is **non-fatal** — a
`RequestException` yields `None` — and cached per barcode so it happens at most
once per parcel ever. Failures are deliberately **not** cached, so the next poll
retries.

**A delivered parcel with a placeholder sender makes that call too.** When the
GraphQL `title` has no letter (PostNL sends `"0"` for a shop registered with only
a company name) or only repeats the barcode (a parcel without a shop, #69),
`_delivered_sender_company` reads `sender.names.companyName`
from T&T, under the same rules: non-fatal, cached per barcode, failures not
cached. With the history option on, `_delivered_history` fills that cache from
its own call. A normal title makes no call.

`receiver`, `weight` and `dimensions` come from native grams and millimetres,
converted to canonical kg and cm with the long edge as `length`. Delivered
parcels don't read them from T&T, so weight and dimensions are `None` there and
`receiver` is the GraphQL `receiverTitle`.

**A collected parcel stays a pickup.** A home delivery rerouted to a PostNL Point
can keep its home address type, so the delivered path also looks at the events:
those of the last poll before collection, or of a Track & Trace reply that was
read anyway. Without either (a restart after collection, with the history option
off) the address type is all there is; no extra call is made for it.

## Events and surfaces

**Incoming events** (`postnl_parcel_registered` / `_status_changed` /
`_delivered` / `_delivery_time_changed`) run over the **full receiver list**,
active plus delivered. A change *to* DELIVERED fires only `_delivered`; an
already-delivered parcel fires nothing; `registered` fires only for
not-yet-delivered new barcodes. `delivery_time_changed` fires only on a non-null
`planned_*` that differs. State lives in `_known_state` /
`_known_delivery_times`.

**Outgoing events** (`postnl_outgoing_parcel_status_changed` /
`_outgoing_parcel_delivered`) run over the **full `data['sender']`** list. Own
shipments *and* returns both land in `senderShipments`, so returns are covered
for free — no `isReturn` filtering needed. `delivered` wins the terminal hop,
and there is **no** outgoing `registered` or `delivery_time_changed`. State lives
in `_known_outgoing_state`.

`device_id` (from `_cached_device_id`) is on every payload.
`device_trigger.py` exposes six no-code triggers: four parcel, plus
`letter_announced` and the outgoing pair.

**Sensor cleanup is sensor-scoped**: filter `domain == "sensor"` before treating
an `{account_id}_*` unique_id as a barcode, else it deletes the refresh button
**and the letter image entities**. `_last_update` and every other non-parcel
`{account_id}_*` sensor must stay in `non_parcel_unique_ids`. Per-parcel sensors
are removed by the summary sensor — the old self-remove raced and left ghosts.

Also shipped: a refresh `button`, a diagnostic `last_update` sensor
(`coordinator.last_success_time`), and a deliveries `calendar` — read-only over
non-delivered receiver parcels, no extra API calls, enabled by default. Letters
are deliberately **not** on the calendar.

**Entities** use `has_entity_name` plus `translation_key` (no `_attr_name`),
icons in `icons.json` and translated units. Device name is `"PostNL (<email>)"`.
`_unrecorded_attributes` keeps parcel and letter lists — and `raw`, `extra` and
`history` — out of the recorder.

**Options flow** has no `entry.add_update_listener`; it calls
`async_schedule_reload` on submit. This is the account-based half of the suite's
two options models. Two collapsible sections remain — `delivered` and
`history`; the `polling` one went away with the interval option (see **Dynamic
polling** above).

## Fork / upstream relationship

Fork of [`arjenbos/ha-postnl`](https://github.com/arjenbos/ha-postnl). Marketplace
releases ship from this fork; fixes that also apply upstream are filed as
separate PRs against `arjenbos/main`.

(The old `CLAUDE.md` pointed at a `CHANGES.md` for cross-repo coordination.
No such file exists in this repo's history — if that coordination log lives
somewhere, record the real location here.)

Branding uses the upstream assets in `home-assistant/brands` — PostNL has a
stable core icon — unlike the other carriers' local `brand/` folders. This is the
one place the suite-wide branding rule does not apply.
