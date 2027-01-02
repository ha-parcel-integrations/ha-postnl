"""Tests for the repair issue about automations and scripts that read ``raw``."""

from datetime import timedelta
import logging

from homeassistant.core import CoreState
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.postnl import async_remove_entry
from custom_components.postnl.const import CONF_SOURCE, DOMAIN, SOURCE_TRACKING
from custom_components.postnl.raw_usage import (
    ISSUE_ID,
    _reads_raw,
    async_watch_raw_usage,
)

_SENSOR = "sensor.my_parcels"
_READS_RAW = "{{ state_attr('sensor.my_parcels', 'parcels')[0].raw.name }}"
_READS_EXTRA = "{{ state_attr('sensor.my_parcels', 'parcels')[0].extra.name }}"


def _automation(template: str, **extra) -> dict:
    return {
        "alias": "Parcel message",
        "triggers": [{"trigger": "event", "event_type": "test_event"}],
        "actions": [{"action": "test.notify", "data": {"message": template}}],
        **extra,
    }


def _script(template: str) -> dict:
    return {
        "tell_me": {
            "alias": "Tell me",
            "sequence": [{"action": "test.notify", "data": {"message": template}}],
        }
    }


def _issue(hass) -> ir.IssueEntry | None:
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    return issue if issue and issue.active else None


@pytest.fixture
def watch(hass):
    """Start the check on an entry that has one, renamed, sensor."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SOURCE: SOURCE_TRACKING})
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, "x", suggested_object_id="my_parcels", config_entry=entry
    )
    coordinator = DataUpdateCoordinator(
        hass,
        logging.getLogger(__name__),
        name="test",
        config_entry=entry,
        update_interval=timedelta(hours=1),
    )

    def _start():
        async_watch_raw_usage(hass, entry, coordinator)
        return entry, coordinator

    return _start


@pytest.mark.parametrize(
    "text",
    [
        "{{ parcel.raw.name }}",
        "{{ parcel['raw']['name'] }}",
        '{{ parcel.get("raw") }}',
        "{{ parcels | map(attribute='raw.name') | list }}",
        "raw",
    ],
)
def test_ways_to_read_raw(text):
    assert _reads_raw({"a": [_SENSOR, {"b": text}]}, {_SENSOR})


@pytest.mark.parametrize(
    "text",
    ["{{ parcel.raw_status }}", "{{ parcel['raw_status'] }}", "Raw fish", "rawhide"],
)
def test_text_that_does_not_read_raw(text):
    assert not _reads_raw({"a": [_SENSOR, text]}, {_SENSOR})


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ({"trigger": "event", "event_type": "postnl_parcel_registered"}, True),
        ({"trigger": "event", "event_type": "postnl_outgoing_parcel_delivered"}, True),
        ({"trigger": "device", "domain": "postnl", "device_id": "1"}, True),
        ({"trigger": "state", "entity_id": _SENSOR}, True),
        ({"trigger": "event", "event_type": "other_parcel_registered"}, False),
        ({"trigger": "state", "entity_id": "sensor.other"}, False),
        (None, False),
    ],
)
def test_only_what_uses_this_integration(source, found):
    config = {"triggers": [source], "x": "{{ trigger.event.data.raw.name }}"}
    assert _reads_raw(config, {_SENSOR}) is found


async def test_issue_names_the_automation_and_the_script(hass, watch):
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                _automation(_READS_RAW, id="42"),
                _automation(_READS_RAW, alias="From YAML"),
                _automation(_READS_EXTRA, alias="Moved already"),
            ]
        },
    )
    assert await async_setup_component(hass, "script", {"script": _script(_READS_RAW)})
    watch()

    issue = _issue(hass)
    assert issue is not None
    assert issue.translation_placeholders == {
        "items": "- From YAML\n"
        "- [Parcel message](/config/automation/edit/42)\n"
        "- [Tell me](/config/script/edit/tell_me)"
    }


async def test_no_issue_without_automations_or_scripts(hass, watch):
    watch()
    assert _issue(hass) is None


async def test_waits_until_home_assistant_has_started(hass, watch):
    hass.set_state(CoreState.starting)
    assert await async_setup_component(
        hass, "automation", {"automation": [_automation(_READS_RAW)]}
    )
    watch()
    assert _issue(hass) is None

    await hass.async_start()
    await hass.async_block_till_done()
    assert _issue(hass) is not None


async def test_issue_goes_once_nothing_reads_raw(hass, watch):
    assert await async_setup_component(
        hass, "automation", {"automation": [_automation(_READS_RAW)]}
    )
    assert await async_setup_component(hass, "script", {"script": _script(_READS_RAW)})
    _, coordinator = watch()
    [automation] = hass.data["automation"].entities
    [script] = hass.data["script"].entities

    automation.raw_config = _automation(_READS_EXTRA)
    hass.bus.async_fire("automation_reloaded")
    await hass.async_block_till_done()
    issue = _issue(hass)
    assert issue is not None
    assert "Parcel message" not in issue.translation_placeholders["items"]

    script.raw_config = _script(_READS_EXTRA)["tell_me"]
    coordinator.async_update_listeners()
    assert _issue(hass) is None


async def test_ignoring_survives_a_new_check(hass, watch):
    assert await async_setup_component(
        hass, "automation", {"automation": [_automation(_READS_RAW)]}
    )
    _, coordinator = watch()
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_ID, True)
    coordinator.async_update_listeners()
    assert _issue(hass).dismissed_version is not None


async def test_issue_goes_with_the_last_entry_only(hass, watch):
    assert await async_setup_component(
        hass, "automation", {"automation": [_automation(_READS_RAW)]}
    )
    entry, _ = watch()
    other = MockConfigEntry(domain=DOMAIN, data={CONF_SOURCE: SOURCE_TRACKING})
    other.add_to_hass(hass)

    await async_remove_entry(hass, other)
    assert _issue(hass) is not None

    await hass.config_entries.async_remove(other.entry_id)
    await async_remove_entry(hass, entry)
    assert _issue(hass) is None
