"""Services for the PostNL integration.

``postnl.update_contents`` sets or clears the text describing what is in a
parcel, for every entry: an account lists its own parcels, a tracking hub the
codes it follows. With several entries it goes to the one(s) that list the
code, or to the one named by ``config_entry_id``.

``postnl.track_parcel`` / ``postnl.untrack_parcel`` belong to the tracking
hubs (one per delivery postcode, config_flow.py) and exist only while one is
loaded, so the parcel card offers "Add parcel" only then. Unlike the
tracking-only siblings, ``track_parcel`` looks the code up on PostNL before it
stores it: the public lookup needs the postcode anyway, and a typo or a wrong
postcode then fails at once instead of sitting on "unknown" forever.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
import voluptuous as vol

from .const import (
    CONF_BARCODE,
    CONF_CONFIG_ENTRY_ID,
    CONF_CONTENTS,
    CONF_COUNTRY,
    CONF_PARCELS,
    CONF_POSTAL_CODE,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    DEFAULT_COUNTRY,
    DOMAIN,
    SOURCE_TRACKING,
)
from .contents import normalize_code
from .tracking_api import (
    PostNLTrackingError,
    is_postal_code,
    normalize_barcode,
    normalize_postal_code,
)

SERVICE_TRACK_PARCEL = "track_parcel"
SERVICE_UNTRACK_PARCEL = "untrack_parcel"
SERVICE_UPDATE_CONTENTS = "update_contents"

_TRACK_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TRACKING_CODE): cv.string,
        vol.Optional(CONF_POSTAL_CODE): cv.string,
        vol.Optional(CONF_COUNTRY): vol.All(cv.string, vol.Upper),
        vol.Optional(CONF_CONTENTS): cv.string,
    }
)
_UNTRACK_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TRACKING_CODE): cv.string,
        vol.Optional(CONF_POSTAL_CODE): cv.string,
    }
)
# ``barcode`` was this action's field before the suite settled on
# ``tracking_code``; it stays accepted so existing automations keep working.
_UPDATE_CONTENTS_SCHEMA = vol.Schema(
    vol.All(
        {
            vol.Exclusive(CONF_TRACKING_CODE, "code"): cv.string,
            vol.Exclusive(CONF_BARCODE, "code"): cv.string,
            vol.Optional(CONF_CONTENTS): cv.string,
            vol.Optional(CONF_CONFIG_ENTRY_ID): cv.string,
        },
        cv.has_at_least_one_key(CONF_TRACKING_CODE, CONF_BARCODE),
    )
)


def _hubs(hass: HomeAssistant) -> list[ConfigEntry]:
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data.get(CONF_SOURCE) == SOURCE_TRACKING
    ]


def _resolve_hub(
    hass: HomeAssistant, postal_code: str | None, country: str | None
) -> ConfigEntry:
    """Pick the tracking hub to add a code to.

    With one hub, that hub; with several, ``postal_code`` (and ``country``)
    choose. A postcode no hub has is an error rather than a new hub: the
    lookup would run against an address nobody set up. A ``postal_code`` that
    is no postcode at all is ignored: the parcel card sends a carrier's entity
    slug as the postcode, which for an account carrier is the e-mail slug
    (``name_example_com``), and "Add parcel" from that carrier should still
    reach the one hub.
    """
    hubs = _hubs(hass)
    if not hubs:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="tracking_hub_required"
        )
    if country:
        hubs = [h for h in hubs if h.options.get(CONF_COUNTRY) == country]
    target = normalize_postal_code(postal_code)
    if target and is_postal_code(target):
        hubs = [h for h in hubs if h.options.get(CONF_POSTAL_CODE) == target]
        if not hubs:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_hub_for_postal_code",
                translation_placeholders={"postal_code": target},
            )
    if len(hubs) == 1:
        return hubs[0]
    if not hubs:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_hub_for_country",
            translation_placeholders={"country": country or DEFAULT_COUNTRY},
        )
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="postal_code_required"
    )


def _tracks(entry: ConfigEntry, barcode: str) -> bool:
    """Whether the hub's stored list already holds the code."""
    return any(
        normalize_barcode(p.get(CONF_TRACKING_CODE)) == barcode
        for p in entry.options.get(CONF_PARCELS, [])
    )


def _loaded_coordinator(entry: ConfigEntry):
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="hub_not_loaded"
        )
    return entry.runtime_data.coordinator


def async_setup_services(hass: HomeAssistant, *, hub: bool = True) -> None:
    """Register the PostNL services (idempotent).

    ``update_contents`` serves every entry; ``track_parcel`` and
    ``untrack_parcel`` belong to the tracking hubs, so an account entry passes
    ``hub=False``.
    """

    async def _track(call: ServiceCall) -> None:
        barcode = normalize_barcode(call.data[CONF_TRACKING_CODE])
        if not barcode:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="tracking_code_required"
            )
        entry = _resolve_hub(
            hass, call.data.get(CONF_POSTAL_CODE), call.data.get(CONF_COUNTRY)
        )
        coordinator = _loaded_coordinator(entry)

        if not _tracks(entry, barcode):
            try:
                colli = await hass.async_add_executor_job(
                    coordinator.fetch_colli, barcode
                )
            except PostNLTrackingError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="cannot_connect"
                ) from err
            if colli is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="tracking_code_not_found",
                    translation_placeholders={
                        "tracking_code": barcode,
                        "postal_code": coordinator.postal_code,
                        "country": coordinator.country,
                    },
                )
            # The list is read again only now, after the lookup: another call
            # may have added or removed a code meanwhile, and writing back a
            # copy taken before the await would drop that change. Nothing
            # awaits between this read and the write.
            if not _tracks(entry, barcode):
                # Seed the answer and the contents before the options write,
                # whose update listener refreshes the hub.
                coordinator.seed_colli(barcode, colli)
                if CONF_CONTENTS in call.data:
                    coordinator.contents_store.async_set(
                        barcode, call.data[CONF_CONTENTS]
                    )
                parcels = [
                    *entry.options.get(CONF_PARCELS, []),
                    {CONF_TRACKING_CODE: barcode},
                ]
                hass.config_entries.async_update_entry(
                    entry, options={**entry.options, CONF_PARCELS: parcels}
                )
                return

        # Already tracked: only a changed contents value does anything.
        if CONF_CONTENTS in call.data and coordinator.contents_store.async_set(
            barcode, call.data[CONF_CONTENTS]
        ):
            await coordinator.async_request_refresh()

    async def _untrack(call: ServiceCall) -> None:
        barcode = normalize_barcode(call.data[CONF_TRACKING_CODE])
        hubs = _hubs(hass)
        # The same rule as track_parcel: a postal_code that is no postcode at
        # all (the card's e-mail slug for an account carrier) is ignored.
        target = normalize_postal_code(call.data.get(CONF_POSTAL_CODE))
        if target and is_postal_code(target):
            hubs = [h for h in hubs if h.options.get(CONF_POSTAL_CODE) == target]
        # Best effort, like the parcel card's "remove": a code no hub tracks
        # is simply not there any more.
        for entry in hubs:
            current = entry.options.get(CONF_PARCELS, [])
            kept = [
                p
                for p in current
                if normalize_barcode(p.get(CONF_TRACKING_CODE)) != barcode
            ]
            if len(kept) == len(current):
                continue
            if entry.state is ConfigEntryState.LOADED:
                entry.runtime_data.coordinator.contents_store.async_set(barcode, None)
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, CONF_PARCELS: kept}
            )

    async def _update_contents(call: ServiceCall) -> None:
        key = CONF_TRACKING_CODE if CONF_TRACKING_CODE in call.data else CONF_BARCODE
        barcode = normalize_code(call.data[key])
        if not barcode:
            raise ServiceValidationError("A tracking code is required")
        loaded = [
            candidate
            for candidate in hass.config_entries.async_entries(DOMAIN)
            if candidate.state is ConfigEntryState.LOADED
        ]
        if not loaded:
            raise ServiceValidationError("PostNL is not set up")
        if entry_id := call.data.get(CONF_CONFIG_ENTRY_ID):
            targets = [entry for entry in loaded if entry.entry_id == entry_id]
            if not targets:
                raise ServiceValidationError(
                    f"'{entry_id}' is not a loaded PostNL account"
                )
        elif len(loaded) == 1:
            targets = loaded
        else:
            # A code can sit in two entries (an account and a hub, say), so
            # every entry that lists it gets the value; guessing an entry would
            # write to the wrong one.
            targets = [
                entry
                for entry in loaded
                if barcode in entry.runtime_data.coordinator.known_codes
            ]
            if not targets:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="update_contents_entry_required",
                )
        for entry in targets:
            coordinator = entry.runtime_data.coordinator
            if coordinator.contents_store.async_set(
                barcode, call.data.get(CONF_CONTENTS)
            ):
                await coordinator.async_request_refresh()

    if hub and not hass.services.has_service(DOMAIN, SERVICE_TRACK_PARCEL):
        hass.services.async_register(
            DOMAIN, SERVICE_TRACK_PARCEL, _track, schema=_TRACK_SCHEMA
        )
        hass.services.async_register(
            DOMAIN, SERVICE_UNTRACK_PARCEL, _untrack, schema=_UNTRACK_SCHEMA
        )
    if not hass.services.has_service(DOMAIN, SERVICE_UPDATE_CONTENTS):
        hass.services.async_register(
            DOMAIN,
            SERVICE_UPDATE_CONTENTS,
            _update_contents,
            schema=_UPDATE_CONTENTS_SCHEMA,
        )


def async_unload_services(hass: HomeAssistant, *, keep_contents: bool = False) -> None:
    """Remove the services their entries no longer need.

    Called once the last tracking hub is gone, which takes ``track_parcel`` and
    ``untrack_parcel`` with it; ``update_contents`` stays while any other entry
    is loaded (``keep_contents``).
    """
    services = [SERVICE_TRACK_PARCEL, SERVICE_UNTRACK_PARCEL]
    if not keep_contents:
        services.append(SERVICE_UPDATE_CONTENTS)
    for service in services:
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)
