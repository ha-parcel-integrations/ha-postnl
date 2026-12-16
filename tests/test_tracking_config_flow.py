"""Tests for the tracking-codes branch of the config flow and its options."""

from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.postnl.config_flow import valid_postal_code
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
)
from custom_components.postnl.tracking_api import PostNLTrackingError

from .payloads import tracked_colli

COLLI = "custom_components.postnl.config_flow.PostNLTrackingAPI.colli"
# The hub's own client, which a loaded hub polls with.
TRACKER = "custom_components.postnl.tracking_api.PostNLTrackingAPI.colli"


async def _start_tracking_flow(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "tracking"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "tracking"
    return result


async def test_tracking_flow_creates_a_belgian_hub_by_default(hass):
    result = await _start_tracking_flow(hass)
    with patch("custom_components.postnl.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_POSTAL_CODE: " 2000 "}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "PostNL (2000)"
    assert result["data"] == {CONF_SOURCE: SOURCE_TRACKING}
    assert result["options"] == {
        CONF_COUNTRY: "BE",
        CONF_POSTAL_CODE: "2000",
        CONF_PARCELS: [],
        CONF_DELIVERED_FILTER_TYPE: "days",
        CONF_DELIVERED_FILTER_AMOUNT: 7,
        CONF_INCLUDE_HISTORY: False,
    }
    assert result["result"].unique_id == "tracking_BE_2000"


async def test_tracking_flow_normalises_a_dutch_postcode(hass):
    result = await _start_tracking_flow(hass)
    with patch("custom_components.postnl.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_POSTAL_CODE: "1234 ab", CONF_COUNTRY: "nl"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "PostNL (1234AB)"
    assert result["options"][CONF_COUNTRY] == "NL"
    assert result["options"][CONF_POSTAL_CODE] == "1234AB"


async def test_tracking_flow_rejects_a_postcode_of_the_wrong_country(hass):
    result = await _start_tracking_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_POSTAL_CODE: "1234AB", CONF_COUNTRY: "be"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_POSTAL_CODE: "invalid_postal_code"}


async def test_tracking_flow_aborts_for_a_postcode_already_set_up(hass):
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="tracking_BE_2000",
        data={CONF_SOURCE: SOURCE_TRACKING},
        options={CONF_COUNTRY: "BE", CONF_POSTAL_CODE: "2000"},
    ).add_to_hass(hass)

    result = await _start_tracking_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_POSTAL_CODE: "2000", CONF_COUNTRY: "be"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("country", "postal_code", "valid"),
    [
        ("BE", "2000", True),
        ("BE", "200", False),
        ("NL", "1234AB", True),
        ("NL", "0234AB", False),
        ("NL", "1234SS", False),
        ("XX", "anything", True),
        ("XX", "", False),
    ],
)
def test_valid_postal_code(country, postal_code, valid):
    assert valid_postal_code(country, postal_code) is valid


def _hub(hass, parcels=()):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="PostNL (2000)",
        unique_id="tracking_BE_2000",
        data={CONF_SOURCE: SOURCE_TRACKING},
        options={
            CONF_COUNTRY: "BE",
            CONF_POSTAL_CODE: "2000",
            CONF_PARCELS: [{CONF_TRACKING_CODE: code} for code in parcels],
            CONF_DELIVERED_FILTER_TYPE: "days",
            CONF_DELIVERED_FILTER_AMOUNT: 7,
            CONF_INCLUDE_HISTORY: False,
        },
    )
    entry.add_to_hass(hass)
    return entry


async def _open_hub_options(hass, entry, step):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["parcels", "settings"]
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_hub_options_add_a_code_after_checking_it(hass):
    entry = _hub(hass, parcels=["3SOLD1"])
    result = await _open_hub_options(hass, entry, "parcels")
    assert result["step_id"] == "parcels"

    with patch(COLLI, return_value={"statusPhase": {}}) as colli:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"tracking_codes": ["3SOLD1", " 3snew2 ", "3SNEW2", ""]}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # Only the new code is looked up, once, for the hub's address.
    colli.assert_called_once_with("3SNEW2", "BE", "2000")
    assert entry.options[CONF_PARCELS] == [
        {CONF_TRACKING_CODE: "3SOLD1"},
        {CONF_TRACKING_CODE: "3SNEW2"},
    ]
    assert entry.options[CONF_POSTAL_CODE] == "2000"


async def test_hub_options_refuse_a_code_postnl_does_not_know(hass):
    entry = _hub(hass)
    result = await _open_hub_options(hass, entry, "parcels")

    with patch(COLLI, return_value=None):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"tracking_codes": ["3STYPO"]}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "tracking_code_not_found"}
    assert result["description_placeholders"] == {"tracking_code": "3STYPO"}
    assert entry.options[CONF_PARCELS] == []


async def test_hub_options_report_an_unreachable_postnl(hass):
    entry = _hub(hass)
    result = await _open_hub_options(hass, entry, "parcels")

    with patch(COLLI, side_effect=PostNLTrackingError("down")):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"tracking_codes": ["3SNEW"]}
        )

    assert result["errors"] == {"base": "cannot_connect"}


async def test_hub_options_remove_codes_without_a_lookup(hass):
    entry = _hub(hass, parcels=["3SOLD1", "3SOLD2"])
    result = await _open_hub_options(hass, entry, "parcels")

    with patch(COLLI) as colli:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"tracking_codes": ["3SOLD2"]}
        )

    colli.assert_not_called()
    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: "3SOLD2"}]


async def test_hub_options_removing_a_code_clears_its_contents(hass):
    entry = _hub(hass, parcels=["3SOLD1", "3SOLD2"])
    with patch(TRACKER, return_value=tracked_colli()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    store = entry.runtime_data.coordinator.contents_store
    store.async_set("3SOLD1", "Shoes")
    store.async_set("3SOLD2", "Books")

    result = await _open_hub_options(hass, entry, "parcels")
    with patch(TRACKER, return_value=tracked_colli()):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"tracking_codes": ["3SOLD2"]}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: "3SOLD2"}]
    # As with untrack_parcel: the dropped code's contents go, the kept stay.
    assert store.get("3SOLD1") is None
    assert store.get("3SOLD2") == "Books"


async def test_hub_options_settings(hass):
    entry = _hub(hass, parcels=["3SOLD1"])
    result = await _open_hub_options(hass, entry, "settings")
    assert result["step_id"] == "settings"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 3,
            CONF_INCLUDE_HISTORY: True,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_DELIVERED_FILTER_TYPE] == "parcels"
    assert entry.options[CONF_DELIVERED_FILTER_AMOUNT] == 3
    assert entry.options[CONF_INCLUDE_HISTORY] is True
    # The address and the codes survive a settings change.
    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: "3SOLD1"}]
    assert entry.options[CONF_POSTAL_CODE] == "2000"
