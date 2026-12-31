# SPDX-License-Identifier: Apache-2.0
# Derived from https://github.com/arjenbos/ha-postnl, Copyright (c) 2023 Arjen Bos; modified.
"""PostNL custom component for Home Assistant."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import requests
import urllib3

from .auth import TOKEN_ISSUER, AsyncConfigEntryAuth, PostNLAuth, PostNLAuthError
from .const import (
    CONF_COUNTRY,
    CONF_POSTAL_CODE,
    CONF_SOURCE,
    DEFAULT_COUNTRY,
    DOMAIN,
    HUB_CONFIGURATION_URL,
    PLATFORMS,
    SOURCE_ACCOUNT,
    SOURCE_TRACKING,
    TRACKING_PLATFORMS,
)
from .contents import ContentsStore
from .coordinator import PostNLCoordinator
from .login_api import PostNLLoginAPI
from .raw_usage import async_clear_raw_usage, async_watch_raw_usage
from .services import async_setup_services, async_unload_services
from .tracking_api import PostNLTrackingAPI
from .tracking_coordinator import PostNLTrackingCoordinator

_LOGGER = logging.getLogger(__name__)


@dataclass
class PostNLData:
    """Runtime data attached to a PostNL config entry."""

    auth: AsyncConfigEntryAuth | None
    coordinator: PostNLCoordinator
    userinfo: dict[str, Any]


type PostNLConfigEntry = ConfigEntry[PostNLData]


def entry_source(entry: ConfigEntry) -> str:
    """Return the entry's source; an entry from before the tracking hub is an account."""
    return entry.data.get(CONF_SOURCE, SOURCE_ACCOUNT)


def entry_platforms(entry: ConfigEntry) -> list:
    """Return the platforms the entry sets up."""
    if entry_source(entry) == SOURCE_TRACKING:
        return TRACKING_PLATFORMS
    return PLATFORMS


def hub_userinfo(entry: ConfigEntry) -> dict[str, Any]:
    """Return the account-shaped identity every platform keys its entities on.

    The platforms read ``account_id`` (unique ids, device identifier) and the
    device name from ``userinfo``; a hub has no account, so it gets one built
    from its address. The device is named after the postcode, so the entity
    ids read ``sensor.postnl_2000_incoming_parcels`` and the parcel card sends
    that postcode back to ``track_parcel``. A Belgian hub links to
    jouw.postnl.be: only a link, the lookups stay on jouw.postnl.nl. The
    account never gets this key, so it keeps linking to jouw.postnl.nl.
    """
    country = entry.options.get(CONF_COUNTRY, DEFAULT_COUNTRY)
    postal_code = entry.options.get(CONF_POSTAL_CODE, "")
    site = "jouw.postnl.be" if country == "BE" else "jouw.postnl.nl"
    return {
        "account_id": f"tracking_{country}_{postal_code}".lower(),
        "device_name": f"PostNL ({postal_code})",
        HUB_CONFIGURATION_URL: f"https://{site}",
    }


async def _async_setup_tracking(hass: HomeAssistant, entry: PostNLConfigEntry) -> bool:
    """Set up a tracking hub: no login, the public Track & Trace only."""
    api = await hass.async_add_executor_job(PostNLTrackingAPI)
    entry.async_on_unload(api.close)
    coordinator = PostNLTrackingCoordinator(hass, entry, api)
    entry.runtime_data = PostNLData(
        auth=None, coordinator=coordinator, userinfo=hub_userinfo(entry)
    )
    # First refresh before forwarding, as for the account (see AGENTS.md).
    await coordinator.contents_store.async_load()
    await coordinator.async_config_entry_first_refresh()

    await hass.config_entries.async_forward_entry_setups(entry, TRACKING_PLATFORMS)
    # Codes added or removed (service or options flow) apply live through a
    # refresh, which also restarts polling after the hub stopped.
    entry.async_on_unload(entry.add_update_listener(_async_hub_options_updated))
    async_setup_services(hass, hub=True)
    async_watch_raw_usage(hass, entry, coordinator)
    return True


async def _async_hub_options_updated(
    hass: HomeAssistant, entry: PostNLConfigEntry
) -> None:
    """Refresh the hub after its codes or settings changed."""
    await entry.runtime_data.coordinator.async_request_refresh()


async def async_setup_entry(hass: HomeAssistant, entry: PostNLConfigEntry) -> bool:
    """Set up PostNL from config entry."""
    _LOGGER.debug("Setup Entry PostNL")

    if entry_source(entry) == SOURCE_TRACKING:
        return await _async_setup_tracking(hass, entry)

    auth = AsyncConfigEntryAuth(hass, entry)

    try:
        await auth.check_and_refresh_token()
    except ConfigEntryAuthFailed:
        # Credentials are genuinely invalid — let HA prompt for reauth.
        raise
    except HomeAssistantError as exception:
        # Transient auth/login failure — retry setup with backoff instead of
        # pushing the user into reauth.
        raise ConfigEntryNotReady("Unable to authenticate with PostNL") from exception

    postnl_login_api = await hass.async_add_executor_job(
        PostNLLoginAPI, auth.access_token
    )

    try:
        userinfo = await hass.async_add_executor_job(postnl_login_api.userinfo)
    except (
        requests.exceptions.RequestException,
        urllib3.exceptions.MaxRetryError,
    ) as exception:
        raise ConfigEntryNotReady(
            "Unable to retrieve user information from PostNL."
        ) from exception

    if "error" in userinfo:
        raise ConfigEntryNotReady("Error in retrieving user information from PostNL.")

    coordinator = PostNLCoordinator(hass, entry)
    # runtime_data must be set before the first refresh: the coordinator reads
    # entry.runtime_data.auth inside _async_update_data.
    entry.runtime_data = PostNLData(
        auth=auth, coordinator=coordinator, userinfo=userinfo
    )

    # Fetch initial data here, before forwarding to platforms. Raising
    # ConfigEntryNotReady from a forwarded platform is too late for HA to catch
    # cleanly (it logs a warning and half-sets-up the entry); doing the first
    # refresh here lets a transient failure fail the whole entry so HA retries
    # it with backoff. It also means a single refresh instead of one per
    # platform (sensor + image previously each triggered their own).
    await coordinator.contents_store.async_load()
    await coordinator.async_config_entry_first_refresh()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_setup_services(hass, hub=False)
    async_watch_raw_usage(hass, entry, coordinator)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: PostNLConfigEntry) -> bool:
    """Unload PostNL config entry."""
    _LOGGER.debug("Unloading PostNL integration")
    if not await hass.config_entries.async_unload_platforms(
        entry, entry_platforms(entry)
    ):
        return False
    # update_contents is shared by every entry and goes with the last one;
    # track_parcel / untrack_parcel go with the last tracking hub.
    others = [
        other
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry.entry_id and other.state is ConfigEntryState.LOADED
    ]
    if not any(entry_source(other) == SOURCE_TRACKING for other in others):
        async_unload_services(hass, keep_contents=bool(others))
    return True


async def async_remove_entry(hass: HomeAssistant, entry: PostNLConfigEntry) -> None:
    """Delete the entry's contents and end an account's login."""
    await ContentsStore(hass, entry.entry_id).async_remove()
    if not any(
        other.entry_id != entry.entry_id
        for other in hass.config_entries.async_entries(DOMAIN)
    ):
        async_clear_raw_usage(hass)
    if entry_source(entry) != SOURCE_ACCOUNT:
        return
    token = entry.data.get("token") or {}
    refresh_token = token.get("refresh_token")
    # A token from the retired login means nothing to the current one.
    if not refresh_token or token.get("issuer") != TOKEN_ISSUER:
        return
    try:
        await PostNLAuth.async_revoke(async_get_clientsession(hass), refresh_token)
    except PostNLAuthError as err:
        _LOGGER.warning(
            "Could not end the PostNL login of entry %s: %s", entry.entry_id, err
        )
