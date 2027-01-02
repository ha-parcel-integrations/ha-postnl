"""Pure parcel mapping, normalization and list helpers for PostNL.

No I/O and no Home Assistant objects beyond the config entry's options: this is
the carrier-specific status mapping and canonical-shape logic, kept apart from
the coordinator (fetching, caching, events) so it stays trivially unit-testable.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta, tzinfo
import logging
from typing import Any
from zoneinfo import ZoneInfo

from homeassistant.config_entries import ConfigEntry

from .const import (
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    DEFAULT_DELIVERED_FILTER_AMOUNT,
    DEFAULT_DELIVERED_FILTER_TYPE,
    HISTORY_MAX_EVENTS,
    ParcelStatus,
)
from .extra_fields import FIELDS as SHIPMENT_FIELDS
from .tracking_extra_fields import FIELDS as TRACKING_FIELDS

_LOGGER = logging.getLogger(__name__)

_ZONE = ZoneInfo("Europe/Amsterdam")


# PostNL's status comes from three signals, tried in this order:
#   - shipment.delivered (bool, GraphQL) — terminal indicator, always wins (can lag T&T)
#   - colli.analyticsInfo.allObservations[].observationCode — stable vocabulary
#     (see _OBSERVATION_CODE_MAP below); preferred whenever present
#   - colli.statusPhase.message (Track & Trace) — Dutch human-readable string;
#     fallback for when observation data is absent or inconclusive
#
# statusPhase.message is not under an API contract: PostNL changes the wording
# at will (five separate "unrecognised status" issues have been the same root
# cause — a new phrasing slips past the pattern list). observationCode doesn't
# have that failure mode, which is why it now takes priority; the substring
# patterns remain as the fallback path. Order matters — first match wins, so
# the more specific patterns must come before the broader ones (e.g. "wordt
# vandaag bezorgd" before "bezorgd").
_STATUS_PATTERNS: tuple[tuple[str, ParcelStatus], ...] = (
    ("ligt klaar bij postnl punt", ParcelStatus.AT_PICKUP_POINT),
    ("afgeleverd op postnl punt", ParcelStatus.AT_PICKUP_POINT),
    ("klaar bij postnl punt", ParcelStatus.AT_PICKUP_POINT),
    ("teruggestuurd", ParcelStatus.RETURNING),
    ("retour", ParcelStatus.RETURNING),
    ("wordt vandaag bezorgd", ParcelStatus.OUT_FOR_DELIVERY),
    ("onderweg naar het bezorgadres", ParcelStatus.OUT_FOR_DELIVERY),
    ("onderweg naar de bezorger", ParcelStatus.OUT_FOR_DELIVERY),
    ("aangemeld", ParcelStatus.REGISTERED),
    ("verwacht", ParcelStatus.REGISTERED),
    ("bezorgmoment is bijgewerkt", ParcelStatus.IN_TRANSIT),
    ("lukt vandaag niet", ParcelStatus.IN_TRANSIT),
    ("duurt de bezorging wat langer", ParcelStatus.IN_TRANSIT),
    ("ontvangen", ParcelStatus.IN_TRANSIT),
    ("gesorteerd", ParcelStatus.IN_TRANSIT),
    ("onderweg", ParcelStatus.IN_TRANSIT),
    ("klaar voor verzending", ParcelStatus.IN_TRANSIT),
    (
        "je zending ligt op een sorteercentrum in land van bestemming",
        ParcelStatus.IN_TRANSIT,
    ),
    ("de grens over", ParcelStatus.IN_TRANSIT),
    ("aangekomen in het land van bestemming", ParcelStatus.IN_TRANSIT),
    ("je zending is bezorgd bij de ontvanger", ParcelStatus.DELIVERED),
    ("bezorgd", ParcelStatus.DELIVERED),
    ("unknown", ParcelStatus.UNKNOWN),
)

# History events carry a stable PostNL ``observationCode`` (e.g. ``J05``)
# rather than the brittle human text, so the timeline maps from the code.
# Unmapped codes resolve to ``None`` (+ a one-shot warning, see feature B).
# Milestone codes — events that represent a real movement stage. These drive
# the history ``status`` and progress monotonically (registered → in_transit →
# out_for_delivery → delivered), with the one legitimate exception of a real
# delivery delay/failure (G/T codes) dropping back to in_transit.
_OBSERVATION_CODE_MAP: dict[str, ParcelStatus] = {
    # --- Pre-receipt baseline (registered) ---
    "A01": ParcelStatus.REGISTERED,  # nog niet ontvangen/verwerkt
    "A03": ParcelStatus.REGISTERED,  # zending aangemeld (pre-advice)
    "M01": ParcelStatus.REGISTERED,  # pakket niet fysiek aangeboden aan PostNL (announced, never handed over)
    "M02": ParcelStatus.REGISTERED,  # nog niet ontvangen/verwerkt (variant of A01)
    # --- In the network (in_transit) ---
    "B01": ParcelStatus.IN_TRANSIT,  # ontvangen door PostNL
    "C01": ParcelStatus.IN_TRANSIT,  # pakket is opgehaald door PostNL (collected from the sender, like F01)
    "C02": ParcelStatus.IN_TRANSIT,  # pakket is ontvangen door PostNL (variant of B01)
    "V50": ParcelStatus.IN_TRANSIT,  # ontvangen door PostNL (variant of B01/C02)
    "F01": ParcelStatus.IN_TRANSIT,  # pakket wordt opgehaald (collected from the sender)
    "J01": ParcelStatus.IN_TRANSIT,  # gesorteerd
    "R01": ParcelStatus.IN_TRANSIT,  # zending is gesorteerd (variant of J01)
    "J10": ParcelStatus.IN_TRANSIT,  # zending is gesorteerd (variant of J01/R01)
    "J06": ParcelStatus.IN_TRANSIT,  # zending gesorteerd in sorteercentrum (variant of J01)
    "J04": ParcelStatus.IN_TRANSIT,  # voorgemeld en gescand op rit
    "J21": ParcelStatus.IN_TRANSIT,  # overgedragen aan afhaallocatie (handover, not yet ready)
    "J31": ParcelStatus.IN_TRANSIT,  # ingenomen aan de sorteergoot
    "J32": ParcelStatus.IN_TRANSIT,  # overgedragen tijdens route
    "J30": ParcelStatus.IN_TRANSIT,  # vze ingenomen door planbalie
    "J39": ParcelStatus.IN_TRANSIT,  # PostNL-punt was vol; onderweg naar een ander PostNL-punt
    "J40": ParcelStatus.IN_TRANSIT,  # voorgemeld en gesorteerd op rit
    "J46": ParcelStatus.IN_TRANSIT,  # locker geopend door chauffeur (return collected from a locker)
    "J44": ParcelStatus.IN_TRANSIT,  # overgenomen tijdens route
    "J55": ParcelStatus.IN_TRANSIT,  # verwacht bij PostNL-punt
    "S05": ParcelStatus.IN_TRANSIT,  # zending is onderweg
    "X01": ParcelStatus.IN_TRANSIT,  # zending is klaar voor verzending naar land van bestemming
    "X02": ParcelStatus.IN_TRANSIT,  # yes! je zending is aangekomen in het land van bestemming
    "X03": ParcelStatus.IN_TRANSIT,  # pakket wordt ingeklaard in het land van bestemming (customs)
    "X04": ParcelStatus.IN_TRANSIT,  # vrijgegeven in het land van bestemming, doorgestuurd naar geadresseerde
    "X08": ParcelStatus.IN_TRANSIT,  # je zending ligt op een sorteercentrum in land van bestemming
    "X19": ParcelStatus.IN_TRANSIT,  # je zending is de grens over
    "A21": ParcelStatus.IN_TRANSIT,  # betaald, pakket wordt klaargemaakt voor bezorging (post-customs)
    "I07": ParcelStatus.IN_TRANSIT,  # retourzending gesorteerd, wordt overgedragen aan afzender
    # --- Real delivery delay / failed attempt: a genuine step back to transit ---
    "G01": ParcelStatus.IN_TRANSIT,  # bezorgmoment bijgewerkt — lukt vandaag niet
    "G03": ParcelStatus.IN_TRANSIT,  # door drukte duurt de bezorging wat langer (delay)
    "G05": ParcelStatus.IN_TRANSIT,  # bezorgmoment bijgewerkt (delay)
    "K01": ParcelStatus.IN_TRANSIT,  # sorry, bezorgmoment is bijgewerkt (delay, variant of G01/G05/T04)
    "J14": ParcelStatus.IN_TRANSIT,  # sorry, bezorgmoment is bijgewerkt (variant of K01)
    "K70": ParcelStatus.IN_TRANSIT,  # bezorging niet gelukt, pakket gaat naar PostNL-punt
    "J42": ParcelStatus.IN_TRANSIT,  # geen plek in de pakketautomaat (locker counterpart of J39)
    "T04": ParcelStatus.IN_TRANSIT,  # bezorgmoment bijgewerkt (delay)
    "T02": ParcelStatus.IN_TRANSIT,  # sorry, bezorgmoment is bijgewerkt (variant of K01)
    "V06": ParcelStatus.IN_TRANSIT,  # door drukte duurt de bezorging wat langer (variant of G03)
    # --- Exception: stands until the next milestone ---
    "K95": ParcelStatus.PROBLEM,  # zending niet verwerkbaar door operator
    "R20": ParcelStatus.PROBLEM,  # barcode niet leesbaar of adres onbekend
    # --- Returning to the sender ---
    "H04": ParcelStatus.RETURNING,  # pakket is beschadigd, gaat retour afzender
    # --- Out for delivery ---
    "J05": ParcelStatus.OUT_FOR_DELIVERY,  # bezorger is onderweg
    "S02": ParcelStatus.OUT_FOR_DELIVERY,  # bezorger is onderweg (variant of J05)
    # --- At a pickup point ---
    "I08": ParcelStatus.AT_PICKUP_POINT,  # zending beschikbaar op PostNL-punt
    "J02": ParcelStatus.AT_PICKUP_POINT,  # ligt klaar bij PostNL-punt
    "J12": ParcelStatus.AT_PICKUP_POINT,  # ligt klaar bij PostNL-punt
    "J23": ParcelStatus.AT_PICKUP_POINT,  # kan worden afgehaald bij de pakketautomaat (locker variant of J02/J12)
    # --- Delivered / collected (terminal) ---
    "A80": ParcelStatus.DELIVERED,  # handtekening voor pakket ontvangen (proof of delivery)
    "I01": ParcelStatus.DELIVERED,  # pakket is bezorgd
    "I02": ParcelStatus.DELIVERED,  # afgehaald bij PostNL-punt
    "I05": ParcelStatus.DELIVERED,  # bezorgd in de brievenbus
    "I10": ParcelStatus.DELIVERED,  # pakket is bezorgd bij de buren
    "I11": ParcelStatus.DELIVERED,  # zending is bezorgd in de brievenbus (variant of I05)
    "I12": ParcelStatus.DELIVERED,  # zending is bezorgd op de afgesproken plek (variant of I01)
    "I03": ParcelStatus.DELIVERED,  # zending is bezorgd (variant of I01)
    "Z01": ParcelStatus.DELIVERED,  # yes! Je zending is bezorgd bij de ontvanger
}

# Known notification / admin / data events that are NOT a movement milestone.
# PostNL interleaves these throughout the timeline (often out of order), so
# mapping them to a movement status makes the history bounce back and forth
# (e.g. an "ETA gewijzigd" right after "Bezorger is onderweg" would otherwise
# drag the status from out_for_delivery back to in_transit). They resolve to
# ``status: null`` — known, so no "unrecognised" warning — while the exact
# label is preserved on ``raw_status``.
_OBSERVATION_META_CODES: frozenset[str] = frozenset(
    {
        "A04",  # PIOS melding (notification)
        "A18",  # ETA initieel bepaald
        "A19",  # ETA gewijzigd
        "A24",  # herinnering 24 uur in pakketautomaat (locker variant of A25)
        "A25",  # reminderservice notificaties
        "A26",  # reminderservice notificaties (2) (variant of A25)
        "A27",  # herinnering 5 uur in pakketautomaat (locker variant of A25)
        "A44",  # e-mail met link naar track&trace verzonden (notification)
        "A65",  # zending herpland (planning change)
        "A94",  # zelf bezorging gewijzigd
        "A95",  # bezorging wijzigen niet mogelijk
        "A96",  # bezorging wijzigen mogelijk
        "A98",  # voorgemelde zending verrijkt door PostNL regie (data enrichment)
        "A20",  # verzoek tot betaling kosten voor zending verstuurd (customs invoice notice)
        "B03",  # "leeg" placeholder (variant of K33)
        "J09",  # bezorgmoment bijgewerkt, geen mislukte poging (locker parcel does not move)
        "K33",  # "leeg" placeholder
        "K50",  # RCS melding (notification)
        "K90",  # nog geen status bekend, probeer later opnieuw (placeholder)
        "P20",  # afgesproken plek is niet veilig (delivery method changes, parcel does not move)
        "P21",  # zending kan niet in brievenbus (delivery method changes, parcel does not move)
        "R31",  # brievenbuspakje afgekeurd op afmetingen (no longer a letterbox parcel, parcel does not move)
        "P02",  # "leeg" placeholder (variant of K33)
        "P04",  # "leeg" placeholder (variant of K33)
        "P06",  # "leeg" placeholder (variant of K33)
    }
)

# New-issue link surfaced in the unknown-status warnings so users can paste a
# ready-made line into a bug report. Points at the pre-filled issue template
# rather than a blank form, so a user following this link from their log lands
# somewhere that already asks the right questions.
_NEW_ISSUE_URL = (
    "https://github.com/ha-parcel-integrations/ha-postnl/issues/new"
    "?template=unrecognised_status.yml"
)

# One-shot dedupe sets so each distinct unmapped value warns once per HA
# session rather than on every poll.
_LOGGED_UNKNOWN_STATUSES: set[str] = set()
_LOGGED_UNKNOWN_OBSERVATION_CODES: set[str] = set()


def map_parcel_status(parcel: dict) -> ParcelStatus:
    """Map a PostNL parcel dict to a canonical :class:`ParcelStatus`.

    ``parcel`` is the intermediate dict built by :meth:`transform_shipment`
    with at least ``delivered`` (bool) and ``status_message`` (str) populated,
    plus the optional ``observations`` list (raw Track & Trace observations —
    present whenever the active-path T&T call returned a ``colli``,
    independent of the opt-in history option). The ``delivered`` flag from
    GraphQL is authoritative and short-circuits to :attr:`ParcelStatus.DELIVERED`.
    Next, :func:`derive_observation_status` is tried — the stable
    ``observationCode`` vocabulary, when it has anything to say. Only when
    that comes back empty (no observations, or none recognised) do we fall
    back to substring-matching ``status_message``. Anything that does not
    match any pattern is reported as :attr:`ParcelStatus.UNKNOWN` and
    surfaced once at info level so users can open an issue to extend the map.
    """
    if parcel.get("delivered"):
        return ParcelStatus.DELIVERED

    observation_status = derive_observation_status(parcel.get("observations"))
    if observation_status is not None:
        return observation_status

    # PostNL writes the pickup-point phrase with a hyphen ("PostNL-punt"),
    # not a space (#16) — normalise so the "postnl punt" patterns below
    # match regardless of which one PostNL uses in a given message.
    raw = (parcel.get("status_message") or "").strip().lower().replace("-", " ")
    if not raw:
        return ParcelStatus.UNKNOWN

    for pattern, status in _STATUS_PATTERNS:
        if pattern in raw:
            return status

    if raw not in _LOGGED_UNKNOWN_STATUSES:
        _LOGGED_UNKNOWN_STATUSES.add(raw)
        _LOGGER.warning(
            "Unrecognised PostNL status — help us map it. Open an issue and "
            "paste this line: %s\n  [parcel] statusPhase.message=%r "
            "→ reported as 'unknown'",
            _NEW_ISSUE_URL,
            parcel.get("status_message"),
        )
    return ParcelStatus.UNKNOWN


def map_observation_status(
    code: str | None, description: str | None = None
) -> ParcelStatus | None:
    """Map a Track & Trace ``observationCode`` to a canonical milestone status.

    Returns a :class:`ParcelStatus` only for genuine movement milestones.
    Known notification/admin codes (:data:`_OBSERVATION_META_CODES`) and
    unmapped codes both return ``None``; meta codes do so silently, while an
    unmapped code surfaces a one-shot warning with copy-paste issue text so
    users can help extend the map. :func:`build_history` decides what a
    ``None`` becomes (carry the previous stage forward for meta, leave null
    for unknown).
    """
    if not code:
        return None
    status = _OBSERVATION_CODE_MAP.get(code)
    if status is not None:
        return status

    if code in _OBSERVATION_META_CODES:
        return None  # known notification/admin event — no own movement status

    if code not in _LOGGED_UNKNOWN_OBSERVATION_CODES:
        _LOGGED_UNKNOWN_OBSERVATION_CODES.add(code)
        _LOGGER.warning(
            "Unrecognised PostNL status — help us map it. Open an issue and "
            "paste this line: %s\n  [history] observationCode=%s text=%r "
            "→ reported as 'unknown'",
            _NEW_ISSUE_URL,
            code,
            description,
        )
    return None


def _order_observations(observations: list[dict] | None) -> list[tuple]:
    """Sort raw observations oldest → newest into ``(timestamp, code, description)``.

    Entries with an unparseable timestamp keep their original order, appended
    after the parseable ones — shared by :func:`build_history` and
    :func:`derive_observation_status` so both walk the exact same order.
    """
    parseable: list[tuple[datetime, tuple]] = []
    unparseable: list[tuple] = []
    for obs in observations or []:
        timestamp = obs.get("observationDate")
        if not timestamp:
            continue
        record = (timestamp, obs.get("observationCode"), obs.get("description"))
        dt = _parse_iso(timestamp)
        if dt is None:
            unparseable.append(record)
        else:
            parseable.append((dt, record))
    parseable.sort(key=lambda item: item[0])
    return [record for _, record in parseable] + unparseable


def _walk_milestones(
    ordered: list[tuple],
) -> tuple[list[tuple[str, ParcelStatus | None, str | None]], ParcelStatus]:
    """Walk ordered observations applying the milestone/meta carry-forward rule.

    Returns each record's derived status alongside the final stage reached —
    the shared core behind :func:`build_history` (needs every entry) and
    :func:`derive_observation_status` (needs only the final stage). See
    :func:`build_history` for what "carry-forward" means and why.
    """
    last_status: ParcelStatus = ParcelStatus.REGISTERED
    entries: list[tuple[str, ParcelStatus | None, str | None]] = []
    for timestamp, code, description in ordered:
        status = map_observation_status(code, description)
        if status is not None:
            last_status = status
        elif code in _OBSERVATION_META_CODES:
            status = last_status
        # else: unmapped → leave None (map_observation_status already warned)
        entries.append((timestamp, status, description))
    return entries, last_status


def derive_observation_status(observations: list[dict] | None) -> ParcelStatus | None:
    """Return the parcel's current stage derived from ``observationCode`` history.

    Applies the same milestone/meta carry-forward as :func:`build_history` —
    so a stray notification code (ETA recalc, ...) never becomes the answer —
    but returns only the final stage rather than a full timeline. This runs
    on every poll, independent of the opt-in :data:`CONF_INCLUDE_HISTORY`
    option: that option only gates whether the full timeline is *exposed* on
    ``history``, not whether the underlying observations are consulted.

    Returns ``None`` — signalling "fall back to text matching" — when there
    are no observations at all, or when every observation in the list is one
    we don't recognise (no milestone, no known meta code): defaulting to the
    ``REGISTERED`` baseline in that case would be a guess dressed as data.
    """
    ordered = _order_observations(observations)
    if not ordered:
        return None
    entries, last_status = _walk_milestones(ordered)
    if not any(status is not None for _, status, _ in entries):
        return None
    return last_status


def _observed_delivery_time(observations: list[dict] | None) -> str | None:
    """Return the timestamp of the newest delivered milestone, if any."""
    delivered_at = None
    for timestamp, code, _ in _order_observations(observations):
        if _OBSERVATION_CODE_MAP.get(code) == ParcelStatus.DELIVERED:
            delivered_at = timestamp
    return delivered_at


def _extract_observations(colli: dict) -> list[dict]:
    """Return the status-event list from a colli object, oldest-first preferred.

    ``analyticsInfo.allObservations`` carries the **complete** timeline
    (oldest-first); the top-level ``observations`` list is truncated to the
    most recent few. Prefer the former, fall back to the latter.
    """
    analytics = colli.get("analyticsInfo") or {}
    return analytics.get("allObservations") or colli.get("observations") or []


def build_history(
    observations: list[dict] | None, *, max_events: int = HISTORY_MAX_EVENTS
) -> list[dict]:
    """Build the canonical ``history`` list from raw Track & Trace observations.

    Each entry is ``{timestamp, status, raw_status}`` — identical across all
    suite carriers. Sorted oldest → newest by timestamp (entries with an
    unparseable timestamp keep their original order, after the parseable ones)
    and capped to the most recent ``max_events``.

    PostNL interleaves notification/admin events (ETA recalcs, "bezorging
    wijzigen mogelijk", data enrichment, …) throughout the timeline, often out
    of order. Those carry **no movement status of their own**; instead they
    inherit the stage of the most recent milestone (carry-forward), so the
    timeline never bounces backwards on a cosmetic event — e.g. an "ETA
    gewijzigd" logged the moment the courier sets off reads ``out_for_delivery``,
    while the same code earlier (just after sorting) reads ``in_transit``.
    Genuine milestones drive the status and only a real delivery delay (G/T)
    steps back to ``in_transit``. Unmapped codes stay ``null`` (+ warning).

    A parcel that appears in track-trace has, at minimum, been pre-announced,
    so the implicit baseline stage is REGISTERED (:func:`_walk_milestones`'s
    starting point) — this is what a meta event (e.g. "Voorgemelde zending
    verrijkt") inherits when it lands before the first real milestone,
    instead of showing a bare null.
    """
    ordered = _order_observations(observations)
    entries, _ = _walk_milestones(ordered)
    history = [
        {"timestamp": timestamp, "status": status, "raw_status": description}
        for timestamp, status, description in entries
    ]
    return history[-max_events:]


def _convert_native_dimensions(
    native: dict | None,
) -> tuple[float | None, dict | None]:
    """Convert PostNL's native dimensions to the suite-wide canonical shape.

    The canonical shape is kg + cm with a pre-formatted ``text`` string.
    PostNL ships ``{height, width, depth, weight}`` in grams + millimetres,
    and calls the long edge ``depth`` rather than ``length``. The canonical
    contract every other carrier in the suite honours is kg + cm + ``length``,
    with a pre-formatted ``"L x W x H cm"`` string under ``text`` so dashboard
    cards can render it directly.
    """
    if not native:
        return None, None

    def measured(key: str) -> float | None:
        # Zero means PostNL has not measured the parcel.
        value = native.get(key)
        return value if isinstance(value, int | float) and value > 0 else None

    weight_g = measured("weight")
    weight_kg = weight_g / 1000 if weight_g is not None else None
    depth_mm = measured("depth")
    width_mm = measured("width")
    height_mm = measured("height")
    if depth_mm is None or width_mm is None or height_mm is None:
        return weight_kg, None
    length_cm = depth_mm / 10
    width_cm = width_mm / 10
    height_cm = height_mm / 10
    text = f"{round(length_cm)} x {round(width_cm)} x {round(height_cm)} cm"
    return weight_kg, {
        "length": length_cm,
        "width": width_cm,
        "height": height_cm,
        "text": text,
    }


def _delivery_window(parcel: dict) -> tuple[str | None, str | None]:
    """Return the window, sharpened to PostNL's own ETA when it has one.

    PostNL publishes a two-hour window *and*, once the parcel is on a route, a
    much narrower ``expectedDeliveryTime`` (#28). The window start is what
    everything downstream reads — the calendar, the sort order, both
    next-delivery sensors — so the ETA replaces it rather than living in a
    field nobody consumes. The untouched window stays on ``raw``.

    The ETA follows the courier and leaves the fixed window when the route runs
    ahead or late (#54): an early ETA keeps the window end. A late one leaves
    the window behind, so the end comes from the expected window PostNL sends
    beside the ETA, when that still lies ahead of it. Only an ETA on another
    day than the window (or an unparseable one) is ignored.
    """
    planned_from = parcel.get("planned_from")
    planned_to = parcel.get("planned_to")
    expected = _parse_iso(parcel.get("expected_datetime"))
    start = _parse_iso(planned_from)
    end = _parse_iso(planned_to)
    if (
        expected is None
        or start is None
        or end is None
        or expected.astimezone(_ZONE).date() != start.astimezone(_ZONE).date()
    ):
        return planned_from, planned_to
    if expected > end:
        expected_to = _parse_iso(parcel.get("expected_to"))
        if expected_to is not None and expected_to > expected:
            return parcel["expected_datetime"], parcel["expected_to"]
        return parcel["expected_datetime"], None
    return parcel["expected_datetime"], planned_to


def _moment(value: Any, zone: tzinfo) -> tuple[datetime, bool, str] | None:
    """Return ``(aware datetime, date_only, text)`` for a carrier time, or ``None``.

    A naive time or a bare date gets ``zone``; an aware time keeps its offset
    and, when it came in as a string, its own spelling.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        moment = datetime.combine(value, time.min, tzinfo=zone)
        return moment, True, moment.isoformat()
    elif isinstance(value, str) and value:
        try:
            if len(value) == 10:
                moment = datetime.combine(
                    date.fromisoformat(value), time.min, tzinfo=zone
                )
                return moment, True, moment.isoformat()
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo:
            return parsed, False, value
    else:
        return None
    moment = parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)
    return moment, False, moment.isoformat()


def _end_of_day(moment: datetime, zone: tzinfo) -> datetime:
    local = moment.astimezone(zone)
    return datetime.combine(local.date(), time(23, 59, 59), tzinfo=zone)


def planned_window(
    start: Any, end: Any, *, zone: tzinfo
) -> tuple[str | None, str | None]:
    """Return ``(planned_from, planned_to)`` in the canonical window shape.

    ``start`` and ``end`` are ISO strings, dates or datetimes, or ``None``; an
    epoch number must be converted first (see ``to_iso_timestamp``). A window
    keeps both ends. One moment with a time ends at ``23:59:59`` the same local
    day; a date covers ``00:00:00`` to ``23:59:59``; two dates run from the
    first day's start to the last day's end. Equal values are one moment,
    reversed values are swapped, and ``planned_to`` is never set without
    ``planned_from``. ``zone`` is the carrier's own zone: it dates naive times
    and bare dates and decides which day a moment ends on, so a ``Z`` moment
    still ends on the carrier's local day. When nothing is left of that day
    after the moment, there is no ``planned_to``.
    """
    first = _moment(start, zone)
    last = _moment(end, zone)
    if first is None:
        first, last = last, None
    if first is None:
        return None, None

    def closing(moment: tuple[datetime, bool, str]) -> datetime:
        return _end_of_day(moment[0], zone) if moment[1] else moment[0]

    if last is not None and closing(last) < first[0]:
        first, last = last, first
    if last is not None and closing(last) == first[0]:
        last = None

    if last is None:
        end_of_day = _end_of_day(first[0], zone)
        return first[2], end_of_day.isoformat() if end_of_day > first[0] else None
    return first[2], closing(last).isoformat() if last[1] else last[2]


_NO_WINDOW_STATUSES = frozenset(
    {ParcelStatus.AT_PICKUP_POINT, ParcelStatus.RETURNING, ParcelStatus.DELIVERED}
)


def planned_for_status(
    status: ParcelStatus, planned_from: str | None, planned_to: str | None
) -> tuple[str | None, str | None]:
    """Empty the delivery window once the parcel is at its destination or done."""
    if status in _NO_WINDOW_STATUSES:
        return None, None
    return planned_from, planned_to


def is_pickup(
    route_flag: bool | None,
    status: ParcelStatus,
    event_statuses: Iterable[ParcelStatus | None] = (),
) -> bool:
    """Whether the delivery route ends at a pickup point.

    The carrier's own route flag wins; otherwise the parcel having reached
    ``AT_PICKUP_POINT`` at any point counts, so the value survives collection.
    """
    if route_flag:
        return True
    return status is ParcelStatus.AT_PICKUP_POINT or any(
        event is ParcelStatus.AT_PICKUP_POINT for event in event_statuses
    )


def visited_pickup_point(observations: list[dict] | None) -> bool:
    """Whether the parcel reached a pickup point at any moment."""
    return any(
        milestone is ParcelStatus.AT_PICKUP_POINT
        for _, milestone, _ in _walk_milestones(_order_observations(observations))[0]
    )


def is_placeholder_title(title: str | None, barcode: str | None) -> bool:
    """Return whether a GraphQL ``title`` names no shop.

    That is a title without a letter (``"0"``) or one that only repeats the
    barcode, which is what a parcel without a shop gets (#69).
    """
    if not title or not any(char.isalpha() for char in title):
        return True
    return title.strip().upper() == (barcode or "").strip().upper()


def _sender(parcel: dict) -> str | None:
    """Return the shop that sent the parcel.

    The GraphQL ``title`` (kept as ``name``) is the shop in almost every
    payload. A shop that registers the parcel with only a company name leaves
    the person name as ``"0"``, and ``title`` then shows that ``"0"``; Track &
    Trace still has the shop under ``sender.names.companyName`` (kept as
    ``sender_company``), which is what the PostNL app shows. A title without a
    letter, or one that only repeats the barcode, is taken as such a
    placeholder. ``source_display_name`` is deliberately *not* the first choice: for parcels visible through shared
    visibility in the PostNL app it holds the sharing account holder's name
    rather than the shop (#13). It stays as a last-resort fallback only.
    """
    name = parcel.get("name")
    if not is_placeholder_title(name, parcel.get("barcode")):
        return name
    if name and name.strip().upper() == (parcel.get("barcode") or "").strip().upper():
        name = None
    return parcel.get("sender_company") or name or parcel.get("source_display_name")


def _extra(shipment: dict | None, colli: dict | None, status: ParcelStatus) -> dict:
    """Return ``extra`` from the account list's and Track & Trace's own replies."""
    extra = TRACKING_FIELDS.build_extra(colli or {})
    live_eta = extra.pop("live_eta", None)
    if status is ParcelStatus.OUT_FOR_DELIVERY and isinstance(live_eta, str):
        moment = _moment(live_eta, UTC)
        # ``_moment`` hands an aware time back in its own spelling.
        if moment is not None and moment[2] == live_eta:
            extra["live_eta"] = live_eta
    if (colli or {}).get("isInternational") is not True:
        extra.pop("international_status_phase", None)
    # On a shared name the account list wins: ``pickup`` and ``raw`` read it too.
    return {**extra, **SHIPMENT_FIELDS.build_extra(shipment or {})}


def normalize_parcel(
    parcel: dict,
    *,
    history: list[dict] | None = None,
    shipment: dict | None = None,
    colli: dict | None = None,
    pickup_seen: bool = False,
) -> dict:
    """Wrap a transformed PostNL parcel in the canonical carrier-agnostic shape.

    Top-level keys follow the suite's parcel contract. The original
    transformed PostNL payload (GraphQL + Track & Trace fields like
    ``status_message``, ``delivery_address_type``, ``planned_date``,
    ``expected_datetime`` and the native ``dimensions`` dict in g + mm)
    is preserved under ``raw`` for power users.

    ``planned_from`` carries PostNL's narrow ``expectedDeliveryTime`` when
    there is one — see :func:`_delivery_window`.

    ``history`` is the optional per-parcel status timeline (opt-in option,
    default off → ``None``). It stays top-level so it survives the
    aggregator's ``strip_raw()`` and flows through unchanged.

    ``shipment`` (account list) and ``colli`` (Track & Trace) are the replies
    ``extra`` is built from; ``raw`` has already renamed and dropped fields.

    ``pickup_seen`` says the parcel was at a pickup point before, for a
    delivered parcel whose own data no longer shows it.
    """
    status = map_parcel_status(parcel)
    # GraphQL can keep ``delivered: false`` and no timestamp while Track &
    # Trace already shows the delivery (#33) — trust whichever saw it first.
    delivered = status is ParcelStatus.DELIVERED
    delivered_at = None
    if delivered:
        # ``deliveredTimeStamp`` has no offset and is Dutch local time.
        moment = _moment(parcel.get("delivery_date"), _ZONE) or _moment(
            _observed_delivery_time(parcel.get("observations")), _ZONE
        )
        delivered_at = moment[2] if moment else None
    planned_from, planned_to = planned_for_status(
        status,
        *planned_window(*_delivery_window(parcel), zone=_ZONE),
    )
    pickup = is_pickup(
        parcel.get("delivery_address_type") == "ServicePoint"
        or pickup_seen
        or visited_pickup_point(parcel.get("observations")),
        status,
    )
    weight_kg, canonical_dimensions = _convert_native_dimensions(
        parcel.get("dimensions")
    )
    return {
        "carrier": "PostNL",
        "barcode": parcel.get("barcode"),
        "sender": _sender(parcel),
        "receiver": parcel.get("receiver"),
        "contents": None,
        "status": status,
        "raw_status": parcel.get("status_message"),
        "delivered": delivered,
        "delivered_at": delivered_at,
        "planned_from": planned_from,
        "planned_to": planned_to,
        "pickup": pickup,
        "pickup_point": parcel.get("pickup_point") if pickup else None,
        "url": parcel.get("url"),
        "weight": weight_kg,
        "dimensions": canonical_dimensions,
        "history": history,
        "raw": parcel,
        "extra": _extra(shipment, colli, status),
    }


def _party_name(
    party: Any, fields: tuple[str, ...] = ("companyName", "personName")
) -> str | None:
    """Return a sender/recipient name from a colli ``{names: {...}}`` block."""
    if not isinstance(party, dict):
        return None
    names = party.get("names")
    if not isinstance(names, dict):
        names = party
    for field in fields:
        value = names.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def retail_point_name(colli: dict | None) -> str | None:
    """Return the name of the PostNL Point or locker a colli is bound for."""
    location = (colli or {}).get("retailDeliveryLocation")
    name = location.get("locationName") if isinstance(location, dict) else None
    return name.strip() or None if isinstance(name, str) else None


def expected_window_end(colli: dict | None) -> str | None:
    """Return the end of the window PostNL expects once the courier drives."""
    route = (colli or {}).get("routeInformation") or {}
    return (route.get("expectedDeliveryTimeWindow") or {}).get("endDateTime")


def _colli_window(
    colli: dict,
) -> tuple[str | None, str | None, str | None, str | None]:
    """Return ``(planned_date, planned_from, planned_to, expected)`` from a colli.

    The same precedence as the account path's ``transform_shipment``: the
    route's window once the parcel is on a route, else the ETA block.
    """
    route = colli.get("routeInformation") or {}
    if route:
        window = route.get("plannedDeliveryTimeWindow") or {}
        return (
            route.get("plannedDeliveryTime"),
            window.get("startDateTime"),
            window.get("endDateTime"),
            route.get("expectedDeliveryTime"),
        )
    eta = colli.get("eta") or {}
    return eta.get("start"), eta.get("start"), eta.get("end"), None


def transform_tracked_colli(
    barcode: str,
    colli: dict | None,
    *,
    url: str | None,
    include_history: bool,
) -> dict:
    """Map a public Track & Trace ``colli`` to the canonical parcel.

    The tracking hub's counterpart of the coordinator's ``transform_shipment``:
    there is no GraphQL shipment beside it, so the colli's own ``isDelivered``
    and ``deliveryDate`` play its part (a true ``isDelivered`` wins, as the
    GraphQL flag does), with the observation codes behind them
    (``normalize_parcel`` derives status and delivery time from those). An
    empty ``colli`` — a code PostNL forgot, or one not scanned yet — still
    yields a parcel, with status ``unknown``, so the user keeps seeing what
    they asked to track.
    """
    colli = colli or {}
    planned_date, planned_from, planned_to, expected = _colli_window(colli)
    observations = _extract_observations(colli) if colli else []
    status_message = (colli.get("statusPhase") or {}).get("message")
    delivered = colli.get("isDelivered") is True
    return normalize_parcel(
        {
            "key": barcode,
            "barcode": barcode,
            "name": _party_name(colli.get("sender")),
            "url": url,
            "shipment_type": colli.get("shipmentType"),
            "receiver": _party_name(
                colli.get("recipient"), ("personName", "companyName")
            ),
            "status_message": status_message or ("Unknown" if colli else None),
            "observations": observations,
            "delivered": delivered or None,
            "delivery_date": colli.get("deliveryDate") if delivered else None,
            "delivery_address_type": colli.get("deliveryAddressType"),
            "planned_date": planned_date,
            "planned_from": planned_from,
            "planned_to": planned_to,
            "expected_datetime": expected,
            "expected_to": expected_window_end(colli),
            "pickup_point": retail_point_name(colli),
            "dimensions": (colli.get("details") or {}).get("dimensions"),
        },
        history=build_history(observations) if include_history else None,
        colli=colli,
    )


def _parse_iso(value: str | None) -> datetime | None:
    """Parse an ISO 8601 string to an aware datetime, or ``None`` on failure.

    PostNL mixes offset-aware and naive timestamps in the same payload; naive
    values are Dutch local time.
    """
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_ZONE)
    return dt


def _delivery_dt(parcel: dict) -> datetime | None:
    """Parse the delivery datetime from a normalised parcel dict."""
    return _parse_iso(parcel.get("delivered_at"))


def sort_parcels_by_ts(
    parcels: list[dict], key_field: str, *, descending: bool = False
) -> list[dict]:
    """Return normalised parcels sorted by the ISO timestamp at ``key_field``.

    Parcels whose value is missing or unparseable always sort to the end,
    regardless of ``descending`` — so freshly registered parcels without
    an ETA stay visible at the bottom instead of jumping to the top.
    """
    with_ts: list[tuple[datetime, dict]] = []
    without_ts: list[dict] = []
    for parcel in parcels:
        dt = _parse_iso(parcel.get(key_field))
        if dt is None:
            without_ts.append(parcel)
        else:
            with_ts.append((dt, parcel))
    with_ts.sort(key=lambda item: item[0], reverse=descending)
    return [p for _, p in with_ts] + without_ts


def _apply_delivered_filter(parcels: list[dict], entry: ConfigEntry) -> list[dict]:
    """Trim the delivered list according to the configured options."""
    options = entry.options
    filter_type = options.get(CONF_DELIVERED_FILTER_TYPE, DEFAULT_DELIVERED_FILTER_TYPE)
    filter_amount = int(
        options.get(CONF_DELIVERED_FILTER_AMOUNT, DEFAULT_DELIVERED_FILTER_AMOUNT)
    )

    if filter_type == "days":
        cutoff = datetime.now(UTC) - timedelta(days=filter_amount)
        return [p for p in parcels if (dt := _delivery_dt(p)) is None or dt >= cutoff]

    newest_first = sort_parcels_by_ts(parcels, "delivered_at", descending=True)
    return newest_first[:filter_amount]
