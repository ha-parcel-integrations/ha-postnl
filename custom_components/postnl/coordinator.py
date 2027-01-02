# SPDX-License-Identifier: Apache-2.0
# Derived from https://github.com/arjenbos/ha-postnl, Copyright (c) 2023 Arjen Bos; modified.
"""Data update coordinator for the postnl integration."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import logging
from typing import Any

from gql.transport.exceptions import TransportError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
import requests

from .auth import AsyncConfigEntryAuth
from .const import (
    CONF_INCLUDE_HISTORY,
    DEFAULT_INCLUDE_HISTORY,
    DOMAIN,
    HOT_INTERVAL_MINUTES,
    HOT_LOOKAHEAD_HOURS,
    MID_INTERVAL_MINUTES,
    QUIET_WINDOW_END_HOUR,
    QUIET_WINDOW_START_HOUR,
    STAGGER_MINUTES,
    ParcelStatus,
)
from .contents import ContentsStore, normalize_code
from .extra_fields import FIELDS as SHIPMENT_FIELDS
from .graphql import PostNLGraphql
from .jouw_api import PostNLJouwAPI
from .letters import extract_letters
from .parcels import (
    _apply_delivered_filter,
    _colli_window,
    _extract_observations,
    _party_name,
    build_history,
    expected_window_end,
    is_placeholder_title,
    normalize_parcel,
    retail_point_name,
    sort_parcels_by_ts,
    visited_pickup_point,
)
from .tracking_extra_fields import FIELDS as TRACKING_FIELDS

_LOGGER = logging.getLogger(__name__)


def _apply_contents(store: ContentsStore, parcel: dict) -> dict:
    """Put the user's own contents text over the carrier's, when there is one.

    Returns a copy: a parcel can be the cached fallback of an earlier poll, and
    clearing the text has to bring the carrier's value back.
    """
    barcode = parcel.get("barcode")
    user_value = store.get(barcode) if barcode else None
    if user_value is None:
        return parcel
    return {**parcel, "contents": user_value}


def _known_codes(parcels: list[dict]) -> frozenset[str]:
    return frozenset(
        normalize_code(parcel["barcode"]) for parcel in parcels if parcel.get("barcode")
    )


def _stagger_minutes(entry_id: str) -> int:
    """Deterministic per-install offset, stable across restarts."""
    digest = hashlib.sha256(entry_id.encode()).hexdigest()
    return int(digest, 16) % STAGGER_MINUTES


def _in_quiet_window(moment: datetime) -> bool:
    """Whether ``moment`` (local time) falls in the no-polling window."""
    return QUIET_WINDOW_START_HOUR <= moment.hour < QUIET_WINDOW_END_HOUR


def _next_anchor(now: datetime) -> datetime:
    """Return the next of the two daily anchors (00:00 / 06:00 local)."""
    six_today = now.replace(
        hour=QUIET_WINDOW_END_HOUR, minute=0, second=0, microsecond=0
    )
    if now < six_today:
        return six_today
    return (now + timedelta(days=1)).replace(
        hour=QUIET_WINDOW_START_HOUR, minute=0, second=0, microsecond=0
    )


def _hottest_tier_minutes(active_parcels: list[dict], now: datetime) -> int:
    """Tier for the account-based model.

    Unlike a barcode-based coordinator this never returns ``None`` — a single
    account call already returns the full receiver + sender + letters state,
    so the mid-tier poll is also the only way to discover a new shipment.
    """
    for parcel in active_parcels:
        if parcel["status"] != ParcelStatus.OUT_FOR_DELIVERY:
            continue
        planned_from = parcel.get("planned_from")
        if not planned_from:
            return HOT_INTERVAL_MINUTES
        planned_dt = dt_util.parse_datetime(planned_from)
        if planned_dt is None:
            return HOT_INTERVAL_MINUTES
        if dt_util.as_utc(now) >= dt_util.as_utc(planned_dt) - timedelta(
            hours=HOT_LOOKAHEAD_HOURS
        ):
            return HOT_INTERVAL_MINUTES

    return MID_INTERVAL_MINUTES


# Home Assistant floors the loop time when it schedules a refresh, so a poll
# aimed exactly at an anchor can fire up to a second early, land just outside
# the quiet window and reschedule itself for the same anchor in a tight loop.
_ANCHOR_SLACK = timedelta(seconds=2)


def _next_update_interval(now: datetime, tier_minutes: int, entry_id: str) -> timedelta:
    """Turn a tier into the coordinator's next ``update_interval``.

    Clamp the naive next-due time forward to the next anchor whenever it
    would land inside the quiet window — including when ``now`` itself is
    already inside it (an anchor poll computing its own follow-up).
    """
    if _in_quiet_window(now):
        return _next_anchor(now) - now + _ANCHOR_SLACK

    stagger = timedelta(minutes=_stagger_minutes(entry_id))
    candidate = now + timedelta(minutes=tier_minutes) + stagger
    if _in_quiet_window(candidate):
        return _next_anchor(now) - now + _ANCHOR_SLACK
    return candidate - now


def _company_name(colli: dict | None) -> str | None:
    """Return the T&T ``sender.names.companyName`` of a colli, or ``None``."""
    return (
        (((colli or {}).get("sender") or {}).get("names") or {}).get("companyName")
        or ""
    ).strip() or None


def _without_postcode(exception: Exception, shipment: dict) -> str:
    """Return the error text with the lookup key, which ends in the postcode, cut."""
    text = str(exception)
    key = shipment.get("key")
    return text.replace(key, str(shipment.get("barcode"))) if key else text


class PostNLCoordinator(DataUpdateCoordinator):
    """Coordinator for the postnl integration."""

    config_entry: ConfigEntry
    data: dict[str, list[dict]]

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize PostNL coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="PostNL",
            # Recomputed at the end of every refresh — start on the hot
            # cadence so the first poll after setup happens promptly,
            # whatever it turns out to find.
            update_interval=timedelta(minutes=HOT_INTERVAL_MINUTES),
        )
        self.contents_store = ContentsStore(hass, entry.entry_id)
        # Every code the account lists, delivered ones past the retention filter
        # included: update_contents asks which account a code belongs to.
        self.known_codes: frozenset[str] = frozenset()
        self.delivered_receiver: list[dict] = []
        self.delivered_sender: list[dict] = []
        self.letters: list[dict] = []
        # API clients are reused across polls (each PostNLJouwAPI owns a
        # requests.Session with a connection pool); they are only rebuilt
        # when the access token actually changes.
        self.graphq_api: PostNLGraphql | None = None
        self.jouw_api: PostNLJouwAPI | None = None
        self._api_token: str | None = None
        # barcode -> last seen ParcelStatus. ``None`` on the first refresh so
        # we can suppress events for parcels that already existed when the
        # integration started (we do not know their previous state).
        self._known_state: dict[str, ParcelStatus] | None = None
        # barcode -> last seen (planned_from, planned_to) tuple. Mirrors
        # ``_known_state`` for delivery-time-change detection.
        self._known_delivery_times: dict[str, tuple[str | None, str | None]] | None = (
            None
        )
        # barcode -> last seen ParcelStatus for *outgoing* (sender) parcels —
        # own sent shipments and returns both land in senderShipments. Tracked
        # over the full sender list so a status change or a
        # transition-to-delivered fires an outgoing event. ``None`` on the
        # first refresh for the same suppression reason as ``_known_state``.
        self._known_outgoing_state: dict[str, ParcelStatus] | None = None
        # Letter ids seen on the previous successful letters fetch. ``None``
        # on the first refresh for the same reason — we do not want to fire
        # ``postnl_letter_announced`` for every letter that already existed.
        self._known_letter_ids: set[str] | None = None
        # barcode -> last successfully transformed (normalized) parcel, so a
        # transient Track & Trace failure for one parcel degrades to its
        # previous data instead of failing the whole refresh.
        self._parcel_cache: dict[str, dict] = {}
        # barcode -> history timeline for *delivered* parcels. A delivered
        # parcel's history never changes, so the extra T&T call is made at
        # most once per barcode instead of on every poll.
        self._delivered_history_cache: dict[str, list[dict] | None] = {}
        # barcode -> ``sender.names.companyName`` for *delivered* parcels whose
        # GraphQL title is a placeholder such as "0". Fetched at most once per
        # barcode, like the history above.
        self._delivered_sender_cache: dict[str, str | None] = {}
        # barcode -> pickup point name for *delivered* pickup parcels, fetched
        # at most once per barcode too.
        self._delivered_point_cache: dict[str, str | None] = {}
        # barcode -> Track & Trace reply of a *delivered* parcel, whichever of
        # the three lookups above made it, so ``extra`` keeps its fields.
        self._delivered_colli_cache: dict[str, dict] = {}
        # The full replies, for diagnostics only.
        self._shipments: list[dict] = []
        self._colli_replies: dict[str, dict] = {}
        # Cached device id for this account, attached to every fired event so
        # device-trigger automations can filter to a specific PostNL account.
        # ``None`` until the device exists (i.e. the sensors are set up).
        self._cached_device_id: str | None = None
        # Timestamp of the last successful poll, surfaced by a diagnostic
        # sensor so users can alert on a silently-stale integration (the
        # count sensors only change when a value changes, not every poll).
        self.last_success_time: datetime | None = None
        # Tier last computed by _hottest_tier_minutes — surfaced in
        # diagnostics. None until the first successful refresh.
        self._current_tier_minutes: int | None = None
        _LOGGER.debug(
            "PostNLCoordinator initialized with update interval: %s",
            self.update_interval,
        )

    @property
    def letters_fetched(self) -> bool:
        """Whether a letters fetch has succeeded since setup."""
        return self._known_letter_ids is not None

    @property
    def current_tier_minutes(self) -> int | None:
        """Tier minutes computed on the last refresh (diagnostics only)."""
        return self._current_tier_minutes

    @property
    def payloads(self) -> dict[str, list[dict]]:
        """Return the full replies, for diagnostics only: ``extra`` is a selection."""
        return {
            "shipments": self._shipments,
            "track_and_trace": list(self._colli_replies.values()),
        }

    def _device_id(self) -> str | None:
        """Resolve (and cache) this account's device id for event payloads.

        Looked up from the device registry by config entry. Stays ``None``
        until the device has been registered (the sensors create it on first
        setup), which is harmless because events are suppressed on the very
        first refresh anyway.
        """
        if self._cached_device_id is not None:
            return self._cached_device_id
        registry = dr.async_get(self.hass)
        device = next(
            iter(
                dr.async_entries_for_config_entry(registry, self.config_entry.entry_id)
            ),
            None,
        )
        if device is not None:
            self._cached_device_id = device.id
        return self._cached_device_id

    async def async_get_jouw_api(self) -> PostNLJouwAPI:
        """Return ``jouw_api``, refreshing the bearer token first if it has expired.

        Every poll goes through ``_async_update_data`` below, which always
        refreshes before use — but ``PostNLLetterImage.async_image()`` calls this
        on demand, whenever a client actually requests the photo, independently of
        the poll cycle. ``jouw_api`` bakes its bearer token into the
        ``requests.Session`` once at construction (see its docstring) and is only
        rebuilt here when the token has actually changed, same as
        ``_async_update_data`` — so a poll shortly after an on-demand image fetch
        does not throw away a connection pool for nothing.
        """
        auth: AsyncConfigEntryAuth = self.config_entry.runtime_data.auth
        await auth.check_and_refresh_token()
        if self.jouw_api is None or auth.access_token != self._api_token:
            self._api_token = auth.access_token
            self.graphq_api = await self.hass.async_add_executor_job(
                PostNLGraphql, self._api_token
            )
            self.jouw_api = await self.hass.async_add_executor_job(
                PostNLJouwAPI, self._api_token
            )
        return self.jouw_api

    async def _async_update_data(self) -> dict[str, list[dict]]:
        try:
            return await self._async_poll()
        except Exception:
            # The base class keeps the last interval after a failure, which
            # after an overnight poll is the whole quiet window.
            now = dt_util.now()
            receiver = (self.data or {}).get("receiver", [])
            self.update_interval = _next_update_interval(
                now,
                _hottest_tier_minutes(
                    [p for p in receiver if not p.get("delivered")], now
                ),
                self.config_entry.entry_id,
            )
            raise

    async def _async_poll(self) -> dict[str, list[dict]]:
        _LOGGER.debug("Starting data update for PostNL.")
        try:
            _LOGGER.debug("Authenticating with PostNL API.")
            jouw_api = await self.async_get_jouw_api()
            graphq_api = self.graphq_api
            if graphq_api is None:
                raise UpdateFailed("PostNL GraphQL client is not initialised")

            data: dict[str, list[dict]] = {"receiver": [], "sender": []}

            shipments = await self.hass.async_add_executor_job(graphq_api.shipments)

            _LOGGER.debug("Shipments fetched: %s", shipments)
            tracked = shipments.get("trackedShipments") or {}
            receiver_shipments = tracked.get("receiverShipments") or []
            sender_shipments = tracked.get("senderShipments") or []
            self._shipments = [*receiver_shipments, *sender_shipments]
            data["receiver"] = await asyncio.gather(
                *(self.transform_shipment(shipment) for shipment in receiver_shipments)
            )
            data["sender"] = await asyncio.gather(
                *(self.transform_shipment(shipment) for shipment in sender_shipments)
            )

            data["receiver"] = sort_parcels_by_ts(
                [_apply_contents(self.contents_store, p) for p in data["receiver"]],
                "planned_from",
            )
            data["sender"] = sort_parcels_by_ts(
                [_apply_contents(self.contents_store, p) for p in data["sender"]],
                "planned_from",
            )
            self.known_codes = _known_codes(data["receiver"] + data["sender"])

            # Keep the fallback/history caches bounded to barcodes PostNL
            # still reports; anything older can never be needed again.
            current_barcodes = {
                p["barcode"]
                for p in data["receiver"] + data["sender"]
                if p.get("barcode")
            }
            self._parcel_cache = {
                k: v for k, v in self._parcel_cache.items() if k in current_barcodes
            }
            self._delivered_history_cache = {
                k: v
                for k, v in self._delivered_history_cache.items()
                if k in current_barcodes
            }
            self._delivered_sender_cache = {
                k: v
                for k, v in self._delivered_sender_cache.items()
                if k in current_barcodes
            }
            self._delivered_point_cache = {
                k: v
                for k, v in self._delivered_point_cache.items()
                if k in current_barcodes
            }
            self._delivered_colli_cache = {
                k: v
                for k, v in self._delivered_colli_cache.items()
                if k in current_barcodes
            }
            self._colli_replies = {
                k: v for k, v in self._colli_replies.items() if k in current_barcodes
            }

            # Incoming events over the full receiver list (active + delivered),
            # so the transition to delivered is visible in one set — mirrors
            # the outgoing events below.
            self._fire_change_events(data["receiver"])
            self._known_state = {
                p["barcode"]: p["status"] for p in data["receiver"] if p.get("barcode")
            }
            self._known_delivery_times = {
                p["barcode"]: (p.get("planned_from"), p.get("planned_to"))
                for p in data["receiver"]
                if p.get("barcode")
            }

            delivered_receiver = [p for p in data["receiver"] if p.get("delivered")]
            self.delivered_receiver = sort_parcels_by_ts(
                self._apply_delivered_filter(delivered_receiver),
                "delivered_at",
                descending=True,
            )

            # Outgoing events over the full sender list (active + delivered),
            # so a hop from in-transit to delivered is visible in one set.
            self._fire_outgoing_change_events(data["sender"])
            self._known_outgoing_state = {
                p["barcode"]: p["status"] for p in data["sender"] if p.get("barcode")
            }

            delivered_sender = [p for p in data["sender"] if p.get("delivered")]
            self.delivered_sender = sort_parcels_by_ts(
                self._apply_delivered_filter(delivered_sender),
                "delivered_at",
                descending=True,
            )

            try:
                letters_payload = await self.hass.async_add_executor_job(
                    jouw_api.letters
                )
                self.letters = extract_letters(letters_payload)
                self._fire_letter_events(self.letters)
                self._known_letter_ids = {
                    letter["id"] for letter in self.letters if letter.get("id")
                }
            except requests.exceptions.RequestException as exception:
                _LOGGER.warning("PostNL letters fetch failed: %s", exception)

            _LOGGER.info(
                "Updated PostNL data: %d receiver packages, %d sender packages, %d delivered shown, %d letters.",
                len(data["receiver"]),
                len(data["sender"]),
                len(self.delivered_receiver),
                len(self.letters),
            )

            self.last_success_time = datetime.now(UTC)

            active_receiver = [p for p in data["receiver"] if not p.get("delivered")]
            now = dt_util.now()
            self._current_tier_minutes = _hottest_tier_minutes(active_receiver, now)
            self.update_interval = _next_update_interval(
                now, self._current_tier_minutes, self.config_entry.entry_id
            )

        except ConfigEntryAuthFailed:
            raise
        except HomeAssistantError as exception:
            raise UpdateFailed("Authentication failed") from exception
        except (requests.exceptions.RequestException, TransportError) as exception:
            raise UpdateFailed(
                f"Unable to update PostNL data: {exception}"
            ) from exception
        else:
            return data

    def _fire_change_events(self, parcels: list[dict]) -> None:
        """Fire events for newly-registered parcels and parcel transitions.

        Silent on the very first refresh — we cannot reliably know which
        parcels are "new" to the user vs. "already there before HA started".
        From the second refresh onward, every not-yet-delivered parcel that
        was not present before yields one ``postnl_parcel_registered`` event,
        every parcel whose normalised status transitions **to** ``DELIVERED``
        yields one ``postnl_parcel_delivered`` event, every other status
        change yields one ``postnl_parcel_status_changed`` event, and every
        parcel whose ``planned_from`` or ``planned_to`` changed to a non-null
        value yields one ``postnl_parcel_delivery_time_changed`` event.
        ``delivered`` takes precedence over ``status_changed`` for the
        terminal hop, and a parcel first seen already-delivered fires
        nothing — mirroring the outgoing events.
        """
        if self._known_state is None:
            return

        known_times = self._known_delivery_times or {}
        device_id = self._device_id()

        for parcel in parcels:
            barcode = parcel.get("barcode")
            if not barcode:
                continue
            new_status = parcel["status"]
            if barcode not in self._known_state:
                if new_status != ParcelStatus.DELIVERED:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_registered",
                        {**parcel, "device_id": device_id},
                    )
                continue

            if self._known_state[barcode] != new_status:
                if new_status == ParcelStatus.DELIVERED:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_delivered",
                        {**parcel, "device_id": device_id},
                    )
                else:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_status_changed",
                        {
                            **parcel,
                            "device_id": device_id,
                            "old_status": self._known_state[barcode],
                            "new_status": new_status,
                        },
                    )

            old_from, old_to = known_times.get(barcode, (None, None))
            new_from = parcel.get("planned_from")
            new_to = parcel.get("planned_to")
            # Fire only when at least one of the two ends up with a real
            # (non-null) value AND that value differs from the last-known
            # one. value -> null transitions are intentionally silent —
            # they mean the carrier dropped the ETA, which is not what
            # users want to be paged about.
            from_changed = new_from is not None and new_from != old_from
            to_changed = new_to is not None and new_to != old_to
            if from_changed or to_changed:
                self.hass.bus.async_fire(
                    f"{DOMAIN}_parcel_delivery_time_changed",
                    {
                        **parcel,
                        "device_id": device_id,
                        "old_planned_from": old_from,
                        "new_planned_from": new_from,
                        "old_planned_to": old_to,
                        "new_planned_to": new_to,
                    },
                )

    def _fire_outgoing_change_events(self, parcels: list[dict]) -> None:
        """Fire status/delivered events for outgoing (sender) parcels.

        Silent on the very first refresh (``_known_outgoing_state is None``),
        matching ``_fire_change_events``. From the second refresh onward, every
        outgoing parcel whose normalised status transitions **to**
        ``DELIVERED`` yields one ``postnl_outgoing_parcel_delivered`` event, and
        every other status change yields one
        ``postnl_outgoing_parcel_status_changed`` event. ``delivered`` takes
        precedence over ``status_changed`` for that final transition, so the
        terminal hop fires exactly one (dedicated) event, not both. A parcel
        that is already delivered the first time it is seen never fires (its
        status did not change). There is no outgoing ``registered`` or
        ``delivery_time_changed`` event — those are intentionally out of scope.
        """
        if self._known_outgoing_state is None:
            return

        device_id = self._device_id()

        for parcel in parcels:
            barcode = parcel.get("barcode")
            if not barcode or barcode not in self._known_outgoing_state:
                continue
            old_status = self._known_outgoing_state[barcode]
            new_status = parcel["status"]
            if new_status == old_status:
                continue

            if new_status == ParcelStatus.DELIVERED:
                self.hass.bus.async_fire(
                    f"{DOMAIN}_outgoing_parcel_delivered",
                    {**parcel, "device_id": device_id},
                )
            else:
                self.hass.bus.async_fire(
                    f"{DOMAIN}_outgoing_parcel_status_changed",
                    {
                        **parcel,
                        "device_id": device_id,
                        "old_status": old_status,
                        "new_status": new_status,
                    },
                )

    def _fire_letter_events(self, letters: list[dict]) -> None:
        """Fire ``postnl_letter_announced`` for newly-seen letter ids.

        Silent on the very first refresh — we cannot tell which letters
        are "new" vs "already announced before HA started". From the
        second refresh onward, every letter whose id was not present in
        the previous successful fetch yields one event with the full
        letter payload plus ``carrier: "PostNL"``.
        """
        if self._known_letter_ids is None:
            return
        device_id = self._device_id()
        for letter in letters:
            letter_id = letter.get("id")
            if not letter_id or letter_id in self._known_letter_ids:
                continue
            self.hass.bus.async_fire(
                f"{DOMAIN}_letter_announced",
                {**letter, "carrier": "PostNL", "device_id": device_id},
            )

    def _apply_delivered_filter(self, parcels: list[dict]) -> list[dict]:
        """Trim the delivered receiver list according to the configured options."""
        return _apply_delivered_filter(parcels, self.config_entry)

    @property
    def _include_history(self) -> bool:
        """Whether the opt-in per-parcel history option is enabled."""
        return bool(
            self.config_entry.options.get(CONF_INCLUDE_HISTORY, DEFAULT_INCLUDE_HISTORY)
        )

    def _colli_from(self, details: dict[str, Any], barcode: str | None) -> Any:
        """Pick the parcel out of a fresh Track & Trace reply."""
        colli = (details.get("colli") or {}).get(barcode) if barcode else None
        if barcode and colli:
            TRACKING_FIELDS.warn_unknown_fields(colli)
            self._colli_replies[barcode] = colli
        return colli

    def _delivered_colli(self, details: dict[str, Any], barcode: str | None) -> Any:
        """Like ``_colli_from``, and keep the reply of a delivered parcel."""
        colli = self._colli_from(details, barcode)
        if barcode and colli:
            self._delivered_colli_cache[barcode] = colli
        return colli

    def _delivered_history(self, shipment) -> list[dict] | None:
        """Fetch a history timeline for a delivered shipment (opt-in only).

        The active path gets observations from the Track & Trace call it
        already makes, but delivered parcels normally skip that call. When the
        history option is on we make the extra call here so delivered parcels
        have history too. A delivered parcel's history never changes,
        so a successful fetch is cached per barcode — one call per parcel
        ever, not one per poll. A failure is non-fatal — history is a
        nice-to-have, so we log and fall back to ``None`` (uncached, so the
        next poll retries) rather than failing the whole refresh.
        """
        if not self._include_history:
            return None
        barcode = shipment.get("barcode")
        if barcode and barcode in self._delivered_history_cache:
            return self._delivered_history_cache[barcode]
        jouw_api = self.jouw_api
        if jouw_api is None:
            return None
        try:
            details = jouw_api.track_and_trace(shipment["key"])
        except requests.exceptions.RequestException as exception:
            _LOGGER.warning(
                "History fetch failed for delivered shipment %s: %s",
                shipment.get("barcode"),
                _without_postcode(exception, shipment),
            )
            return None
        colli = self._delivered_colli(details, shipment["barcode"])
        history = build_history(_extract_observations(colli)) if colli else None
        if barcode:
            self._delivered_history_cache[barcode] = history
            # Same call, so these cost nothing extra here.
            self._delivered_sender_cache[barcode] = _company_name(colli)
            self._delivered_point_cache[barcode] = retail_point_name(colli)
        return history

    def _delivered_sender_company(self, shipment) -> str | None:
        """Fetch the shop's company name for a delivered placeholder parcel.

        Only called when the GraphQL title has no letter (PostNL sends "0"
        when a shop registers the parcel with a company name only). Delivered
        parcels skip the Track & Trace call, so without this the placeholder
        would stay the sender after a restart, or for a parcel first seen as
        delivered. The result is cached per barcode: one call per placeholder
        parcel, ever. With the history option on, ``_delivered_history``
        already fills the cache from its own call. A failure is non-fatal and
        not cached, so the next poll retries.
        """
        barcode = shipment.get("barcode")
        if barcode and barcode in self._delivered_sender_cache:
            return self._delivered_sender_cache[barcode]
        jouw_api = self.jouw_api
        if jouw_api is None:
            return None
        try:
            details = jouw_api.track_and_trace(shipment["key"])
        except requests.exceptions.RequestException as exception:
            _LOGGER.warning(
                "Sender fetch failed for delivered shipment %s: %s",
                shipment.get("barcode"),
                _without_postcode(exception, shipment),
            )
            return None
        colli = self._delivered_colli(details, barcode)
        company = _company_name(colli)
        if barcode:
            self._delivered_sender_cache[barcode] = company
            self._delivered_point_cache[barcode] = retail_point_name(colli)
        return company

    def _delivered_pickup_point(self, shipment) -> str | None:
        """Fetch the pickup point's name for a collected parcel.

        Only called for a parcel bound for a PostNL Point; the name must stay
        filled after collection. Cached per barcode like the sender above, and
        a failure is non-fatal and not cached, so the next poll retries.
        """
        barcode = shipment.get("barcode")
        if not barcode:
            return None
        if barcode in self._delivered_point_cache:
            return self._delivered_point_cache[barcode]
        jouw_api = self.jouw_api
        if jouw_api is None:
            return None
        try:
            details = jouw_api.track_and_trace(shipment["key"])
        except requests.exceptions.RequestException as exception:
            _LOGGER.warning(
                "Pickup point fetch failed for delivered shipment %s: %s",
                shipment.get("barcode"),
                _without_postcode(exception, shipment),
            )
            return None
        point = retail_point_name(self._delivered_colli(details, barcode))
        self._delivered_point_cache[barcode] = point
        return point

    async def transform_shipment(self, shipment) -> dict:
        """Transform a raw shipment into the canonical parcel shape."""
        _LOGGER.debug("Updating %s", shipment.get("key"))

        SHIPMENT_FIELDS.warn_unknown_fields(shipment)
        receiver_title = (shipment.get("receiverTitle") or "").strip() or None
        # ``title`` may arrive with a leading space, like ``receiverTitle``.
        title = (shipment.get("title") or "").strip() or None
        # ``sourceDisplayName`` is *not* the sender: it is the display name of
        # the account a shipment is shared from (paired with
        # ``sourceAccountId``). It is null for your own parcels and holds the
        # housemate's name for parcels you only see through shared visibility
        # in the PostNL app (#13). Kept raw so that signal survives.
        source_display_name = (shipment.get("sourceDisplayName") or "").strip() or None

        try:
            if shipment.get("delivered"):
                _LOGGER.debug(
                    "%s already delivered, no need to call jouw.postnl.",
                    shipment.get("key"),
                )

                # Delivered short-circuits the Track & Trace call, so there's no
                # ``colli.recipient.names.personName`` to read — the GraphQL
                # ``receiverTitle`` is the equivalent. No weight/dimensions
                # available on this path; the suite contract accepts those as
                # ``None``. History is the one exception: when the opt-in
                # option is on we make an extra T&T call for the timeline.
                history = await self.hass.async_add_executor_job(
                    self._delivered_history, shipment
                )
                # A placeholder title ("0", or the barcode itself): get the
                # shop's company name, once per barcode (see
                # ``_delivered_sender_company``). A normal title costs nothing.
                company = None
                if is_placeholder_title(title, shipment.get("barcode")):
                    company = await self.hass.async_add_executor_job(
                        self._delivered_sender_company, shipment
                    )
                barcode = shipment.get("barcode")
                # The last poll before collection; its address type may have
                # changed since, so only the events count.
                before = self._parcel_cache.get(barcode, {}) if barcode else {}
                pickup_seen = visited_pickup_point(
                    before.get("raw", {}).get("observations")
                ) or visited_pickup_point(
                    _extract_observations(self._delivered_colli_cache.get(barcode, {}))
                )
                pickup_point = None
                if pickup_seen or shipment.get("deliveryAddressType") == "ServicePoint":
                    pickup_point = await self.hass.async_add_executor_job(
                        self._delivered_pickup_point, shipment
                    ) or before.get("pickup_point")
                return normalize_parcel(
                    {
                        "key": shipment.get("key"),
                        "barcode": shipment.get("barcode"),
                        "name": title,
                        "url": shipment.get("detailsUrl"),
                        "shipment_type": shipment.get("shipmentType"),
                        "receiver_title": receiver_title,
                        "receiver": receiver_title,
                        "source_display_name": source_display_name,
                        "sender_company": company,
                        "status_message": "Pakket is bezorgd",
                        "delivered": shipment.get("delivered"),
                        "delivery_date": shipment.get("deliveredTimeStamp"),
                        "delivery_address_type": shipment.get("deliveryAddressType"),
                        "planned_date": None,
                        "planned_from": None,
                        "planned_to": None,
                        "expected_datetime": None,
                        "expected_to": None,
                        "pickup_point": pickup_point,
                        "dimensions": None,
                    },
                    history=history,
                    shipment=shipment,
                    colli=self._delivered_colli_cache.get(barcode),
                    pickup_seen=pickup_seen,
                )

            _LOGGER.debug(
                "Fetching Track and Trace details for shipment %s.", shipment["key"]
            )
            jouw_api = self.jouw_api
            if jouw_api is None:
                raise UpdateFailed("PostNL API client is not initialised")
            try:
                track_and_trace_details = await self.hass.async_add_executor_job(
                    jouw_api.track_and_trace, shipment["key"]
                )
            except requests.exceptions.RequestException as exception:
                # One broken T&T call must not fail the whole refresh. Degrade
                # per parcel: reuse the last successful transform when we have
                # one, otherwise fall through with the GraphQL-only fields.
                barcode = shipment.get("barcode")
                cached = self._parcel_cache.get(barcode) if barcode else None
                if cached is not None:
                    _LOGGER.warning(
                        "Track & Trace failed for shipment %s; reusing previous data: %s",
                        barcode,
                        _without_postcode(exception, shipment),
                    )
                    return cached
                _LOGGER.warning(
                    "Track & Trace failed for shipment %s; using shipment fields only: %s",
                    barcode,
                    _without_postcode(exception, shipment),
                )
                track_and_trace_details = {}

            if not track_and_trace_details.get("colli"):
                _LOGGER.debug("No colli found for shipment %s.", shipment["key"])
                _LOGGER.debug("Track and Trace response: %s", track_and_trace_details)

            colli = self._colli_from(track_and_trace_details, shipment["barcode"])
            if not colli and (cached := self._parcel_cache.get(shipment["barcode"])):
                # PostNL knew this parcel before; don't drop it to unknown.
                return cached

            status_message = "Unknown"
            planned_date = planned_from = planned_to = expected_datetime = None
            recipient_name: str | None = None
            sender_company: str | None = None
            native_dimensions: dict | None = None
            history = None
            observations: list[dict] = []

            if colli:
                _LOGGER.debug(
                    "Colli details found for shipment %s: %s", shipment["key"], colli
                )
                if colli.get("routeInformation") or colli.get("eta"):
                    planned_date, planned_from, planned_to, expected_datetime = (
                        _colli_window(colli)
                    )
                else:
                    planned_date = shipment.get("deliveryWindowFrom")
                    planned_from = shipment.get("deliveryWindowFrom")
                    planned_to = shipment.get("deliveryWindowTo")

                status_message = (colli.get("statusPhase") or {}).get(
                    "message", "Unknown"
                )
                recipient_name = _party_name(colli.get("recipient"), ("personName",))
                # The shop as the PostNL app shows it; ``normalize_parcel``
                # uses it when the GraphQL title is a placeholder like "0".
                sender_company = _company_name(colli)
                native_dimensions = (colli.get("details") or {}).get("dimensions")
                # The active T&T call already carries the observation list —
                # extracted unconditionally so map_parcel_status can prefer
                # the stable observationCode vocabulary over status_message's
                # brittle free text (see parcels.py). The opt-in option only
                # gates whether the full timeline is *exposed* on `history`.
                observations = _extract_observations(colli)
                history = build_history(observations) if self._include_history else None
            else:
                _LOGGER.debug(
                    "Barcode not found in colli details for shipment %s.",
                    shipment["key"],
                )
                planned_date = shipment.get("deliveryWindowFrom")
                planned_from = shipment.get("deliveryWindowFrom")
                planned_to = shipment.get("deliveryWindowTo")

            parcel = normalize_parcel(
                {
                    "key": shipment.get("key"),
                    "barcode": shipment.get("barcode"),
                    "name": title,
                    "url": shipment.get("detailsUrl"),
                    "shipment_type": shipment.get("shipmentType"),
                    "receiver_title": receiver_title,
                    # ``recipient.personName`` from Track & Trace is the
                    # authoritative recipient name on the active path;
                    # ``receiverTitle`` is the GraphQL fallback for when T&T
                    # doesn't have it yet (first poll after registration).
                    "receiver": recipient_name or receiver_title,
                    "source_display_name": source_display_name,
                    "sender_company": sender_company,
                    "status_message": status_message,
                    # Feeds map_parcel_status's observationCode-first status
                    # derivation (parcels.py); empty when there's no colli.
                    "observations": observations,
                    "delivered": shipment.get("delivered"),
                    "delivery_date": shipment.get("deliveredTimeStamp"),
                    "delivery_address_type": shipment.get("deliveryAddressType"),
                    "planned_date": planned_date,
                    "planned_from": planned_from,
                    "planned_to": planned_to,
                    "expected_datetime": expected_datetime,
                    "expected_to": expected_window_end(colli),
                    "pickup_point": retail_point_name(colli),
                    # Native PostNL dimensions (g + mm). Lives on the
                    # intermediate dict so it surfaces under ``raw`` for power
                    # users; ``normalize_parcel`` reads it and produces the
                    # canonical kg + cm + ``text`` shape at the top level.
                    "dimensions": native_dimensions,
                },
                history=history,
                shipment=shipment,
                colli=colli,
            )
            barcode = shipment.get("barcode")
            if barcode and colli:
                # Only a transform backed by real T&T data is worth reusing
                # as a fallback on a later transient failure.
                self._parcel_cache[barcode] = parcel
        except requests.exceptions.RequestException as exception:
            # Safety net for requests errors outside the targeted T&T catch.
            # Degrade to the last successful transform when we have one; only
            # fail the refresh when there is nothing to show for this parcel.
            _LOGGER.error(
                "Error fetching Track and Trace details for shipment %s: %s",
                shipment.get("barcode"),
                _without_postcode(exception, shipment),
            )
            barcode = shipment.get("barcode")
            cached = self._parcel_cache.get(barcode) if barcode else None
            if cached is not None:
                return cached
            raise UpdateFailed("Unable to update PostNL data") from exception
        else:
            return parcel
