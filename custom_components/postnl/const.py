"""Constants for the postnl integration."""

from enum import StrEnum

from homeassistant.const import Platform

DOMAIN = "postnl"

# login.postnl.nl answers the integration's own login flow and the OIDC
# userinfo call, and a default python-requests agent is where that stalls
# (#50) — both clients send the website's own browser agent.
# suite: allow browser user-agent (the login flow is the website's own)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/136.0.0.0 Safari/537.36"
)

PLATFORMS = [
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.SENSOR,
    Platform.IMAGE,
]

# A tracking hub has no letters, so no image platform.
TRACKING_PLATFORMS = [
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.SENSOR,
]

# Two kinds of entry, picked from the config-flow menu. An entry without
# CONF_SOURCE predates the tracking hub and is an account: account entries are
# never migrated, so their stored data stays exactly as it was.
CONF_SOURCE = "source"
SOURCE_ACCOUNT = "account"
SOURCE_TRACKING = "tracking"

# A tracking hub is keyed on one delivery address: PostNL's public Track &
# Trace looks a code up by barcode + destination country + postcode.
CONF_POSTAL_CODE = "postal_code"
CONF_COUNTRY = "country"
CONF_PARCELS = "parcels"
DEFAULT_COUNTRY = "BE"
# The device link a tracking hub's ``userinfo`` carries (``hub_userinfo``); an
# account's userinfo comes from PostNL without it.
HUB_CONFIGURATION_URL = "configuration_url"
# PostNL's own country list gives a postcode pattern for these two countries
# only.
POSTAL_CODE_PATTERNS = {
    "BE": r"[0-9]{4}",
    "NL": r"[1-9][0-9]{3}(?!SA|SD|SS)[A-Z]{2}",
}
COUNTRIES = list(POSTAL_CODE_PATTERNS)

# Every optional key the parcel contract defines. CAPABILITIES below must be a
# subset of this — it exists so a typo in CAPABILITIES fails a test instead of
# silently dropping this carrier off a table on the docs site.
KNOWN_CAPABILITIES = frozenset(
    {"weight", "dimensions", "delivery_window", "pickup_point", "url", "history"}
)

# Which optional contract fields this carrier's API actually populates — feeds
# the comparison table on the docs site. Keep in lockstep with
# normalize_parcel() in parcels.py: everything not listed here comes back as a
# literal None there. PostNL is one of the suite's most complete carriers —
# weight, dimensions, delivery window, url, and history are all populated.
CAPABILITIES = frozenset({"weight", "dimensions", "delivery_window", "url", "history"})

# Read, but not yet seen on a real parcel; the docs site shows "awaiting data".
# Move it into CAPABILITIES once a parcel confirms it.
PENDING_CAPABILITIES = frozenset({"pickup_point"})

# The user-set parcel contents, the barcode the contents action is keyed on, and
# the optional account it is limited to.
CONF_CONTENTS = "contents"
CONF_BARCODE = "barcode"
CONF_TRACKING_CODE = "tracking_code"
CONF_CONFIG_ENTRY_ID = "config_entry_id"

CONF_DELIVERED_FILTER_TYPE = "delivered_filter_type"
CONF_DELIVERED_FILTER_AMOUNT = "delivered_filter_amount"
DEFAULT_DELIVERED_FILTER_TYPE = "days"
DEFAULT_DELIVERED_FILTER_AMOUNT = 7

# Dynamic, status-driven polling — unconditional, no user-facing interval
# option.
#
# Quiet window: no polling between these local hours except the two anchors
# below, for overnight / end-of-day catch-up.
QUIET_WINDOW_START_HOUR = 0
QUIET_WINDOW_END_HOUR = 6

# Cadence while polling is active (minutes). Hot = at least one active
# receiver parcel is out_for_delivery within HOT_LOOKAHEAD_HOURS of its
# planned_from (or has no planned_from at all); mid = anything else still in
# flight. This is an account-based coordinator (Section 2.2), so it never
# fully stops — the mid-tier poll is also how a new shipment (or letter, via
# the same combined call) gets discovered. A tracking hub knows every code it
# follows, so unlike the account it stops polling once all of them are
# delivered; adding a code wakes it again.
HOT_INTERVAL_MINUTES = 15
MID_INTERVAL_MINUTES = 45
HOT_LOOKAHEAD_HOURS = 1

# Small, stable per-install offset added to every computed interval so
# different installs don't all hit an anchor or tier boundary at the same
# second. Deterministic (hash of the config entry id), not random.
STAGGER_MINUTES = 7

CONF_INCLUDE_HISTORY = "include_history"
DEFAULT_INCLUDE_HISTORY = False
# Cap each parcel's history to the most recent N events so the attribute
# stays well under HA's ~16 KB state-attribute limit.
HISTORY_MAX_EVENTS = 20


class ParcelStatus(StrEnum):
    """ParcelStatus."""

    REGISTERED = "registered"
    IN_TRANSIT = "in_transit"
    OUT_FOR_DELIVERY = "out_for_delivery"
    AT_PICKUP_POINT = "at_pickup_point"
    DELIVERED = "delivered"
    RETURNING = "returning"
    PROBLEM = "problem"
    UNKNOWN = "unknown"
