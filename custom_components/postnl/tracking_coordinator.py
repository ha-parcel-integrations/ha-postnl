"""Coordinator of a tracking hub: tracking codes the user entered, no account.

A hub belongs to one delivery address (country + postcode, config_flow.py) and
follows the codes stored in its options. Each poll looks every code up on
PostNL's public Track & Trace and publishes the same ``{"receiver", "sender"}``
data as the account coordinator, so the sensors, calendar, events and the
parcel card read a hub exactly as they read an account. It reuses the account
coordinator's events, delivered filter and polling clock; only the fetch and
the "stop when everything is delivered" rule differ.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_COUNTRY,
    CONF_PARCELS,
    CONF_POSTAL_CODE,
    CONF_TRACKING_CODE,
    DEFAULT_COUNTRY,
    MID_INTERVAL_MINUTES,
)
from .coordinator import (
    PostNLCoordinator,
    _apply_contents,
    _hottest_tier_minutes,
    _known_codes,
    _next_update_interval,
)
from .parcels import sort_parcels_by_ts, transform_tracked_colli
from .tracking_api import (
    PostNLTrackingAPI,
    PostNLTrackingError,
    normalize_barcode,
    public_url,
)
from .tracking_extra_fields import FIELDS as TRACKING_FIELDS

_LOGGER = logging.getLogger(__name__)


def tracked_codes(entry: ConfigEntry) -> list[str]:
    """Return the hub's tracked barcodes, in the order they were added."""
    return [
        code
        for item in entry.options.get(CONF_PARCELS, [])
        if (code := normalize_barcode(item.get(CONF_TRACKING_CODE)))
    ]


class PostNLTrackingCoordinator(PostNLCoordinator):
    """Polls every tracked code of one hub on the public Track & Trace."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: PostNLTrackingAPI
    ) -> None:
        """Initialise the hub coordinator around a shared API client."""
        super().__init__(hass, entry)
        self.name = f"PostNL tracking ({entry.title})"
        self.api = api
        # barcode -> last colli PostNL answered with. Serves a code whose fetch
        # failed this poll, and every code already delivered: a delivered
        # parcel can not change any more, so it is not fetched again.
        self._colli_cache: dict[str, dict] = {}
        self._delivered_codes: set[str] = set()
        # Codes PostNL has not answered for yet (a failed first lookup, or a
        # code it does not know): they show as an ``unknown`` placeholder.
        self._unanswered: set[str] = set()

    @property
    def country(self) -> str:
        """The hub's destination country."""
        return self.config_entry.options.get(CONF_COUNTRY, DEFAULT_COUNTRY)

    @property
    def postal_code(self) -> str:
        """The hub's destination postcode."""
        return self.config_entry.options.get(CONF_POSTAL_CODE, "")

    @property
    def payloads(self) -> dict[str, list[dict]]:
        """Return the full replies, for diagnostics only."""
        return {"track_and_trace": list(self._colli_cache.values())}

    def fetch_colli(self, barcode: str) -> dict | None:
        """Look one code up for this hub's address (executor)."""
        return self.api.colli(barcode, self.country, self.postal_code)

    def seed_colli(self, barcode: str, colli: dict) -> None:
        """Keep the answer ``track_parcel`` validated with, should the next fetch fail."""
        self._colli_cache[barcode] = colli

    async def async_get_jouw_api(self):  # type: ignore[override]
        """A hub has no account, so no letters API."""
        raise UpdateFailed("A PostNL tracking hub has no account")

    async def _async_update_data(self) -> dict[str, list[dict]]:
        try:
            return await self._async_poll()
        except Exception:
            # Keep polling at the mid cadence after a failure — the base class
            # would keep a suspended (None) interval and never retry.
            self.update_interval = _next_update_interval(
                dt_util.now(), MID_INTERVAL_MINUTES, self.config_entry.entry_id
            )
            raise

    async def _async_poll(self) -> dict[str, list[dict]]:
        codes = tracked_codes(self.config_entry)
        self._colli_cache = {k: v for k, v in self._colli_cache.items() if k in codes}
        self._delivered_codes &= set(codes)

        to_fetch = [code for code in codes if code not in self._delivered_codes]
        results = await asyncio.gather(
            *(
                self.hass.async_add_executor_job(self.fetch_colli, code)
                for code in to_fetch
            ),
            return_exceptions=True,
        )
        errors = 0
        for code, result in zip(to_fetch, results, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, PostNLTrackingError):
                    raise result
                # One broken lookup must not fail the refresh: the code keeps
                # its last answer (or shows as unknown) until the next poll.
                errors += 1
                _LOGGER.warning("PostNL Track & Trace failed for %s: %s", code, result)
                continue
            if result is not None:
                TRACKING_FIELDS.warn_unknown_fields(result)
                self._colli_cache[code] = result
        if to_fetch and errors == len(to_fetch) and not self._colli_cache:
            raise UpdateFailed("PostNL Track & Trace is unreachable")

        include_history = self._include_history
        parcels = [
            _apply_contents(
                self.contents_store,
                transform_tracked_colli(
                    code,
                    self._colli_cache.get(code),
                    url=public_url(code, self.country, self.postal_code),
                    include_history=include_history,
                ),
            )
            for code in codes
        ]
        self._delivered_codes = {p["barcode"] for p in parcels if p["delivered"]}
        self.known_codes = _known_codes(parcels)

        receiver = sort_parcels_by_ts(parcels, "planned_from")
        # A placeholder fires nothing, and neither does a code's first real
        # answer after one: after a restart that answer can be a parcel
        # delivered long ago, so it is recorded silently, like everything on
        # the first refresh.
        answered = {code for code in codes if code in self._colli_cache}
        self._fire_change_events(
            [
                p
                for p in receiver
                if p["barcode"] in answered and p["barcode"] not in self._unanswered
            ]
        )
        self._unanswered = set(codes) - answered
        self._known_state = {p["barcode"]: p["status"] for p in receiver}
        self._known_delivery_times = {
            p["barcode"]: (p.get("planned_from"), p.get("planned_to")) for p in receiver
        }
        self.delivered_receiver = sort_parcels_by_ts(
            self._apply_delivered_filter([p for p in receiver if p["delivered"]]),
            "delivered_at",
            descending=True,
        )
        if not to_fetch or errors < len(to_fetch):
            self.last_success_time = datetime.now(UTC)

        active = [p for p in receiver if not p["delivered"]]
        now = dt_util.now()
        if active:
            self._current_tier_minutes = _hottest_tier_minutes(active, now)
            self.update_interval = _next_update_interval(
                now, self._current_tier_minutes, self.config_entry.entry_id
            )
        else:
            # Nothing left in flight: stop. Adding a code (service or options)
            # refreshes the coordinator, which starts the clock again.
            self._current_tier_minutes = None
            self.update_interval = None
        _LOGGER.debug(
            "PostNL hub %s: %d tracked, %d active",
            self.postal_code,
            len(codes),
            len(active),
        )
        return {"receiver": receiver, "sender": []}
