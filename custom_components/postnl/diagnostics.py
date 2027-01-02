"""Diagnostics support for the PostNL integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import PostNLConfigEntry

TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "email",
    "account_id",
    "username",
    "barcode",
    "key",
    "name",
    "sender",
    "sender_company",
    "source_display_name",
    "receiver",
    "contents",
    "receiver_title",
    "url",
    "phoneNumber",
    "postalCode",
    "street",
    "houseNumber",
    "city",
    "pickup_point",
    # A tracking hub's address and codes; its device name is the postcode.
    "postal_code",
    "tracking_code",
    "device_name",
}

# Only inside ``extra``: the sender's own reference, and the parcel's code at
# a partner carrier. ``raw`` has no such keys.
TO_REDACT_EXTRA = {"customer_reference", "partner_barcode"}

# Only inside the full replies. ``sender`` above covers that whole block too.
TO_REDACT_PAYLOAD = TO_REDACT | {
    # account list
    "detailsUrl",
    "receiverTitle",
    "sourceAccountId",
    "sourceDisplayName",
    "title",
    # Track & Trace: people and places
    "accountId",
    "deliveryAddress",
    "emailHash",
    "phoneHash",
    "recipient",
    "retailDeliveryLocation",
    # Track & Trace: codes and links that open or collect a parcel
    "deliveryShipmentIdentification",
    "identification",
    "linkToNetworkPartner",
    "partnerBarcode",
    "pincodeStatus",
    "relatedCollos",
    "retailPickupBarcode",
    "temporaryShipment",
    # Track & Trace: page texts that can name the parcel or a place
    "alerts",
    "extraInformation",
    "phaseBlock",
}


def _redact_payload(payload: dict[str, Any]) -> dict[str, Any]:
    redacted = async_redact_data(payload, TO_REDACT_PAYLOAD)
    # The sender's own reference. An event's ``description`` is its status text.
    if redacted.get("description"):
        redacted["description"] = REDACTED
    return redacted


def _redact_parcels(parcels: list[dict]) -> list[dict]:
    return [
        {**p, "extra": async_redact_data(p.get("extra", {}), TO_REDACT_EXTRA)}
        for p in async_redact_data(parcels, TO_REDACT)
    ]


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: PostNLConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a PostNL config entry."""
    data = entry.runtime_data
    coordinator = data.coordinator
    return {
        "entry_data": async_redact_data(dict(entry.data), TO_REDACT),
        "entry_options": async_redact_data(dict(entry.options), TO_REDACT),
        "userinfo": async_redact_data(data.userinfo, TO_REDACT),
        "last_update_success": coordinator.last_update_success,
        "polling": {
            "current_tier_minutes": coordinator.current_tier_minutes,
            "update_interval_seconds": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None
            ),
        },
        "counts": {
            "receiver": len((coordinator.data or {}).get("receiver", [])),
            "sender": len((coordinator.data or {}).get("sender", [])),
            "delivered_receiver": len(coordinator.delivered_receiver or []),
            "delivered_sender": len(coordinator.delivered_sender or []),
            "letters": len(coordinator.letters or []),
        },
        "receiver": _redact_parcels((coordinator.data or {}).get("receiver", [])),
        "sender": _redact_parcels((coordinator.data or {}).get("sender", [])),
        "delivered_receiver": _redact_parcels(coordinator.delivered_receiver or []),
        "delivered_sender": _redact_parcels(coordinator.delivered_sender or []),
        "letters": async_redact_data(coordinator.letters or [], TO_REDACT),
        "payloads": {
            source: [_redact_payload(reply) for reply in replies]
            for source, replies in coordinator.payloads.items()
        },
    }
