"""Client for PostNL's public Track & Trace, used by the tracking hub.

No login: a parcel is looked up by its barcode, the destination country and
the postcode. The answer carries the same ``colli`` shape the account path
reads, so ``parcels.py`` maps both. A code PostNL does not know is not an
error; :meth:`PostNLTrackingAPI.colli` returns ``None`` for it.

Every call goes to jouw.postnl.nl (see CLAUDE.md); the country is part of the
lookup only. The endpoint itself is documented in carrier-research.
"""

from __future__ import annotations

import logging
import re

from homeassistant.const import APPLICATION_NAME, __version__ as HA_VERSION
import requests
from requests.adapters import HTTPAdapter
from urllib3 import Retry

from .const import POSTAL_CODE_PATTERNS

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://jouw.postnl.nl/track-and-trace/api/trackAndTrace/"


class PostNLTrackingError(Exception):
    """PostNL's Track & Trace could not be reached or answered nonsense."""


def normalize_barcode(value: str | None) -> str:
    """Return the barcode upper-cased with spaces and separators stripped.

    PostNL's own site upper-cases what the user types; barcodes are letters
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
    """Return the key a parcel is looked up by (and its tracking page uses)."""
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
        # Home Assistant's own User-Agent: jouw.postnl.nl answers it exactly as
        # it answers a browser, so the browser agent stays on login.postnl.nl.
        self.client.headers.update(
            {
                "User-Agent": f"{APPLICATION_NAME}/{HA_VERSION}",
                "Accept": "application/json",
            }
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
