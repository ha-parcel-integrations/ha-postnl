"""Tests for the published and withheld fields of ``extra``."""

import logging
from pathlib import Path
import re
from unittest.mock import MagicMock

import pytest
import requests

from custom_components.postnl import (
    extra_fields,
    letter_extra_fields,
    tracking_extra_fields,
)
from custom_components.postnl.const import CONF_INCLUDE_HISTORY
from custom_components.postnl.coordinator import PostNLCoordinator
from custom_components.postnl.diagnostics import _redact_parcels
from custom_components.postnl.letters import extract_letters
from custom_components.postnl.parcels import transform_tracked_colli
from custom_components.postnl.sensor import PostNLParcelSensor

from .payloads import (
    BARCODE,
    delivered_observations,
    detailed_colli,
    observations,
    registered_colli_be,
    sdui_payload,
    shipment,
    track_and_trace,
    tracked_colli,
)

SHIPMENT = extra_fields.FIELDS
TRACKING = tracking_extra_fields.FIELDS
LETTER = letter_extra_fields.FIELDS

_DOCS = Path(__file__).parent.parent / "docs" / "api-fields"

# Published before a real reply showed a value for them.
_TYPE_STILL_OPEN = {
    "shipment": {"deliveryWindowType"},
    "track_and_trace": {
        "eta.minutesOverdue",
        "expectedReturnDate",
        "networkPartnerName",
        "networkPartnerCountry",
        "partnerBarcode",
    },
    "letter": set(),
}

_ACCOUNT_EXTRA = {
    "shipment_type": "Parcel",
    "delivery_address_type": "Recipient",
    "delivery_window_type": "ExampleWindow",
    "creation_date_time": "2026-05-21T14:00:00+02:00",
}


def _coordinator(hass, colli=None, **options) -> PostNLCoordinator:
    entry = MagicMock()
    entry.options = options
    coordinator = PostNLCoordinator(hass, entry)
    coordinator.jouw_api = MagicMock()
    coordinator.jouw_api.track_and_trace.return_value = (
        {"colli": {BARCODE: colli}} if colli else {}
    )
    return coordinator


def _tracked(colli, *, history: bool = False) -> dict:
    return transform_tracked_colli(BARCODE, colli, url=None, include_history=history)


@pytest.fixture(autouse=True)
def _inline_executor(hass, monkeypatch):
    """Run executor jobs inline, so a transform needs no thread."""

    async def run(func, *args):
        return func(*args)

    monkeypatch.setattr(hass, "async_add_executor_job", run)


async def test_account_parcel_without_details_has_the_account_fields(hass):
    coordinator = _coordinator(hass)

    parcel = await coordinator.transform_shipment(shipment(delivered=True))

    assert parcel["extra"] == _ACCOUNT_EXTRA
    coordinator.jouw_api.track_and_trace.assert_not_called()


async def test_account_parcel_with_details_has_both_sets(hass):
    coordinator = _coordinator(hass, detailed_colli())

    extra = (await coordinator.transform_shipment(shipment()))["extra"]

    assert extra == {
        # Shared names: the account list wins over Track & Trace.
        **_ACCOUNT_EXTRA,
        "origin_country": "NL",
        "live_eta": "2026-05-22T13:40:00+02:00",
        "planned_delivery_time_window_start": "2026-05-22T13:00:00+02:00",
        "planned_delivery_time_window_end": "2026-05-22T15:00:00+02:00",
        "is_delayed": False,
        "is_international": True,
        "international_status_phase": "ReceivedByPostNl",
        "partner_barcode": "EXAMPLE-PARTNER-1",
        "customer_reference": "EXAMPLE-ORDER-1",
    }


async def test_track_and_trace_fills_a_shared_name_the_account_lacks(hass):
    coordinator = _coordinator(hass, detailed_colli())
    reply = {**shipment(), "shipmentType": None, "deliveryAddressType": ""}

    extra = (await coordinator.transform_shipment(reply))["extra"]

    assert extra["shipment_type"] == "LetterboxParcel"
    assert extra["delivery_address_type"] == "ServicePoint"


async def test_delivered_parcel_keeps_the_details_without_a_new_request(hass):
    colli = detailed_colli()
    colli["analyticsInfo"]["allObservations"] = delivered_observations()
    coordinator = _coordinator(hass, colli, **{CONF_INCLUDE_HISTORY: True})

    for _ in range(2):
        extra = (await coordinator.transform_shipment(shipment(delivered=True)))[
            "extra"
        ]
        assert extra["origin_country"] == "NL"
        assert "live_eta" not in extra
    coordinator.jouw_api.track_and_trace.assert_called_once()


async def test_failed_details_leave_the_account_fields(hass):
    coordinator = _coordinator(hass)
    coordinator.jouw_api.track_and_trace.side_effect = requests.exceptions.Timeout

    assert (await coordinator.transform_shipment(shipment()))["extra"] == (
        _ACCOUNT_EXTRA
    )


def test_tracking_only_parcel():
    assert _tracked(detailed_colli())["extra"] == {
        "shipment_type": "LetterboxParcel",
        "delivery_address_type": "ServicePoint",
        "origin_country": "NL",
        "live_eta": "2026-05-22T13:40:00+02:00",
        "planned_delivery_time_window_start": "2026-05-22T13:00:00+02:00",
        "planned_delivery_time_window_end": "2026-05-22T15:00:00+02:00",
        "is_delayed": False,
        "is_international": True,
        "international_status_phase": "ReceivedByPostNl",
        "partner_barcode": "EXAMPLE-PARTNER-1",
        "customer_reference": "EXAMPLE-ORDER-1",
    }


def test_a_parcel_not_scanned_yet_has_an_empty_extra():
    assert _tracked(None)["extra"] == {}


@pytest.mark.parametrize("eta", ["2026-05-22T13:40:00", "2026-05-22", "soon", 1])
def test_live_eta_needs_an_offset(eta):
    colli = tracked_colli()
    colli["routeInformation"]["expectedDeliveryTime"] = eta
    if not isinstance(eta, str):
        # The window code only reads strings; only ``extra`` is under test.
        del colli["routeInformation"]["plannedDeliveryTimeWindow"]

    assert "live_eta" not in _tracked(colli)["extra"]


def test_live_eta_only_while_out_for_delivery():
    colli = tracked_colli()
    colli["analyticsInfo"]["allObservations"] = observations()[:2]

    assert "live_eta" not in _tracked(colli)["extra"]


@pytest.mark.parametrize("flag", [False, None])
def test_international_phase_only_for_an_international_parcel(flag):
    colli = detailed_colli()
    colli["isInternational"] = flag

    assert "international_status_phase" not in _tracked(colli)["extra"]


@pytest.mark.parametrize("fields", [SHIPMENT, TRACKING])
@pytest.mark.parametrize("value", [{"name": "x"}, ["x"]])
def test_extra_leaves_out_anything_but_a_single_value(fields, value):
    for path in fields.extra:
        raw = value
        for key in reversed(path.split(".")):
            raw = {key: raw}
        assert fields.build_extra(raw) == {}


def test_known_payloads_log_nothing(caplog):
    for reply in (shipment(), shipment(delivered=True)):
        SHIPMENT.warn_unknown_fields(reply)
    for colli in (
        tracked_colli(),
        tracked_colli(delivered=True),
        registered_colli_be(),
        detailed_colli(),
        track_and_trace()["colli"][BARCODE],
    ):
        TRACKING.warn_unknown_fields(colli)
    extract_letters(
        sdui_payload(
            [
                {
                    "type": "Letter",
                    "editId": "L1",
                    "title": "16 juni",
                    "isUnread": True,
                    "image": {"url": "https://example.com/a", "loginRequired": True},
                    "action": {"selectedScreenUrl": "https://example.com/b"},
                }
            ]
        )
    )

    assert not caplog.records


async def test_each_fresh_reply_is_checked(hass, caplog):
    colli = tracked_colli()
    colli["brandNewDetail"] = "secret-1"
    coordinator = _coordinator(hass, colli)
    reply = {**shipment(), "brandNewField": "secret-2"}

    await coordinator.transform_shipment(reply)
    await coordinator.transform_shipment(reply)
    extract_letters(sdui_payload([{"type": "Letter", "stamp": "secret-3"}]))

    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 3
    text = "".join(r.getMessage() for r in warnings)
    assert "brandNewField" in text
    assert "brandNewDetail" in text
    assert "stamp" in text
    assert "secret" not in text
    assert "__typename" not in text


def test_unknown_fields_are_logged_once_by_name_only(caplog):
    colli = tracked_colli()
    colli["brandNew"] = "secret-1"
    colli["analyticsInfo"]["allObservations"][0]["depot"] = "secret-2"

    TRACKING.warn_unknown_fields(colli)
    TRACKING.warn_unknown_fields(colli)

    assert len(caplog.records) == 1
    assert "analyticsInfo.allObservations.depot, brandNew" in caplog.text
    assert "secret" not in caplog.text


def test_extra_is_kept_out_of_the_recorder():
    assert "extra" in PostNLParcelSensor._unrecorded_attributes


def test_diagnostics_redacts_what_raw_never_held():
    [parcel] = _redact_parcels([_tracked(detailed_colli())])

    assert parcel["extra"]["partner_barcode"] == "**REDACTED**"
    assert parcel["extra"]["customer_reference"] == "**REDACTED**"
    assert parcel["raw"]["observations"][0]["description"] != "**REDACTED**"


_OBSERVATIONS = observations()


def _raw(**changes) -> dict:
    return {
        "key": "K1",
        "barcode": BARCODE,
        "name": "Example Shop",
        "url": "https://example.com/parcel",
        "shipment_type": "Parcel",
        "receiver_title": None,
        "receiver": None,
        "source_display_name": None,
        "sender_company": None,
        "status_message": "Bezorger is onderweg",
        "observations": _OBSERVATIONS,
        "delivered": False,
        "delivery_date": None,
        "delivery_address_type": "Recipient",
        "planned_date": None,
        "planned_from": None,
        "planned_to": None,
        "expected_datetime": None,
        "expected_to": None,
        "pickup_point": None,
        "dimensions": None,
        **changes,
    }


async def test_raw_of_an_active_account_parcel_is_unchanged(hass):
    coordinator = _coordinator(hass, track_and_trace()["colli"][BARCODE])

    assert (await coordinator.transform_shipment(shipment()))["raw"] == _raw()


async def test_raw_of_a_delivered_account_parcel_is_unchanged(hass):
    parcel = await _coordinator(hass).transform_shipment(shipment(delivered=True))

    expected = _raw(
        status_message="Pakket is bezorgd",
        delivered=True,
        delivery_date="2026-05-22T13:15:00",
    )
    del expected["observations"]
    assert parcel["raw"] == expected


def test_raw_of_a_tracked_parcel_is_unchanged():
    assert _tracked(tracked_colli())["raw"] == {
        "key": BARCODE,
        "barcode": BARCODE,
        "name": "Example Shop",
        "url": None,
        "shipment_type": None,
        "receiver": "Example Receiver",
        "status_message": "Bezorger is onderweg",
        "observations": _OBSERVATIONS,
        "delivered": None,
        "delivery_date": None,
        "delivery_address_type": None,
        "planned_date": "2026-05-22T14:00:00+02:00",
        "planned_from": "2026-05-22T13:00:00+02:00",
        "planned_to": "2026-05-22T15:00:00+02:00",
        "expected_datetime": "2026-05-22T13:40:00+02:00",
        "expected_to": None,
        "pickup_point": None,
        "dimensions": {"weight": 1200, "depth": 300, "width": 200, "height": 100},
    }


def _tables(text: str) -> list[tuple[str, dict[str, str]]]:
    """Return ``(object name or "", row)`` for every field row of a document."""
    rows = []
    name = ""
    head: list[str] = []
    for line in text.splitlines():
        if line.startswith("#"):
            found = re.fullmatch(r"#+ `([^`]+)`", line)
            name = found.group(1) if found else ""
        elif line.startswith("| Field |"):
            head = [cell.strip() for cell in line.strip("|").split("|")]
        elif line.startswith("| `"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            rows.append((name, dict(zip(head, cells, strict=True))))
    return rows


def _check(text: str, fields, record: str) -> None:
    rows = _tables(text)
    paths = [row["Field"].strip("`") for _, row in rows]
    published = {
        row["Field"].strip("`"): row["In `extra` as"].strip("`")
        for _, row in rows
        if row["In `extra` as"] != "no"
    }
    assert len(paths) == len(set(paths))
    assert published == fields.extra
    assert set(paths) == fields.known
    untyped = {
        row["Field"].strip("`")
        for _, row in rows
        if row["In `extra` as"] != "no" and row["Type"] == "not confirmed"
    }
    assert untyped == _TYPE_STILL_OPEN[record]
    # Every object listed field by field has its own heading, holding its fields.
    assert {name for name, _ in rows if name} == fields.containers
    for name, row in rows:
        assert row["Field"].strip("`").rpartition(".")[0] == name


def test_the_letter_document_matches_the_module():
    _check((_DOCS / "letter.md").read_text("utf-8"), LETTER, "letter")


def test_the_tracking_document_matches_the_module():
    text = (_DOCS / "track_and_trace.md").read_text("utf-8")
    _check(text, TRACKING, "track_and_trace")


def test_the_account_document_matches_both_modules():
    """An account parcel's document holds the account list and Track & Trace."""
    text = (_DOCS / "shipment.md").read_text("utf-8")
    account, details = text.split("\n## Track & Trace\n")
    _check(account, SHIPMENT, "shipment")
    _check(details, TRACKING, "track_and_trace")
