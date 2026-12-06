"""Client for PostNL's public Track & Trace, used by the tracking hub.

The jouw.postnl.nl / postnl.be track-and-trace web app looks a parcel up with
``GET /track-and-trace/api/trackAndTrace/{barcode}-{country}-{postcode}`` and
no login (the key is built by the app's ``ShipmentKeyHelper.buildKey``). It is
the same endpoint the account path calls with a bearer token, so it answers
with the same ``colli`` shape and ``parcels.py`` maps both. An unknown code is
not an error: the answer is ``{"colli": {}}``.

jouw.postnl.be serves the same app and the same answers, so every call goes to
jouw.postnl.nl (see CLAUDE.md); the destination country lives in the key.
"""

from __future__ import annotations

import logging
import re

import requests
from requests.adapters import HTTPAdapter
from urllib3 import Retry

from .const import POSTAL_CODE_PATTERNS, USER_AGENT

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://jouw.postnl.nl/track-and-trace/api/trackAndTrace/"


class PostNLTrackingError(Exception):
    """PostNL's Track & Trace could not be reached or answered nonsense."""


def normalize_barcode(value: str | None) -> str:
    """Return the barcode upper-cased with spaces and separators stripped.

    The web app upper-cases what the user types; PostNL barcodes are letters
    and digits only (``3SABCD1234567``, ``CD123456785NL``).
    """
    return re.sub(r"[^A-Z0-9]+", "", (value or "").upper())


def normalize_postal_code(value: str | None) -> str:
    """Return the postcode upper-cased without spaces (``1234 ab`` → ``1234AB``).

    Also undoes a slug: the parcel card sends the hub's entity-id slug
    (``1234_ab``) as the postcode.
    """
    return re.sub(r"[^A-Z0-9]+", "", (value or "").upper())


def is_postal_code(value: str) -> bool:
    """Whether a normalised value is a BE or NL postcode at all."""
    return any(re.fullmatch(p, value) for p in POSTAL_CODE_PATTERNS.values())


def shipment_key(barcode: str, country: str, postal_code: str) -> str:
    """Return the ``{barcode}-{country}-{postcode}`` key the API is called with."""
    key = f"{barcode}-{country}"
    if postal_code:
        key += f"-{postal_code}"
    return key


def public_url(barcode: str, country: str, postal_code: str) -> str:
    """Return the public tracking page for the parcel, on the country's own site."""
    host = "jouw.postnl.be" if country == "BE" else "jouw.postnl.nl"
    return (
        f"https://{host}/track-and-trace/{shipment_key(barcode, country, postal_code)}"
    )


class PostNLTrackingAPI:
    """Anonymous Track & Trace lookups, one ``requests.Session`` per client."""

    # (connect, read) — requests has no session-level default (see CLAUDE.md).
    timeout: tuple[int, int] = (10, 30)

    def __init__(self) -> None:
        """Create the session; reused across polls like the account clients."""
        self.client = requests.Session()
        self.client.mount(
            prefix="https://",
            adapter=HTTPAdapter(
                max_retries=Retry(total=3, backoff_factor=2),
                pool_maxsize=10,
                pool_block=True,
            ),
        )
        self.client.headers.update(
            {"User-Agent": USER_AGENT, "Accept": "application/json"}
        )

    def close(self) -> None:
        """Release the connection pool."""
        self.client.close()

    def colli(self, barcode: str, country: str, postal_code: str) -> dict | None:
        """Return the parcel's ``colli`` object, or ``None`` when PostNL has no such parcel.

        Raises :class:`PostNLTrackingError` when PostNL cannot be reached or
        does not answer with JSON.
        """
        key = shipment_key(barcode, country, postal_code)
        try:
            response = self.client.get(
                BASE_URL + key, params={"language": "nl"}, timeout=self.timeout
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.exceptions.RequestException, ValueError) as err:
            raise PostNLTrackingError(f"Track & Trace failed for {barcode}") from err
        if not isinstance(payload, dict):
            raise PostNLTrackingError(f"Unexpected Track & Trace answer for {barcode}")
        colli = payload.get("colli") or {}
        if not isinstance(colli, dict):
            return None
        found = colli.get(barcode)
        if found is None and len(colli) == 1:
            # PostNL keys the answer on its own spelling of the barcode.
            found = next(iter(colli.values()))
        return found or None
