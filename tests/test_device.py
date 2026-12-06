"""Tests for the shared device info of accounts and tracking hubs."""

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.postnl import hub_userinfo
from custom_components.postnl.const import (
    CONF_COUNTRY,
    CONF_POSTAL_CODE,
    CONF_SOURCE,
    DOMAIN,
    SOURCE_TRACKING,
)
from custom_components.postnl.device import build_device_info


def _hub(country: str, postal_code: str) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SOURCE: SOURCE_TRACKING},
        options={CONF_COUNTRY: country, CONF_POSTAL_CODE: postal_code},
    )


def test_account_always_links_to_jouw_postnl_nl():
    # Even when PostNL's userinfo says the account holder lives in Belgium.
    info = build_device_info(
        {"account_id": "abc", "email": "user@example.com", "country": "BE"}
    )
    assert info["configuration_url"] == "https://jouw.postnl.nl"
    assert info["name"] == "PostNL (user@example.com)"


def test_account_without_email():
    assert build_device_info({"account_id": "abc"})["name"] == "PostNL"


def test_belgian_hub_links_to_jouw_postnl_be():
    info = build_device_info(hub_userinfo(_hub("BE", "2000")))
    assert info["configuration_url"] == "https://jouw.postnl.be"
    assert info["name"] == "PostNL (2000)"
    assert info["identifiers"] == {(DOMAIN, "tracking_be_2000")}


def test_dutch_hub_links_to_jouw_postnl_nl():
    info = build_device_info(hub_userinfo(_hub("NL", "1234AB")))
    assert info["configuration_url"] == "https://jouw.postnl.nl"
