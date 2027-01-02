"""Tests for the PostNL diagnostics handler."""

from unittest.mock import MagicMock

from custom_components.postnl import PostNLData
from custom_components.postnl.diagnostics import (
    TO_REDACT,
    async_get_config_entry_diagnostics,
)

from .payloads import detailed_colli, shipment

REDACTED = "**REDACTED**"


def _entry(
    *,
    receiver: list[dict] | None = None,
    sender: list[dict] | None = None,
    delivered_receiver: list[dict] | None = None,
    delivered_sender: list[dict] | None = None,
    letters: list[dict] | None = None,
    last_update_success: bool = True,
    entry_data: dict | None = None,
) -> MagicMock:
    coordinator = MagicMock()
    coordinator.data = {"receiver": receiver or [], "sender": sender or []}
    coordinator.delivered_receiver = delivered_receiver or []
    coordinator.delivered_sender = delivered_sender or []
    coordinator.letters = letters or []
    coordinator.last_update_success = last_update_success

    entry = MagicMock()
    entry.data = entry_data or {
        "username": "user@example.com",
        "password": "secret",
        "token": {"access_token": "tok", "refresh_token": "ref"},
    }
    entry.options = {"delivered_filter_type": "days", "delivered_filter_amount": 7}
    entry.runtime_data = PostNLData(
        auth=MagicMock(),
        coordinator=coordinator,
        userinfo={"account_id": "abc", "email": "user@example.com"},
    )
    return entry


async def test_diagnostics_redacts_credentials():
    result = await async_get_config_entry_diagnostics(MagicMock(), _entry())
    assert result["entry_data"]["username"] == REDACTED
    assert result["entry_data"]["password"] == REDACTED
    # The whole token object is redacted as a single value
    assert result["entry_data"]["token"] == REDACTED


async def test_diagnostics_redacts_userinfo():
    result = await async_get_config_entry_diagnostics(MagicMock(), _entry())
    assert result["userinfo"]["account_id"] == REDACTED
    assert result["userinfo"]["email"] == REDACTED


async def test_diagnostics_redacts_parcel_pii():
    entry = _entry(
        receiver=[
            {
                "barcode": "3SABC",
                "key": "3SABC-NL-1234AB",
                "source_display_name": "Brand",
                "receiver_title": "Peter",
                "receiver": "Jane Doe",
                "contents": "Running shoes",
                "url": "https://jouw.postnl.nl/track-and-trace/3SABC-NL-1234AB",
                "status_message": "ON_THE_WAY",
            }
        ],
    )
    result = await async_get_config_entry_diagnostics(MagicMock(), entry)
    parcel = result["receiver"][0]
    assert parcel["barcode"] == REDACTED
    assert parcel["key"] == REDACTED
    assert parcel["receiver_title"] == REDACTED
    # receiver's full name and the track-and-trace URL (barcode + postcode) are PII too (#18)
    assert parcel["receiver"] == REDACTED
    assert parcel["url"] == REDACTED
    assert parcel["contents"] == REDACTED
    # Status is not PII
    assert parcel["status_message"] == "ON_THE_WAY"


async def test_diagnostics_reports_counts_and_options():
    entry = _entry(
        receiver=[{"barcode": "A"}, {"barcode": "B"}],
        sender=[{"barcode": "C"}],
        delivered_receiver=[{"barcode": "D"}],
        delivered_sender=[{"barcode": "E"}],
        letters=[{"id": "L1"}, {"id": "L2"}, {"id": "L3"}],
        last_update_success=False,
    )
    result = await async_get_config_entry_diagnostics(MagicMock(), entry)
    assert result["counts"] == {
        "receiver": 2,
        "sender": 1,
        "delivered_receiver": 1,
        "delivered_sender": 1,
        "letters": 3,
    }
    assert result["delivered_sender"][0]["barcode"] == "**REDACTED**"
    assert result["last_update_success"] is False
    assert result["entry_options"]["delivered_filter_type"] == "days"


def test_to_redact_includes_pii_keys():
    for key in (
        "username",
        "password",
        "token",
        "access_token",
        "email",
        "barcode",
        "postalCode",
    ):
        assert key in TO_REDACT


async def test_diagnostics_redacts_the_full_replies():
    private = "PRIVATE"
    colli = detailed_colli()
    colli.update(
        {
            "barcode": private,
            "identification": private,
            "description": private,
            "retailPickupBarcode": private,
            "emailHash": private,
            "sender": {"names": {"personName": private}},
            "recipient": {"names": {"personName": private}},
            "deliveryAddress": {"address": {"street": private}},
            "retailDeliveryLocation": {"locationName": private},
            "extraInformation": [{"text": private}],
        }
    )
    listed = {
        **shipment(),
        "key": private,
        "barcode": private,
        "title": private,
        "receiverTitle": private,
        "sourceDisplayName": private,
        "sourceAccountId": private,
        "detailsUrl": private,
    }
    entry = _entry()
    entry.runtime_data.coordinator.payloads = {
        "shipments": [listed],
        "track_and_trace": [colli],
    }
    result = await async_get_config_entry_diagnostics(MagicMock(), entry)
    payloads = result["payloads"]
    assert private not in str(payloads)
    # What a bug report needs is still there.
    assert payloads["shipments"][0]["shipmentType"] == "Parcel"
    reply = payloads["track_and_trace"][0]
    assert reply["isDelayed"] is False
    assert (
        reply["analyticsInfo"]["allObservations"]
        == (colli["analyticsInfo"]["allObservations"])
    )


async def test_diagnostics_redacts_the_names_of_senders_and_housemates():
    parcel = {"sender": "Jane", "raw": {"source_display_name": "John"}}
    result = await async_get_config_entry_diagnostics(
        MagicMock(), _entry(receiver=[parcel])
    )
    assert result["receiver"][0]["sender"] == REDACTED
    assert result["receiver"][0]["raw"]["source_display_name"] == REDACTED
