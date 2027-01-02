# Working in this repository

Home Assistant custom integration for PostNL parcel tracking **plus MyMail
letters and per-letter image entities**. Distributed via the Marketplace; not part of HA
core. **Silver** quality tier, minimum HA `2025.12.0`. A **fork** of
`arjenbos/ha-postnl`. Three APIs behind one bearer token.

Three places hold the knowledge, and they do not overlap:

| What | Where |
|---|---|
| How this integration is built, and why it is built that way | [`ARCHITECTURE.md`](ARCHITECTURE.md) — read it before touching `auth.py`, one of the three API clients, the image entity, or the status derivation. It also carries the fork/upstream relationship |
| Endpoint mechanics, payload shapes, status vocabularies | `carrier-research/postnl/api/` (private repo). **Never** duplicated into this repo |
| Suite-wide conventions | [`.github/CONVENTIONS.md`](https://github.com/ha-parcel-integrations/.github/blob/main/CONVENTIONS.md) |

This file is the short list of things an agent must not get wrong.

## Shared conventions — fetch when relevant

Don't fetch `CONVENTIONS.md` every session — fetch it **before** you act in one
of these areas:

| Before you … | Fetch `CONVENTIONS.md` § |
|---|---|
| touch entities, sensors, **image entity**, config/options flow, coordinator, diagnostics, translations | *Home Assistant developer docs* (the MyMail photos use the [image entity](https://developers.home-assistant.io/docs/core/entity/image) page). Don't rely on memory |
| add/rename a parcel field, a `ParcelStatus`, or a bus event; change first-refresh or unmapped-status logging | *Parcel contract* (this repo implements it; below is only where PostNL deviates) |
| consider "fixing" a lint/pattern the skill flags (`requests`/sync, inline client) | *Deliberate skill divergences* — don't re-flag |
| commit, bump, tag, release, or write release notes; add a feature without a test | *Workflow / Commits / Versioning / Testing* |

**Suite-wide tripwire, kept inline on purpose:** the first refresh runs in
`__init__.py` *before* `async_forward_entry_setups` — `async_setup_entry` sets
`entry.runtime_data` (the coordinator reads `runtime_data.auth`) then awaits
`coordinator.async_config_entry_first_refresh()`. From a forwarded platform HA
can't catch `ConfigEntryNotReady` and half-sets-up the entry. This also guarantees
`coordinator.letters` is populated before `image.py` registers its initial
entities. Runtime-only; do not move it back into a platform.

## Load-bearing PostNL decisions — do not refactor away

**Auth order is load-bearing** (`auth.py`): refresh-token exchange first, then a
full username/password re-login, then reauth as the last resort. **Don't
reorder.** `check_and_refresh_token` **preserves the old refresh token** when
PostNL omits a new one, and holds an `asyncio.Lock` (re-check inside) so two
callers never spend the same rotating token twice.

**The auth-error split stopped the "logged out once a day" bug — do not collapse
it.** Only `PostNLInvalidAuth` (a definitive credential rejection) escalates to
`ConfigEntryAuthFailed`/reauth. Every other `PostNLAuthError` (captcha,
rate-limit, changed login page, network blip) → generic `HomeAssistantError` →
retryable `UpdateFailed`/`ConfigEntryNotReady`. An unreachable login service is
`PostNLConnectionError`, which skips the re-login: the refresh token was not
refused, and the password has no business going to a service that is down. The
retryable group includes
`PostNLConsentRequired` (a consent screen in the redirects, #51), which only gets
its own form message. Reauth guards the account with
`async_set_unique_id` + `_abort_if_unique_id_mismatch`; the address is stripped,
and `_existing_unique_id` still matches older entries stored with a space.

**The login is the website's Universal Login — never go back to the
tenant-path Hosted Login**: it still answers, but rejects accounts and
passwords made after PostNL moved as `invalidCredentials` (#46).

**Only the login page's own `data-error-code` may raise `PostNLInvalidAuth`**,
and only when every code on the page is in `_CREDENTIAL_ERROR_CODES`. A
captcha, too many attempts, an unknown code, a page without one — all stay
retryable. **Don't go back to "sign-in failed ⇒ wrong password"**: that
reported a captcha as a bad password and dropped the session (#46). A page
with a `captcha` field is never submitted to. An error code outside that set and
a screen the redirects stop at each log a one-shot `WARNING` with the issue
link — most of these outcomes are inferred, and DEBUG is why #46's reporters saw
nothing in their logs.

**`login_api.userinfo()` returns `account_id` and `email` only.** PostNL sends
the whole profile; anything kept would land in the diagnostics download. Don't
widen it without redacting the new field.

**Tokens carry `issuer`; one without it is from the retired login** and is
re-minted by a re-login — never used (the current login does not know it) and
never refreshed. Don't drop the stamp from `_token_request`.

**Never read `coordinator.jouw_api` directly from outside the poll cycle — use
`coordinator.async_get_jouw_api()`.** The image entity fetches on demand, so the
cached client's baked-in token can be expired; reading it directly produced a 401
on every fetch until the next poll. (`_delivered_history` and
`transform_shipment` read it directly, but run inside `_async_update_data`'s own
chain — part of the poll cycle, not an exception.)

**`jouw.postnl.nl` is the universal backend — never route to `.be`.** The GraphQL
inbox is account-scoped (`.be` returns a byte-identical list); MyMail on `.be`
returns HTTP 400. A NL/BE dropdown is a no-op for parcels and breaks letters —
**do not add one.**

**The tracking hub's country is not the forbidden NL/BE dropdown** — it is part
of the public lookup itself, and the call still goes to `jouw.postnl.nl`. Only
the hub's device *link* follows the country, and that is decided in
`hub_userinfo`, never in the shared `build_device_info`: an account always links
to `jouw.postnl.nl`. An entry without `data["source"]` is an account: never
migrate or rewrite account entries to add one. `track_parcel` validates against
PostNL before storing (a deliberate divergence from the tracking-only siblings —
the lookup needs the postcode anyway), and **re-reads the code list after that
`await`** before writing it: a copy taken before the lookup let two quick calls
drop a code. `track_parcel` and `untrack_parcel` ignore a `postal_code` that is
no BE/NL postcode (the parcel card sends an account's e-mail slug there).
Removing a code — `untrack_parcel` or the hub options — clears its contents.
Hubs use a plain `OptionsFlow` + update listener; the account keeps
`OptionsFlowWithReload` and no listener. A hub's `unknown` placeholder (a code
with no answer yet) fires no events, **nor does its first real answer** — after
a restart that is often a long-delivered parcel; don't let it hop to
`_delivered`.

**Every `requests` call needs its explicit timeout** — `(10, 60)` on
`jouw_api`, `(10, 30)` on `login_api` and `tracking_api` — and every call to `login.postnl.nl`
needs the browser `USER_AGENT` from `const.py`, shared with `auth.py`'s login
flow. The anonymous `tracking_api` sends Home Assistant's own User-Agent:
`jouw.postnl.nl` answers it exactly as it answers a browser, so **don't** give
it the browser one. `requests` has no session-level default and a hang would block an executor
thread, and the whole refresh, forever; on `login_api.userinfo()`, which runs
inside `async_setup_entry`, it hung setup itself (#50).

**API clients are reused across polls**, rebuilt only on an
access-token change (`_api_token`); each owns a `requests.Session` pool that
would otherwise leak every poll. **Build every client with
`async_add_executor_job`**, never in the event loop: a new `requests.Session`
imports urllib3 on first use, a blocking-call warning at every start (#71).

**Letter image URLs require auth** — `PostNLLetterImage` fetches bytes
server-side and serves them via HA's authenticated image proxy. **Do not switch
to a redirect scheme.** MyMail's app-identification headers need bumping when
PostNL ships a new app version. Setup prunes `letter_image` entities of letters
that left while HA was down (#62) — **only** after a successful, non-empty
letters fetch; don't drop either guard.

**`map_parcel_status` prefers `observationCode` over the Dutch free text** —
`delivered` short-circuits, then `derive_observation_status` runs on **every**
active-path poll regardless of `CONF_INCLUDE_HISTORY` (that option gates only
whether `history` is *exposed*). Ordered substring patterns against
`statusPhase.message` are the fallback, only when derivation returns `None`. Raw
string always on `raw_status`, never `status`. PostNL's free text drifts wording
— five closed "unrecognised status" issues, one root cause — so **don't invert
this preference.** GraphQL's `delivered` flag is folded into the status
mapping (it wins there), and `delivered` is then `status is DELIVERED` — a
Track & Trace delivery still counts when GraphQL lags (#33); don't make GraphQL
the sole source again.

**Parcel contract:** `planned_*` go through `planned_window` (zone
`Europe/Amsterdam`) and are emptied at `at_pickup_point`, `returning` and
`delivered`; `pickup` is the `ServicePoint` address type, else any observation
that reached `at_pickup_point`, so it stays true once collected (a rerouted
parcel keeps its home address type: the coordinator passes `pickup_seen`, from
the last poll's events, never from its address type). `delivered_at` always has
an offset: PostNL's own time has none and is Dutch local time. `pickup_point`
is the name in the colli's `retailDeliveryLocation` (pending until a real parcel
shows it); a collected parcel costs one extra Track & Trace call, cached per
barcode. `next_delivery` skips a
parcel whose window has ended and the calendar shows a whole-day window as an
all-day event.

**`planned_from` carries PostNL's narrow ETA when there is one, and
`planned_to` never changes** (`_delivery_window_start`, #28). The estimate rides
on the canonical field because every surface — calendar, sort order, both
next-delivery sensors, Assist, the hot-tier lookahead — already reads it; a
separate key would have been a suite-wide contract change for a value only
PostNL can fill. It is adopted **only** when it parses and sits inside
`[planned_from, planned_to]`, and the untouched window start stays on
`raw.planned_from`. **Don't** split this into its own field, and don't "fix"
`delivery_time_changed` firing on an ETA-only shift — that is intended.

**A late ETA takes its end from PostNL's expected window** (`expected_to`), only
when the ETA has passed the planned window; otherwise the planned end stands.

**Removing an account entry revokes its refresh token, best effort**: a failure
logs one warning and never blocks the removal.

**Milestone vs meta carry-forward — do not undo.** Only milestone codes carry a
movement status; meta codes (ETA recalcs, enrichment) inherit the previous
milestone's stage so the timeline never bounces backward. Baseline before the
first milestone is `registered`. Unmapped codes stay `null` and do NOT carry
forward. **A fixed status for ETA codes is wrong by construction.**

**One broken parcel must not fail the refresh** — the active-path T&T call
degrades per parcel via `_parcel_cache` (pruned each poll against **both**
directions), else GraphQL-only
fields; `track_and_trace` raises on an HTTP error and on JSON without `colli`,
while an empty `colli` is PostNL's real answer for a code it does not know; `UpdateFailed` is the last resort. `_delivered_history` is non-fatal and
cached per barcode, but **failures are not cached** so the next poll retries.

**`extra` is an allowlist** next to `raw`, which stays unchanged until a later
major version removes it. `extra_fields.py` (account list),
`tracking_extra_fields.py` (Track & Trace) and `letter_extra_fields.py`
(letters, nothing published, so letters carry no `extra`) place every known
field in `EXTRA_FIELDS` or `WITHHELD_FIELDS`; `extra_common.py` does the work. A
field about the parcel or its delivery is published, unless it is personal, a
secret, only of use to the carrier, or already in a contract field. Codes that
open or sign in to something and live coordinates never are. A field other
carriers have too gets the shared name; one only this carrier has keeps its own
in snake_case, with its value untouched. Empty fields are left out; one in
neither set is logged once, by name only. Build `extra` from the carrier's
replies, never from `raw`, which renames and drops fields. On the two names both
replies have, the account list wins, as it does for `pickup`. A delivered parcel
has the Track & Trace fields only when one of the existing lookups read them
(`_delivered_colli_cache`); don't add a request for `extra`. The rules and the
shared names are in
[`EXTRA_FIELDS.md`](https://github.com/ha-parcel-integrations/.github/blob/main/EXTRA_FIELDS.md).

**`raw_usage.py` is temporary**: a repair issue for automations and scripts that
seem to read `raw`. It searches their text, so it can miss one or name one too
many. It only runs once Home Assistant has started, and the issue is cleared
when the last entry is *removed*, not unloaded: deleting an issue also forgets
that the user ignored it. Remove it together with `raw`.

**Keep `docs/api-fields.md` and `docs/api-fields/` current, in the same
commit**, when PostNL sends a field or value we did not know, a field moves
between the two sets or gets another name, the integration starts or stops using
a field, or a real response confirms a type. A test compares the field names,
the `extra` names and the headings. It does not notice a stale *Type*, *Used by*
or *Why*, so check those yourself.

**Diagnostics hold the full redacted replies** (`coordinator.payloads`), because
`extra` is a selection. People paste them in public issues, so a new field that
can name a person, place or code goes in `TO_REDACT_PAYLOAD`. For the same
reason no warning may show a shipment's `key`, which ends in the postcode: log
the barcode, and the error text through `_without_postcode`.

**The user's `contents` overlay copies the parcel** (`_apply_contents`) — a parcel can be the `_parcel_cache` fallback, and mutating it would keep a cleared value alive. The carrier fills `contents` nowhere; `update_contents` is the only source.

**Sensor cleanup is sensor-scoped**: filter `domain == "sensor"` before treating
an `{account_id}_*` unique_id as a barcode, else it deletes the refresh button
**and the letter image entities**. `_last_update` and every other non-parcel
`{account_id}_*` sensor **must** stay in `non_parcel_unique_ids`. Per-parcel
sensors are removed by the summary sensor (self-remove raced and left ghosts).

**Options flow** is an `OptionsFlowWithReload` and has no
`entry.add_update_listener` (the two may not be combined). Don't call
`async_schedule_reload` from the submit instead: that reload starts before the
new options are saved. Two sections left, `delivered` and `history`.

**Polling cadence is not configurable — don't add the option back.** The
Section 2.2 account-based algorithm always runs: `_async_update_data` recomputes
`update_interval` at the end of every refresh (quiet window 00:00–06:00 with two
anchors, hot 15 min / mid 45 min, never a full stop because the mid-tier poll is
also how a new shipment or letter is discovered, plus a per-install stagger).
Mail piggybacks on whatever cadence parcels are running at — **no separate
letter cadence.** The `refresh_interval` dropdown (Phase 1, 4.8.0) is gone; a
stale stored value is never read. Full model:
[`ARCHITECTURE.md`](ARCHITECTURE.md).

**Events** — incoming run over the **full receiver list** (active + delivered):
the hop *to* DELIVERED fires only `_delivered`, already-delivered fires nothing,
`registered` only for not-yet-delivered new barcodes. Outgoing run over the
**full `data['sender']`** list — own shipments *and* returns both land in
`senderShipments`, so returns are covered for free; **no** outgoing `registered`
/ `delivery_time_changed`.

## Planned / skipped

- **Planned (next major)**: exception translations; per-letter events (e.g.
  `postnl_letter_received`) instead of the watch-the-count workaround.
- **Skipped on purpose**: slimming `extra_state_attributes` (recorder handled);
  `async-dependency` / `inject-websession` (Platinum) — the APIs use `requests`
  via executor jobs, aiohttp would be a big refactor for marginal gain.

## Running tests

```
python -m pytest tests/ --cov=custom_components.postnl
```

Coverage must stay **above 95%** (silver `test-coverage` rule). Run before
committing. A code change updates the README, `ARCHITECTURE.md` and this file in
the same commit; API mechanics go to `carrier-research/postnl/api/`, never here.
