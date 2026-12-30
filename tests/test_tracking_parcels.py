"""Tests for the tracking hub's parser and the public Track & Trace client."""

from unittest.mock import MagicMock

import pytest
import requests

from custom_components.postnl.const import ParcelStatus
from custom_components.postnl.parcels import _party_name, transform_tracked_colli
from custom_components.postnl.tracking_api import (
    BASE_URL,
    PostNLTrackingAPI,
    PostNLTrackingError,
    normalize_barcode,
    normalize_postal_code,
    public_url,
    shipment_key,
)

from .payloads import registered_colli_be, tracked_colli

CODE = "3SABCD1234567"
URL = "https://jouw.postnl.be/track-and-trace/3SABCD1234567-BE-2000"


def test_out_for_delivery_colli_maps_to_the_canonical_parcel():
    parcel = transform_tracked_colli(
        CODE, tracked_colli(), url=URL, include_history=False
    )

    assert parcel["carrier"] == "PostNL"
    assert parcel["barcode"] == CODE
    assert parcel["status"] is ParcelStatus.OUT_FOR_DELIVERY
    assert parcel["raw_status"] == "Bezorger is onderweg"
    assert parcel["delivered"] is False
    assert parcel["delivered_at"] is None
    assert parcel["sender"] == "Example Shop"
    assert parcel["receiver"] == "Example Receiver"
    assert parcel["url"] == URL
    # PostNL's narrow ETA sharpens the window start; the end stays (#28).
    assert parcel["planned_from"] == "2026-05-22T13:40:00+02:00"
    assert parcel["planned_to"] == "2026-05-22T15:00:00+02:00"
    assert parcel["weight"] == 1.2
    assert parcel["dimensions"]["text"] == "30 x 20 x 10 cm"
    assert parcel["contents"] is None
    assert parcel["history"] is None
    assert parcel["pickup"] is False
    assert parcel["raw"]["key"] == CODE


def test_delivered_colli_takes_the_delivery_time_from_the_observations():
    parcel = transform_tracked_colli(
        CODE, tracked_colli(delivered=True), url=URL, include_history=True
    )

    assert parcel["status"] is ParcelStatus.DELIVERED
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] == "2026-05-22T13:15:00+02:00"
    # The window is emptied once the parcel is delivered.
    assert parcel["planned_from"] is None
    assert parcel["planned_to"] is None
    assert [entry["status"] for entry in parcel["history"]] == [
        ParcelStatus.REGISTERED,
        ParcelStatus.IN_TRANSIT,
        ParcelStatus.IN_TRANSIT,
        ParcelStatus.OUT_FOR_DELIVERY,
        ParcelStatus.DELIVERED,
    ]


def test_live_belgian_answer_maps_to_registered():
    parcel = transform_tracked_colli(
        CODE, registered_colli_be(), url=URL, include_history=False
    )

    assert parcel["status"] is ParcelStatus.REGISTERED
    assert parcel["delivered"] is False
    assert parcel["sender"] == "Example Shop"
    # An empty personName falls through to companyName.
    assert parcel["receiver"] == "Example Receiver"
    assert parcel["planned_from"] == "2026-12-08T11:30:00+01:00"
    assert parcel["planned_to"] == "2026-12-08T15:30:00+01:00"
    assert parcel["pickup"] is False
    assert parcel["weight"] is None


def test_is_delivered_wins_and_brings_its_delivery_date():
    colli = registered_colli_be()
    colli["isDelivered"] = True
    colli["deliveryDate"] = "2026-12-08T12:05:00+01:00"

    parcel = transform_tracked_colli(CODE, colli, url=URL, include_history=False)

    assert parcel["status"] is ParcelStatus.DELIVERED
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] == "2026-12-08T12:05:00+01:00"
    assert parcel["planned_from"] is None


def test_eta_block_is_used_without_route_information():
    colli = tracked_colli()
    del colli["routeInformation"]
    colli["eta"] = {
        "start": "2026-05-23T09:00:00+02:00",
        "end": "2026-05-23T13:00:00+02:00",
    }
    colli["analyticsInfo"]["allObservations"] = colli["analyticsInfo"][
        "allObservations"
    ][:2]

    parcel = transform_tracked_colli(CODE, colli, url=URL, include_history=False)

    assert parcel["status"] is ParcelStatus.IN_TRANSIT
    assert parcel["planned_from"] == "2026-05-23T09:00:00+02:00"
    assert parcel["planned_to"] == "2026-05-23T13:00:00+02:00"


def test_pickup_point_delivery_counts_as_pickup():
    colli = tracked_colli()
    colli["deliveryAddressType"] = "ServicePoint"

    parcel = transform_tracked_colli(CODE, colli, url=URL, include_history=False)

    assert parcel["pickup"] is True


def test_status_text_is_the_fallback_without_observations():
    colli = {"statusPhase": {"message": "Pakket is aangemeld"}}

    parcel = transform_tracked_colli(CODE, colli, url=URL, include_history=False)

    assert parcel["status"] is ParcelStatus.REGISTERED
    assert parcel["sender"] is None
    assert parcel["dimensions"] is None


def test_missing_colli_still_yields_a_parcel():
    parcel = transform_tracked_colli(CODE, None, url=URL, include_history=True)

    assert parcel["barcode"] == CODE
    assert parcel["status"] is ParcelStatus.UNKNOWN
    assert parcel["raw_status"] is None
    assert parcel["delivered"] is False
    assert parcel["history"] == []


def test_colli_without_status_text_reports_unknown():
    parcel = transform_tracked_colli(CODE, {"x": 1}, url=URL, include_history=False)

    assert parcel["status"] is ParcelStatus.UNKNOWN
    assert parcel["raw_status"] == "Unknown"


@pytest.mark.parametrize(
    ("party", "expected"),
    [
        (None, None),
        ("Shop", None),
        ({"names": {"companyName": " Shop "}}, "Shop"),
        ({"names": {"personName": "Jan"}}, "Jan"),
        ({"companyName": "Flat Shop"}, "Flat Shop"),
        ({"names": None, "companyName": "Flat Shop"}, "Flat Shop"),
        ({"names": {"companyName": "  "}}, None),
    ],
)
def test_party_name(party, expected):
    assert _party_name(party) == expected


def test_normalisers_and_keys():
    assert normalize_barcode(" 3sabcd-1234 567 ") == "3SABCD1234567"
    assert normalize_barcode(None) == ""
    assert normalize_postal_code("1234 ab") == "1234AB"
    # The parcel card sends the entity-id slug of the hub's postcode.
    assert normalize_postal_code("1234_ab") == "1234AB"
    assert shipment_key(CODE, "BE", "2000") == "3SABCD1234567-BE-2000"
    assert shipment_key(CODE, "NL", "") == "3SABCD1234567-NL"
    assert public_url(CODE, "BE", "2000") == URL
    assert public_url(CODE, "NL", "1234AB").startswith("https://jouw.postnl.nl/")


def _api(response=None, side_effect=None) -> PostNLTrackingAPI:
    api = PostNLTrackingAPI()
    api.client = MagicMock()
    if side_effect is not None:
        api.client.get.side_effect = side_effect
    else:
        api.client.get.return_value = response
    return api


def _response(payload=None, *, json_error=False, status_error=False) -> MagicMock:
    response = MagicMock()
    if status_error:
        response.raise_for_status.side_effect = requests.HTTPError("503")
    if json_error:
        response.json.side_effect = ValueError("not json")
    else:
        response.json.return_value = payload
    return response


def test_api_returns_the_parcels_colli():
    api = _api(_response({"colli": {CODE: {"statusPhase": {}}, "OTHER": {}}}))

    assert api.colli(CODE, "BE", "2000") == {"statusPhase": {}}
    api.client.get.assert_called_once_with(
        BASE_URL + "3SABCD1234567-BE-2000",
        params={"language": "nl"},
        timeout=PostNLTrackingAPI.timeout,
    )


def test_api_takes_a_single_colli_under_another_spelling():
    api = _api(_response({"colli": {"3SABCD1234567X": {"a": 1}}}))

    assert api.colli(CODE, "BE", "2000") == {"a": 1}


@pytest.mark.parametrize(
    "payload",
    [{"colli": {}}, {"colli": None}, {"colli": "x"}, {}, {"colli": {CODE: {}}}],
)
def test_api_returns_none_for_an_unknown_code(payload):
    assert _api(_response(payload)).colli(CODE, "BE", "2000") is None


@pytest.mark.parametrize(
    "api",
    [
        pytest.param(
            lambda: _api(side_effect=requests.ConnectionError("x")), id="network"
        ),
        pytest.param(lambda: _api(_response(status_error=True)), id="http"),
        pytest.param(lambda: _api(_response(json_error=True)), id="json"),
        pytest.param(lambda: _api(_response(["not", "a", "dict"])), id="shape"),
    ],
)
def test_api_raises_when_postnl_fails(api):
    with pytest.raises(PostNLTrackingError):
        api().colli(CODE, "BE", "2000")


def test_api_sends_home_assistants_own_user_agent():
    # jouw.postnl.nl answers it like a browser; the browser agent is login-only.
    agent = PostNLTrackingAPI().client.headers["User-Agent"]
    assert agent.startswith("HomeAssistant/")
    assert "Mozilla" not in agent


def test_api_close_releases_the_session():
    api = _api(_response({}))
    api.close()
    api.client.close.assert_called_once()


def test_tracked_colli_names_its_pickup_point_and_expected_end():
    colli = tracked_colli()
    colli["deliveryAddressType"] = "ServicePoint"
    colli["retailDeliveryLocation"] = {"locationName": "De Winkel"}
    colli["routeInformation"]["expectedDeliveryTimeWindow"] = {
        "startDateTime": "2026-05-22T13:30:00+02:00",
        "endDateTime": "2026-05-22T14:00:00+02:00",
    }
    parcel = transform_tracked_colli("3S1", colli, url=None, include_history=False)
    assert parcel["pickup_point"] == "De Winkel"
    assert parcel["raw"]["expected_to"] == "2026-05-22T14:00:00+02:00"
