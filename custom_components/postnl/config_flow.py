# SPDX-License-Identifier: Apache-2.0
# Derived from https://github.com/arjenbos/ha-postnl, Copyright (c) 2023 Arjen Bos; modified.
"""Config flow for the postnl integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
import re
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector
import voluptuous as vol

from .auth import (
    PostNLAuth,
    PostNLAuthError,
    PostNLConnectionError,
    PostNLConsentRequired,
    PostNLInvalidAuth,
)
from .const import (
    CONF_COUNTRY,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_INCLUDE_HISTORY,
    CONF_PARCELS,
    CONF_POSTAL_CODE,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    COUNTRIES,
    DEFAULT_COUNTRY,
    DEFAULT_DELIVERED_FILTER_AMOUNT,
    DEFAULT_DELIVERED_FILTER_TYPE,
    DEFAULT_INCLUDE_HISTORY,
    DOMAIN,
    POSTAL_CODE_PATTERNS,
    SOURCE_ACCOUNT,
    SOURCE_TRACKING,
)
from .tracking_api import (
    PostNLTrackingAPI,
    PostNLTrackingError,
    normalize_barcode,
    normalize_postal_code,
)

_LOGGER = logging.getLogger(__name__)

_PASSWORD_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
    }
)

_FILTER_TYPE_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=["days", "parcels"],
        translation_key=CONF_DELIVERED_FILTER_TYPE,
        mode=selector.SelectSelectorMode.LIST,
    )
)

_FILTER_AMOUNT_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=1,
        max=365,
        step=1,
        mode=selector.NumberSelectorMode.BOX,
    )
)

_DELIVERED_SCHEMA = vol.Schema(
    {
        vol.Required(
            CONF_DELIVERED_FILTER_TYPE, default=DEFAULT_DELIVERED_FILTER_TYPE
        ): _FILTER_TYPE_SELECTOR,
        vol.Required(
            CONF_DELIVERED_FILTER_AMOUNT, default=DEFAULT_DELIVERED_FILTER_AMOUNT
        ): _FILTER_AMOUNT_SELECTOR,
    }
)


_TRACKING_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_POSTAL_CODE): selector.TextSelector(),
        # Lower-case option values: selector translation keys must be.
        vol.Required(
            CONF_COUNTRY, default=DEFAULT_COUNTRY.lower()
        ): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[country.lower() for country in COUNTRIES],
                translation_key=CONF_COUNTRY,
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        ),
    }
)


def valid_postal_code(country: str, postal_code: str) -> bool:
    """Whether the normalised postcode fits PostNL's own pattern for the country."""
    pattern = POSTAL_CODE_PATTERNS.get(country)
    if pattern is None:
        return bool(postal_code)
    return re.fullmatch(pattern, postal_code) is not None


def is_hub(entry: ConfigEntry) -> bool:
    """Whether the entry is a tracking hub (an entry without a source is an account)."""
    return entry.data.get(CONF_SOURCE) == SOURCE_TRACKING


class PostNLConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for the postnl integration."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._username: str = ""
        self._password: str = ""
        self._token: dict | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> PostNLOptionsFlowHandler | PostNLHubOptionsFlowHandler:
        """Return the options flow handler for the kind of entry."""
        if is_hub(config_entry):
            return PostNLHubOptionsFlowHandler()
        return PostNLOptionsFlowHandler()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the two kinds of entry: a PostNL account, or tracking codes."""
        return self.async_show_menu(
            step_id="user", menu_options=[SOURCE_ACCOUNT, SOURCE_TRACKING]
        )

    async def async_step_tracking(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create a tracking hub for one delivery address.

        PostNL's public Track & Trace looks a code up by barcode, destination
        country and postcode, so the address is the hub: one hub per postcode.
        Codes are added later, through
        ``postnl.track_parcel``, the parcel card or the options.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            country = str(user_input[CONF_COUNTRY]).upper()
            postal_code = normalize_postal_code(user_input[CONF_POSTAL_CODE])
            if not valid_postal_code(country, postal_code):
                errors[CONF_POSTAL_CODE] = "invalid_postal_code"
            else:
                await self.async_set_unique_id(f"tracking_{country}_{postal_code}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"PostNL ({postal_code})",
                    data={CONF_SOURCE: SOURCE_TRACKING},
                    options={
                        CONF_COUNTRY: country,
                        CONF_POSTAL_CODE: postal_code,
                        CONF_PARCELS: [],
                        CONF_DELIVERED_FILTER_TYPE: DEFAULT_DELIVERED_FILTER_TYPE,
                        CONF_DELIVERED_FILTER_AMOUNT: DEFAULT_DELIVERED_FILTER_AMOUNT,
                        CONF_INCLUDE_HISTORY: DEFAULT_INCLUDE_HISTORY,
                    },
                )

        return self.async_show_form(
            step_id=SOURCE_TRACKING,
            data_schema=self.add_suggested_values_to_schema(
                _TRACKING_SCHEMA, user_input or {}
            ),
            errors=errors,
        )

    async def async_step_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Log in to a PostNL account (the original flow, unchanged)."""
        errors: dict[str, str] = {}

        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            token, errors = await self._do_login(user_input)
            if not errors:
                await self.async_set_unique_id(self._existing_unique_id(username))
                self._abort_if_unique_id_configured()
                self._username = username
                self._password = user_input[CONF_PASSWORD]
                self._token = token
                return await self.async_step_delivered()

        return self.async_show_form(
            step_id=SOURCE_ACCOUNT,
            data_schema=_USER_SCHEMA,
            errors=errors,
        )

    async def async_step_delivered(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the delivered-parcels filter form."""
        if user_input is not None:
            return self.async_create_entry(
                title=self._username,
                data={
                    CONF_USERNAME: self._username,
                    CONF_PASSWORD: self._password,
                    "token": self._token,
                },
                options={
                    CONF_DELIVERED_FILTER_TYPE: user_input[CONF_DELIVERED_FILTER_TYPE],
                    CONF_DELIVERED_FILTER_AMOUNT: int(
                        user_input[CONF_DELIVERED_FILTER_AMOUNT]
                    ),
                },
            )

        return self.async_show_form(
            step_id="delivered",
            data_schema=_DELIVERED_SCHEMA,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication on an auth error."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the reauth confirmation step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            token, errors = await self._do_login(user_input)
            if not errors:
                # Guard against re-authenticating with a *different* PostNL
                # account — the entry (and all its entities) belong to the
                # original account's unique_id.
                await self.async_set_unique_id(self._existing_unique_id(username))
                self._abort_if_unique_id_mismatch()
                reauth_entry = self._get_reauth_entry()
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data={
                        **reauth_entry.data,
                        CONF_USERNAME: username,
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                        "token": token,
                    },
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_USER_SCHEMA,
            errors=errors,
        )

    def _existing_unique_id(self, username: str) -> str:
        """Return the unique id of an address, as an existing entry stores it.

        Entries made before the address was stripped can still hold a space.
        """
        unique_id = username.lower()
        for entry in self._async_current_entries():
            if entry.unique_id and entry.unique_id.strip() == unique_id:
                return entry.unique_id
        return unique_id

    async def _do_login(self, user_input: dict) -> tuple[dict | None, dict[str, str]]:
        try:
            token = await PostNLAuth(
                user_input[CONF_USERNAME],
                user_input[CONF_PASSWORD],
            ).async_login()
        except PostNLInvalidAuth as err:
            _LOGGER.debug("PostNL rejected the credentials: %s", err)
            return None, {"base": "invalid_auth"}
        except PostNLConsentRequired as err:
            _LOGGER.debug("PostNL login held for consent: %s", err)
            return None, {"base": "consent_required"}
        except PostNLConnectionError as err:
            _LOGGER.debug("PostNL connection error: %s", err)
            return None, {"base": "cannot_connect"}
        except PostNLAuthError as err:
            # Not a credential rejection: a captcha, a rate limit, a bot
            # challenge in front of the login page, a changed login page. Saying
            # "invalid email or password" here sent a user with correct
            # credentials chasing the wrong thing (#46).
            _LOGGER.debug("PostNL login failed: %s", err)
            return None, {"base": "login_failed"}
        return token, {}


class PostNLOptionsFlowHandler(OptionsFlowWithReload):
    """Handle PostNL options — delivered-parcels filter plus status history.

    The form is rendered with collapsible sections (``delivered`` and
    ``history``) so the unrelated knobs don't compete for attention. HA
    returns the user input nested by section name; we flatten it before
    storing on the config entry so the coordinator can keep reading the
    flat keys directly. Polling cadence is not configurable — the
    coordinator drives it from what the tracked parcels are doing.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            delivered = user_input.get("delivered", {})
            history = user_input.get("history", {})
            # OptionsFlowWithReload reloads once the new options are saved; a
            # reload scheduled here would start before that, on the old ones.
            return self.async_create_entry(
                title="",
                data={
                    CONF_DELIVERED_FILTER_TYPE: delivered[CONF_DELIVERED_FILTER_TYPE],
                    CONF_DELIVERED_FILTER_AMOUNT: int(
                        delivered[CONF_DELIVERED_FILTER_AMOUNT]
                    ),
                    CONF_INCLUDE_HISTORY: bool(history[CONF_INCLUDE_HISTORY]),
                },
            )

        current = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required("delivered"): section(
                        vol.Schema(
                            {
                                vol.Required(
                                    CONF_DELIVERED_FILTER_TYPE,
                                    default=current.get(
                                        CONF_DELIVERED_FILTER_TYPE,
                                        DEFAULT_DELIVERED_FILTER_TYPE,
                                    ),
                                ): _FILTER_TYPE_SELECTOR,
                                vol.Required(
                                    CONF_DELIVERED_FILTER_AMOUNT,
                                    default=current.get(
                                        CONF_DELIVERED_FILTER_AMOUNT,
                                        DEFAULT_DELIVERED_FILTER_AMOUNT,
                                    ),
                                ): _FILTER_AMOUNT_SELECTOR,
                            }
                        ),
                        {"collapsed": False},
                    ),
                    vol.Required("history"): section(
                        vol.Schema(
                            {
                                vol.Required(
                                    CONF_INCLUDE_HISTORY,
                                    default=current.get(
                                        CONF_INCLUDE_HISTORY,
                                        DEFAULT_INCLUDE_HISTORY,
                                    ),
                                ): selector.BooleanSelector(),
                            }
                        ),
                        {"collapsed": True},
                    ),
                }
            ),
        )


class PostNLHubOptionsFlowHandler(OptionsFlow):
    """Manage a tracking hub: its codes, and the delivered/history settings.

    A plain ``OptionsFlow``: the hub's update listener applies the change with
    a refresh, no reload (``track_parcel`` writes the same options).
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the code list separately from the settings."""
        return self.async_show_menu(
            step_id="init", menu_options=["parcels", "settings"]
        )

    async def async_step_parcels(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the full list of tracked codes; new ones are checked with PostNL."""
        options = self.config_entry.options
        current = [
            normalize_barcode(p.get(CONF_TRACKING_CODE))
            for p in options.get(CONF_PARCELS, [])
        ]
        errors: dict[str, str] = {}
        placeholders = {"tracking_code": ""}
        if user_input is not None:
            codes = list(
                dict.fromkeys(
                    code
                    for value in user_input.get("tracking_codes") or []
                    if (code := normalize_barcode(value))
                )
            )
            new_codes = [code for code in codes if code not in current]
            error, bad_code = await self._async_check_codes(new_codes)
            if error is None:
                # A removed code takes its contents with it, as with
                # untrack_parcel.
                entry = self.config_entry
                if entry.state is ConfigEntryState.LOADED:
                    store = entry.runtime_data.coordinator.contents_store
                    for code in current:
                        if code not in codes:
                            store.async_set(code, None)
                return self.async_create_entry(
                    title="",
                    data={
                        **entry.options,
                        CONF_PARCELS: [{CONF_TRACKING_CODE: code} for code in codes],
                    },
                )
            errors["base"] = error
            placeholders["tracking_code"] = bad_code
            current = codes

        schema = vol.Schema(
            {
                vol.Optional("tracking_codes"): selector.TextSelector(
                    selector.TextSelectorConfig(multiple=True)
                )
            }
        )
        return self.async_show_form(
            step_id="parcels",
            data_schema=self.add_suggested_values_to_schema(
                schema, {"tracking_codes": current}
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def _async_check_codes(self, codes: list[str]) -> tuple[str | None, str]:
        """Look every new code up for the hub's address; return the first error."""
        if not codes:
            return None, ""
        options = self.config_entry.options
        country = options.get(CONF_COUNTRY, DEFAULT_COUNTRY)
        postal_code = options.get(CONF_POSTAL_CODE, "")
        api = await self.hass.async_add_executor_job(PostNLTrackingAPI)
        try:
            for code in codes:
                try:
                    colli = await self.hass.async_add_executor_job(
                        api.colli, code, country, postal_code
                    )
                except PostNLTrackingError:
                    return "cannot_connect", code
                if colli is None:
                    return "tracking_code_not_found", code
        finally:
            api.close()
        return None, ""

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the delivered-parcels filter and the history option."""
        options = self.config_entry.options
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={
                    **options,
                    CONF_DELIVERED_FILTER_TYPE: user_input[CONF_DELIVERED_FILTER_TYPE],
                    CONF_DELIVERED_FILTER_AMOUNT: int(
                        user_input[CONF_DELIVERED_FILTER_AMOUNT]
                    ),
                    CONF_INCLUDE_HISTORY: bool(user_input[CONF_INCLUDE_HISTORY]),
                },
            )

        return self.async_show_form(
            step_id="settings",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_DELIVERED_FILTER_TYPE,
                        default=options.get(
                            CONF_DELIVERED_FILTER_TYPE, DEFAULT_DELIVERED_FILTER_TYPE
                        ),
                    ): _FILTER_TYPE_SELECTOR,
                    vol.Required(
                        CONF_DELIVERED_FILTER_AMOUNT,
                        default=options.get(
                            CONF_DELIVERED_FILTER_AMOUNT,
                            DEFAULT_DELIVERED_FILTER_AMOUNT,
                        ),
                    ): _FILTER_AMOUNT_SELECTOR,
                    vol.Required(
                        CONF_INCLUDE_HISTORY,
                        default=options.get(
                            CONF_INCLUDE_HISTORY, DEFAULT_INCLUDE_HISTORY
                        ),
                    ): selector.BooleanSelector(),
                }
            ),
        )
