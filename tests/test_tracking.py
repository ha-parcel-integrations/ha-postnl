"""Tests for a tracking hub end to end: setup, polling, sensors and services."""

import asyncio
from contextlib import contextmanager
from functools import partial
import threading
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.postnl import hub_userinfo
from custom_components.postnl.const import (
    CONF_COUNTRY,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_INCLUDE_HISTORY,
    CONF_PARCELS,
    CONF_POSTAL_CODE,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    DOMAIN,
    SOURCE_TRACKING,
    ParcelStatus,
)
from custom_components.postnl.diagnostics import async_get_config_entry_diagnostics
from custom_components.postnl.services import _resolve_hub
from custom_components.postnl.tracking_api import PostNLTrackingError

from .payloads import tracked_colli

COLLI = "custom_components.postnl.tracking_api.PostNLTrackingAPI.colli"

ACTIVE = "3SACTIVE1"
DONE = "3SDONE2"
NEW = "3SNEW3"


def _hub(hass, parcels=(ACTIVE,), postal_code="2000", country="BE"):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"PostNL ({postal_code})",
        unique_id=f"tracking_{country}_{postal_code}",
        data={CONF_SOURCE: SOURCE_TRACKING},
        options={
            CONF_COUNTRY: country,
            CONF_POSTAL_CODE: postal_code,
            CONF_PARCELS: [{CONF_TRACKING_CODE: code} for code in parcels],
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 5,
            CONF_INCLUDE_HISTORY: False,
        },
    )
    entry.add_to_hass(hass)
    return entry


class FakePostNL:
    """Answers per barcode: a colli, ``None`` (unknown) or an exception."""

    def __init__(self, answers=None):
        self.answers = {
            ACTIVE: tracked_colli(),
            DONE: tracked_colli(delivered=True),
            NEW: tracked_colli(),
            **(answers or {}),
        }
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, barcode, country, postal_code):
        self.calls.append((barcode, country, postal_code))
        answer = self.answers.get(barcode)
        if isinstance(answer, Exception):
            raise answer
        return answer


@contextmanager
def _postnl(fake: FakePostNL):
    with patch(COLLI, side_effect=fake):
        yield fake


async def _setup(hass, entry, fake=None):
    fake = fake or FakePostNL()
    with _postnl(fake):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return fake


def _entity_id(hass, entry, suffix):
    account_id = hub_userinfo(entry)["account_id"]
    return er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{account_id}_{suffix}"
    )


async def test_hub_sets_up_the_canonical_sensors(hass):
    entry = _hub(hass, parcels=(ACTIVE, DONE))
    fake = await _setup(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert ("3SACTIVE1", "BE", "2000") in fake.calls
    assert entry.runtime_data.auth is None

    incoming = hass.states.get(_entity_id(hass, entry, "incoming_parcels"))
    assert incoming.entity_id == "sensor.postnl_2000_incoming_parcels"
    assert incoming.state == "1"
    parcel = incoming.attributes["parcels"][0]
    assert parcel["barcode"] == ACTIVE
    assert parcel["status"] == ParcelStatus.OUT_FOR_DELIVERY
    assert parcel["url"].startswith("https://jouw.postnl.be/track-and-trace/")

    delivered = hass.states.get(_entity_id(hass, entry, "delivered_parcels"))
    assert delivered.entity_id == "sensor.postnl_2000_delivered_parcels"
    assert [p["barcode"] for p in delivered.attributes["parcels"]] == [DONE]

    # The per-parcel sensor of the active code, nothing for letters or outgoing.
    assert _entity_id(hass, entry, ACTIVE) is not None
    for missing in ("letters", "outgoing_parcels", "outgoing_delivered_parcels"):
        assert _entity_id(hass, entry, missing) is None
    assert hass.states.get("calendar.postnl_2000_deliveries") is not None
    assert hass.states.get("button.postnl_2000_refresh") is not None

    assert hass.services.has_service(DOMAIN, "track_parcel")
    assert hass.services.has_service(DOMAIN, "untrack_parcel")
    assert hass.services.has_service(DOMAIN, "update_contents")


async def test_delivered_codes_are_not_fetched_again_and_polling_stops(hass):
    entry = _hub(hass, parcels=(DONE,))
    fake = await _setup(hass, entry)
    coordinator = entry.runtime_data.coordinator
    assert coordinator.update_interval is None
    assert coordinator.current_tier_minutes is None

    fake.calls.clear()
    with _postnl(fake):
        await coordinator.async_refresh()
    assert fake.calls == []
    assert [p["barcode"] for p in coordinator.delivered_receiver] == [DONE]


async def test_active_codes_keep_polling(hass):
    entry = _hub(hass)
    await _setup(hass, entry)
    coordinator = entry.runtime_data.coordinator

    assert coordinator.update_interval is not None
    assert coordinator.current_tier_minutes is not None


async def test_a_failed_lookup_keeps_the_previous_answer(hass):
    entry = _hub(hass, parcels=(ACTIVE, NEW))
    fake = await _setup(hass, entry)
    coordinator = entry.runtime_data.coordinator

    fake.answers[ACTIVE] = PostNLTrackingError("blip")
    with _postnl(fake):
        await coordinator.async_refresh()

    assert coordinator.last_update_success
    statuses = {p["barcode"]: p["status"] for p in coordinator.data["receiver"]}
    assert statuses[ACTIVE] is ParcelStatus.OUT_FOR_DELIVERY


async def test_every_lookup_failing_without_a_cache_fails_the_refresh(hass):
    entry = _hub(hass)
    fake = FakePostNL({ACTIVE: PostNLTrackingError("down")})
    with _postnl(fake):
        assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_an_unexpected_error_fails_the_refresh_and_keeps_a_cadence(hass):
    entry = _hub(hass)
    fake = await _setup(hass, entry)
    coordinator = entry.runtime_data.coordinator

    fake.answers[ACTIVE] = RuntimeError("bug")
    with _postnl(fake):
        await coordinator.async_refresh()

    assert not coordinator.last_update_success
    assert coordinator.update_interval is not None


async def test_a_code_postnl_forgot_shows_as_unknown(hass):
    entry = _hub(hass, parcels=(NEW,))
    fake = FakePostNL({NEW: None})
    await _setup(hass, entry, fake)

    parcel = entry.runtime_data.coordinator.data["receiver"][0]
    assert parcel["barcode"] == NEW
    assert parcel["status"] is ParcelStatus.UNKNOWN


@pytest.mark.parametrize("first_answer", [PostNLTrackingError("blip"), None])
async def test_the_first_answer_after_a_placeholder_fires_no_events(hass, first_answer):
    """A delivered code whose lookup failed at startup is no fresh delivery."""
    entry = _hub(hass, parcels=(ACTIVE, DONE))
    fake = await _setup(hass, entry, FakePostNL({DONE: first_answer}))
    coordinator = entry.runtime_data.coordinator
    statuses = {p["barcode"]: p["status"] for p in coordinator.data["receiver"]}
    assert statuses[DONE] is ParcelStatus.UNKNOWN

    events = []
    for name in ("registered", "status_changed", "delivered", "delivery_time_changed"):
        hass.bus.async_listen(f"{DOMAIN}_parcel_{name}", events.append)

    # Still no answer: the placeholder fires nothing either.
    with _postnl(fake):
        await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert events == []

    fake.answers[DONE] = tracked_colli(delivered=True)
    with _postnl(fake):
        await coordinator.async_refresh()
    await hass.async_block_till_done()

    statuses = {p["barcode"]: p["status"] for p in coordinator.data["receiver"]}
    assert statuses[DONE] is ParcelStatus.DELIVERED
    assert events == []


async def test_a_tracked_parcel_fires_events_once_it_has_answered(hass):
    """After its first answer a code fires events like any other parcel."""
    entry = _hub(hass, parcels=(ACTIVE, NEW))
    fake = await _setup(hass, entry, FakePostNL({NEW: PostNLTrackingError("blip")}))
    coordinator = entry.runtime_data.coordinator

    fake.answers[NEW] = tracked_colli()
    with _postnl(fake):
        await coordinator.async_refresh()

    delivered = []
    hass.bus.async_listen(f"{DOMAIN}_parcel_delivered", delivered.append)
    fake.answers[NEW] = tracked_colli(delivered=True)
    with _postnl(fake):
        await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert [e.data["barcode"] for e in delivered] == [NEW]


async def test_hub_has_no_account_api(hass):
    entry = _hub(hass)
    await _setup(hass, entry)
    with pytest.raises(UpdateFailed):
        await entry.runtime_data.coordinator.async_get_jouw_api()


async def test_track_parcel_checks_the_code_and_starts_tracking(hass):
    entry = _hub(hass, parcels=())
    fake = await _setup(hass, entry)

    with _postnl(fake):
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: " 3snew3 ", "contents": "Shoes"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: NEW}]
    coordinator = entry.runtime_data.coordinator
    parcel = coordinator.data["receiver"][0]
    assert parcel["barcode"] == NEW
    assert parcel["contents"] == "Shoes"
    # Polling restarted for the new active code.
    assert coordinator.update_interval is not None


async def test_track_parcel_refuses_an_unknown_code(hass):
    entry = _hub(hass, parcels=())
    fake = await _setup(hass, entry, FakePostNL({"3STYPO": None}))

    with _postnl(fake), pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "track_parcel", {CONF_TRACKING_CODE: "3STYPO"}, blocking=True
        )
    assert err.value.translation_key == "tracking_code_not_found"
    assert err.value.translation_placeholders == {
        "tracking_code": "3STYPO",
        "postal_code": "2000",
        "country": "BE",
    }
    assert entry.options[CONF_PARCELS] == []


async def test_track_parcel_reports_an_unreachable_postnl(hass):
    entry = _hub(hass, parcels=())
    fake = await _setup(hass, entry, FakePostNL({NEW: PostNLTrackingError("down")}))

    with _postnl(fake), pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "track_parcel", {CONF_TRACKING_CODE: NEW}, blocking=True
        )
    assert err.value.translation_key == "cannot_connect"


async def test_track_parcel_requires_a_code(hass):
    entry = _hub(hass, parcels=())
    await _setup(hass, entry)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "track_parcel", {CONF_TRACKING_CODE: " - "}, blocking=True
        )
    assert err.value.translation_key == "tracking_code_required"


async def test_track_parcel_on_a_tracked_code_only_updates_its_contents(hass):
    entry = _hub(hass)
    fake = await _setup(hass, entry)
    fake.calls.clear()

    with _postnl(fake):
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: ACTIVE, "contents": "Books"},
            blocking=True,
        )
        await hass.async_block_till_done()
        # The same value again changes nothing.
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: ACTIVE, "contents": "Books"},
            blocking=True,
        )

    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: ACTIVE}]
    assert entry.runtime_data.coordinator.data["receiver"][0]["contents"] == "Books"


async def test_track_parcel_picks_the_hub_by_postcode(hass):
    be = _hub(hass, parcels=())
    nl = _hub(hass, parcels=(), postal_code="1234AB", country="NL")
    # Setting up the integration loads every entry of the domain.
    fake = await _setup(hass, be)
    assert nl.state is ConfigEntryState.LOADED

    with _postnl(fake):
        # Several hubs and no postcode: ambiguous.
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(
                DOMAIN, "track_parcel", {CONF_TRACKING_CODE: NEW}, blocking=True
            )
        assert err.value.translation_key == "postal_code_required"

        # The parcel card sends the entity-id slug of the postcode.
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: NEW, CONF_POSTAL_CODE: "1234_ab"},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert (NEW, "NL", "1234AB") in fake.calls
        assert nl.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: NEW}]

        # The country alone also picks one.
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: ACTIVE, CONF_COUNTRY: "be"},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert be.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: ACTIVE}]

        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(
                DOMAIN,
                "track_parcel",
                {CONF_TRACKING_CODE: NEW, CONF_POSTAL_CODE: "9999"},
                blocking=True,
            )
        assert err.value.translation_key == "no_hub_for_postal_code"

        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(
                DOMAIN,
                "track_parcel",
                {CONF_TRACKING_CODE: NEW, CONF_COUNTRY: "DE"},
                blocking=True,
            )
        assert err.value.translation_key == "no_hub_for_country"


async def test_track_parcel_ignores_a_postal_code_that_is_no_postcode(hass):
    entry = _hub(hass, parcels=())
    fake = await _setup(hass, entry)

    # The parcel card sends an account carrier's e-mail slug as postal_code.
    with _postnl(fake):
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: NEW, CONF_POSTAL_CODE: "user_example_com"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: NEW}]


async def test_two_quick_track_parcel_calls_keep_both_codes(hass):
    entry = _hub(hass, parcels=(ACTIVE,))
    fake = await _setup(hass, entry)
    other = "3SOTHER4"
    fake.answers[other] = tracked_colli()

    # Neither lookup answers before both are under way, so both calls are past
    # their first look at the code list when the first one writes.
    both_looking = threading.Barrier(2, timeout=5)

    def lookup(barcode, country, postal_code):
        both_looking.wait()
        return fake(barcode, country, postal_code)

    with patch(COLLI, side_effect=lookup):
        await asyncio.gather(
            *(
                hass.services.async_call(
                    DOMAIN,
                    "track_parcel",
                    {CONF_TRACKING_CODE: code, "contents": f"Box {code}"},
                    blocking=True,
                )
                for code in (NEW, other)
            )
        )
        await hass.async_block_till_done()

    assert sorted(p[CONF_TRACKING_CODE] for p in entry.options[CONF_PARCELS]) == [
        ACTIVE,
        NEW,
        other,
    ]
    store = entry.runtime_data.coordinator.contents_store
    assert store.get(NEW) == f"Box {NEW}"
    assert store.get(other) == f"Box {other}"


async def test_track_parcel_does_not_add_a_code_tracked_during_its_lookup(hass):
    entry = _hub(hass, parcels=())
    fake = await _setup(hass, entry)
    coordinator = entry.runtime_data.coordinator

    def lookup(barcode, country, postal_code):
        # The same code arrives meanwhile (another call, the options flow).
        # Queued on the loop ahead of this lookup's answer, so it lands
        # while track_parcel is still waiting.
        hass.loop.call_soon_threadsafe(
            partial(
                hass.config_entries.async_update_entry,
                entry,
                options={**entry.options, CONF_PARCELS: [{CONF_TRACKING_CODE: NEW}]},
            )
        )
        return fake(barcode, country, postal_code)

    with patch(COLLI, side_effect=lookup):
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: NEW, "contents": "Lamp"},
            blocking=True,
        )
        await hass.async_block_till_done()

    # Listed once, and the contents of this call still land.
    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: NEW}]
    assert coordinator.contents_store.get(NEW) == "Lamp"


async def test_track_parcel_needs_a_loaded_hub(hass):
    entry = _hub(hass, parcels=())
    fake = await _setup(hass, entry)
    second = _hub(hass, parcels=(), postal_code="9000")
    second.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    with _postnl(fake), pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: NEW, CONF_POSTAL_CODE: "9000"},
            blocking=True,
        )
    assert err.value.translation_key == "hub_not_loaded"


async def test_untrack_parcel_drops_the_code_and_its_contents(hass):
    entry = _hub(hass, parcels=(ACTIVE, NEW))
    fake = await _setup(hass, entry)
    coordinator = entry.runtime_data.coordinator
    coordinator.contents_store.async_set(ACTIVE, "Shoes")

    with _postnl(fake):
        await hass.services.async_call(
            DOMAIN,
            "untrack_parcel",
            {CONF_TRACKING_CODE: ACTIVE.lower(), CONF_POSTAL_CODE: "2000"},
            blocking=True,
        )
        # Untracking a code nobody tracks is a no-op, like the card expects.
        await hass.services.async_call(
            DOMAIN, "untrack_parcel", {CONF_TRACKING_CODE: "3SNOPE"}, blocking=True
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: NEW}]
    assert coordinator.contents_store.get(ACTIVE) is None
    assert [p["barcode"] for p in coordinator.data["receiver"]] == [NEW]
    # The per-parcel sensor of the dropped code is gone.
    assert _entity_id(hass, entry, ACTIVE) is None


async def test_untrack_parcel_ignores_a_postal_code_that_is_no_postcode(hass):
    entry = _hub(hass, parcels=(ACTIVE, NEW))
    fake = await _setup(hass, entry)

    # The card's e-mail slug for an account carrier, as with track_parcel.
    with _postnl(fake):
        await hass.services.async_call(
            DOMAIN,
            "untrack_parcel",
            {CONF_TRACKING_CODE: ACTIVE, CONF_POSTAL_CODE: "user_example_com"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: NEW}]


async def test_untrack_parcel_with_a_postcode_only_touches_that_hub(hass):
    be = _hub(hass, parcels=(ACTIVE,))
    nl = _hub(hass, parcels=(ACTIVE,), postal_code="1234AB", country="NL")
    fake = await _setup(hass, be)

    with _postnl(fake):
        await hass.services.async_call(
            DOMAIN,
            "untrack_parcel",
            {CONF_TRACKING_CODE: ACTIVE, CONF_POSTAL_CODE: "1234 ab"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert nl.options[CONF_PARCELS] == []
    assert be.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: ACTIVE}]


async def test_update_contents_works_for_a_tracked_code(hass):
    entry = _hub(hass)
    fake = await _setup(hass, entry)

    with _postnl(fake):
        await hass.services.async_call(
            DOMAIN,
            "update_contents",
            {"tracking_code": ACTIVE, "contents": "Lamp"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert entry.runtime_data.coordinator.data["receiver"][0]["contents"] == "Lamp"


_ACCOUNT_DATA = {
    CONF_USERNAME: "user@example.com",
    CONF_PASSWORD: "secret",
    "token": {
        "access_token": "tok",
        "refresh_token": "ref",
        "expires_at": 9_999_999_999,
        "issuer": "https://login.postnl.nl/",
    },
}


@contextmanager
def _account():
    with (
        patch(
            "custom_components.postnl.AsyncConfigEntryAuth.check_and_refresh_token",
            new=AsyncMock(return_value="tok"),
        ),
        patch(
            "custom_components.postnl.PostNLLoginAPI.userinfo",
            new=MagicMock(
                return_value={"account_id": "abc", "email": "user@example.com"}
            ),
        ),
        patch(
            "custom_components.postnl.coordinator.PostNLGraphql.shipments",
            new=MagicMock(
                return_value={
                    "trackedShipments": {"receiverShipments": [], "senderShipments": []}
                }
            ),
        ),
        patch(
            "custom_components.postnl.coordinator.PostNLJouwAPI.letters",
            new=MagicMock(return_value={"screen": {"sections": []}}),
        ),
    ):
        yield


async def test_account_and_hub_live_side_by_side(hass):
    account = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user@example.com",
        data=_ACCOUNT_DATA,
        options={"delivered_filter_type": "days", "delivered_filter_amount": 7},
    )
    account.add_to_hass(hass)
    with _account():
        assert await hass.config_entries.async_setup(account.entry_id)
        await hass.async_block_till_done()

    # An account alone offers no track_parcel, so the card shows no "Add parcel".
    assert account.state is ConfigEntryState.LOADED
    assert account.data == _ACCOUNT_DATA
    assert not hass.services.has_service(DOMAIN, "track_parcel")
    assert hass.services.has_service(DOMAIN, "update_contents")
    assert hass.states.get("sensor.postnl_account_letters") is not None

    hub = _hub(hass)
    await _setup(hass, hub)
    assert hass.services.has_service(DOMAIN, "track_parcel")

    # update_contents finds the hub that lists the code among both entries.
    with _postnl(FakePostNL()):
        await hass.services.async_call(
            DOMAIN,
            "update_contents",
            {"tracking_code": ACTIVE, "contents": "Tea"},
            blocking=True,
        )
        await hass.async_block_till_done()
    assert hub.runtime_data.coordinator.data["receiver"][0]["contents"] == "Tea"

    # Unloading the hub takes track/untrack with it, update_contents stays.
    assert await hass.config_entries.async_unload(hub.entry_id)
    assert not hass.services.has_service(DOMAIN, "track_parcel")
    assert not hass.services.has_service(DOMAIN, "untrack_parcel")
    assert hass.services.has_service(DOMAIN, "update_contents")

    with _account():
        assert await hass.config_entries.async_unload(account.entry_id)
    assert not hass.services.has_service(DOMAIN, "update_contents")


async def test_track_parcel_without_a_hub(hass):
    with pytest.raises(ServiceValidationError) as err:
        _resolve_hub(hass, None, None)
    assert err.value.translation_key == "tracking_hub_required"


async def test_hub_diagnostics_redact_the_address_and_codes(hass):
    entry = _hub(hass)
    await _setup(hass, entry)

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["entry_options"][CONF_POSTAL_CODE] == "**REDACTED**"
    assert diagnostics["entry_options"][CONF_PARCELS] == [
        {CONF_TRACKING_CODE: "**REDACTED**"}
    ]
    # The device name carries the postcode too.
    assert diagnostics["userinfo"]["device_name"] == "**REDACTED**"
    assert diagnostics["userinfo"]["account_id"] == "**REDACTED**"
    assert "2000" not in str(diagnostics["userinfo"])
    assert diagnostics["counts"]["receiver"] == 1
    assert diagnostics["counts"]["letters"] == 0
    [reply] = diagnostics["payloads"]["track_and_trace"]
    assert reply["recipient"] == "**REDACTED**"


async def test_a_field_the_hub_does_not_know_is_logged(hass, caplog):
    fake = FakePostNL({ACTIVE: {**tracked_colli(), "brandNewDetail": "secret-1"}})

    await _setup(hass, _hub(hass), fake)

    [warning] = [r for r in caplog.records if "does not know yet" in r.getMessage()]
    assert "brandNewDetail" in warning.getMessage()
    assert "secret" not in warning.getMessage()
