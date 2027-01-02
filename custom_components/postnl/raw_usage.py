"""Repair issue for automations and scripts that still read ``raw``.

Temporary: it goes together with ``raw``.
"""

from __future__ import annotations

from collections.abc import Iterator
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN

ISSUE_ID = "raw_usage"
_LEARN_MORE_URL = "https://github.com/orgs/ha-parcel-integrations/discussions/83"

# ``parcel.raw``, ``parcel['raw']``, ``map(attribute='raw.x')``; not ``raw_status``.
_RAW = re.compile(r"""\.raw\b|['"]raw(?:\.[^'"]*)?['"]""")


def _strings(value: Any) -> Iterator[str]:
    """Yield every text in an automation or script configuration."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def _reads_raw(config: Any, entity_ids: set[str]) -> bool:
    """Whether a configuration uses this integration and seems to read ``raw``."""
    texts = list(_strings(config))
    # A state trigger names the attribute on its own: ``attribute: raw``.
    if not any(text == "raw" or _RAW.search(text) for text in texts):
        return False
    return any(
        # A device trigger holds the bare domain, an event trigger the prefix.
        text == DOMAIN
        or f"{DOMAIN}_parcel_" in text
        or f"{DOMAIN}_outgoing_parcel_" in text
        or any(entity_id in text for entity_id in entity_ids)
        for text in texts
    )


@callback
def _async_find(hass: HomeAssistant) -> list[str]:
    """Return a Markdown list item for each automation and script that reads ``raw``."""
    entity_ids = {
        entity.entity_id
        for entity in er.async_get(hass).entities.values()
        if entity.platform == DOMAIN
    }
    found = []
    for kind in ("automation", "script"):
        component = hass.data.get(kind)
        for entity in getattr(component, "entities", ()):
            if not _reads_raw(getattr(entity, "raw_config", None), entity_ids):
                continue
            name = entity.name or entity.entity_id
            # Without an id it lives in YAML only and has no editor to link to.
            found.append(
                f"- [{name}](/config/{kind}/edit/{entity.unique_id})"
                if entity.unique_id
                else f"- {name}"
            )
    return sorted(found)


@callback
def _async_check(hass: HomeAssistant) -> None:
    """Raise, update or clear the issue."""
    if not (found := _async_find(hass)):
        ir.async_delete_issue(hass, DOMAIN, ISSUE_ID)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_ID,
        is_fixable=False,
        learn_more_url=_LEARN_MORE_URL,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_ID,
        translation_placeholders={"items": "\n".join(found)},
    )


@callback
def async_watch_raw_usage(
    hass: HomeAssistant, entry: ConfigEntry, coordinator: DataUpdateCoordinator
) -> None:
    """Check once Home Assistant runs, and again as automations and scripts change."""

    @callback
    def _started(hass: HomeAssistant) -> None:
        # Not earlier: automations load late, and clearing the issue before they
        # are there would forget that the user ignored it.
        @callback
        def _refreshed() -> None:
            _async_check(hass)

        @callback
        def _reloaded(_event: Event) -> None:
            _async_check(hass)

        entry.async_on_unload(hass.bus.async_listen("automation_reloaded", _reloaded))
        # A script reload fires no event, so the next poll picks that up.
        entry.async_on_unload(coordinator.async_add_listener(_refreshed))
        _async_check(hass)

    entry.async_on_unload(async_at_started(hass, _started))


@callback
def async_clear_raw_usage(hass: HomeAssistant) -> None:
    """Drop the issue, once the last entry is removed."""
    ir.async_delete_issue(hass, DOMAIN, ISSUE_ID)
