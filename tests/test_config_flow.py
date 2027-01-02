"""Tests for the PostNL config flow."""

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.postnl.auth import (
    PostNLAuthError,
    PostNLConnectionError,
    PostNLConsentRequired,
    PostNLInvalidAuth,
)
from custom_components.postnl.const import (
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_INCLUDE_HISTORY,
    DOMAIN,
)

_USER_INPUT = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}
_TOKEN = {
    "access_token": "tok",
    "refresh_token": "ref",
    "expires_at": 9_999_999_999,
    "issuer": "https://login.postnl.nl/",
}
_DELIVERED_INPUT = {
    CONF_DELIVERED_FILTER_TYPE: "days",
    CONF_DELIVERED_FILTER_AMOUNT: 14,
}


async def _start_account_flow(hass):
    """Open the config flow and pick "Account" from its menu."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["account", "tracking"]
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "account"}
    )


async def test_user_flow_creates_entry(hass):
    with patch(
        "custom_components.postnl.config_flow.PostNLAuth.async_login",
        new=AsyncMock(return_value=_TOKEN),
    ):
        result = await _start_account_flow(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "account"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=_USER_INPUT
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "delivered"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=_DELIVERED_INPUT
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == _USER_INPUT[CONF_USERNAME]
    assert result["data"]["token"] == _TOKEN
    assert result["options"][CONF_DELIVERED_FILTER_TYPE] == "days"
    assert result["options"][CONF_DELIVERED_FILTER_AMOUNT] == 14
    # Polling cadence is not an option — nothing is stored for it.
    assert "refresh_interval" not in result["options"]


async def test_user_flow_invalid_auth(hass):
    with patch(
        "custom_components.postnl.config_flow.PostNLAuth.async_login",
        new=AsyncMock(side_effect=PostNLInvalidAuth("invalidCredentials")),
    ):
        result = await _start_account_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=_USER_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_user_flow_login_failed_is_not_reported_as_a_bad_password(hass):
    """A captcha, a rate limit or a bot challenge in front of the login page
    is not a credential problem, and must not be shown as one (#46)."""
    with patch(
        "custom_components.postnl.config_flow.PostNLAuth.async_login",
        new=AsyncMock(side_effect=PostNLAuthError("rateLimitExceeded")),
    ):
        result = await _start_account_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=_USER_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "login_failed"}


async def test_user_flow_reports_pending_consent(hass):
    with patch(
        "custom_components.postnl.config_flow.PostNLAuth.async_login",
        new=AsyncMock(side_effect=PostNLConsentRequired("authRule_consents")),
    ):
        result = await _start_account_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=_USER_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "consent_required"}


async def test_user_flow_cannot_connect(hass):
    with patch(
        "custom_components.postnl.config_flow.PostNLAuth.async_login",
        new=AsyncMock(side_effect=PostNLConnectionError("boom")),
    ):
        result = await _start_account_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=_USER_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_aborts_when_already_configured(hass):
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=_USER_INPUT[CONF_USERNAME].lower(),
        data={**_USER_INPUT, "token": _TOKEN},
    ).add_to_hass(hass)

    with patch(
        "custom_components.postnl.config_flow.PostNLAuth.async_login",
        new=AsyncMock(return_value=_TOKEN),
    ):
        result = await _start_account_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=_USER_INPUT
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_flow_updates_credentials_and_reloads(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=_USER_INPUT[CONF_USERNAME].lower(),
        data={**_USER_INPUT, "token": _TOKEN},
    )
    entry.add_to_hass(hass)

    new_token = {**_TOKEN, "access_token": "new-tok"}
    with (
        patch(
            "custom_components.postnl.config_flow.PostNLAuth.async_login",
            new=AsyncMock(return_value=new_token),
        ),
        patch(
            "homeassistant.config_entries.ConfigEntries.async_reload",
            new=AsyncMock(return_value=True),
        ) as mock_reload,
    ):
        result = await entry.start_reauth_flow(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_USERNAME: _USER_INPUT[CONF_USERNAME],
                CONF_PASSWORD: "new",
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new"
    assert entry.data["token"] == new_token
    mock_reload.assert_awaited_once_with(entry.entry_id)


async def test_reauth_flow_surfaces_invalid_auth(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=_USER_INPUT[CONF_USERNAME].lower(),
        data={**_USER_INPUT, "token": _TOKEN},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.postnl.config_flow.PostNLAuth.async_login",
        new=AsyncMock(side_effect=PostNLInvalidAuth("invalidCredentials")),
    ):
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_USERNAME: _USER_INPUT[CONF_USERNAME],
                CONF_PASSWORD: "wrong",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data[CONF_PASSWORD] == _USER_INPUT[CONF_PASSWORD]


async def test_reauth_flow_aborts_on_different_account(hass):
    """Reauthenticating with another account's credentials aborts the flow."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=_USER_INPUT[CONF_USERNAME].lower(),
        data={**_USER_INPUT, "token": _TOKEN},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.postnl.config_flow.PostNLAuth.async_login",
        new=AsyncMock(return_value=_TOKEN),
    ):
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: "other@example.com", CONF_PASSWORD: "pw"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data[CONF_USERNAME] == _USER_INPUT[CONF_USERNAME]


async def test_options_flow_updates_filter_and_history(hass):
    """Submitting the sectioned options form persists both buckets."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=_USER_INPUT[CONF_USERNAME].lower(),
        data={**_USER_INPUT, "token": _TOKEN},
        options={CONF_DELIVERED_FILTER_TYPE: "days", CONF_DELIVERED_FILTER_AMOUNT: 7},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "delivered": {
                CONF_DELIVERED_FILTER_TYPE: "parcels",
                CONF_DELIVERED_FILTER_AMOUNT: 21,
            },
            "history": {
                CONF_INCLUDE_HISTORY: True,
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DELIVERED_FILTER_TYPE] == "parcels"
    assert result["data"][CONF_DELIVERED_FILTER_AMOUNT] == 21
    assert result["data"][CONF_INCLUDE_HISTORY] is True
    # The polling section is gone; nothing is written for it.
    assert "refresh_interval" not in result["data"]


async def test_options_flow_ignores_a_legacy_refresh_interval_option(hass):
    """An entry saved while the polling dropdown still existed keeps working.

    The stale ``refresh_interval`` value stays in the stored options until the
    user next saves the form, and is simply never read; submitting the form
    drops it without the flow tripping over it.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=_USER_INPUT[CONF_USERNAME].lower(),
        data={**_USER_INPUT, "token": _TOKEN},
        options={
            CONF_DELIVERED_FILTER_TYPE: "days",
            CONF_DELIVERED_FILTER_AMOUNT: 7,
            CONF_INCLUDE_HISTORY: False,
            "refresh_interval": 30,
        },
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "delivered": {
                CONF_DELIVERED_FILTER_TYPE: "days",
                CONF_DELIVERED_FILTER_AMOUNT: 7,
            },
            "history": {CONF_INCLUDE_HISTORY: False},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "refresh_interval" not in result["data"]


async def test_options_flow_reloads_with_the_new_options(hass):
    """The reload starts after the options are saved, not before."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=_USER_INPUT[CONF_USERNAME].lower(),
        data={**_USER_INPUT, "token": _TOKEN},
        options={CONF_DELIVERED_FILTER_TYPE: "days", CONF_DELIVERED_FILTER_AMOUNT: 7},
    )
    entry.add_to_hass(hass)
    seen = []
    real_schedule = hass.config_entries.async_schedule_reload

    def record(entry_id):
        seen.append(dict(entry.options))
        return real_schedule(entry_id)

    with (
        patch(
            "custom_components.postnl.AsyncConfigEntryAuth.check_and_refresh_token",
            new=AsyncMock(return_value="tok"),
        ),
        patch(
            "custom_components.postnl.PostNLLoginAPI.userinfo",
            new=MagicMock(return_value={"account_id": "abc-123"}),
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
        patch.object(hass.config_entries, "async_schedule_reload", side_effect=record),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "delivered": {
                    CONF_DELIVERED_FILTER_TYPE: "parcels",
                    CONF_DELIVERED_FILTER_AMOUNT: 21,
                },
                "history": {CONF_INCLUDE_HISTORY: True},
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert seen == [
        {
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 21,
            CONF_INCLUDE_HISTORY: True,
        }
    ]
    assert entry.state is ConfigEntryState.LOADED


_WITH_SPACE = {**_USER_INPUT, CONF_USERNAME: f" {_USER_INPUT[CONF_USERNAME]} "}


async def _submit_account(hass, user_input):
    with patch(
        "custom_components.postnl.config_flow.PostNLAuth.async_login",
        new=AsyncMock(return_value=_TOKEN),
    ):
        result = await _start_account_flow(hass)
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=user_input
        )


async def test_user_flow_strips_the_email_address(hass):
    result = await _submit_account(hass, _WITH_SPACE)
    assert result["step_id"] == "delivered"
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert flow["context"]["unique_id"] == _USER_INPUT[CONF_USERNAME].lower()


@pytest.mark.parametrize("stored_space", ["", " "])
@pytest.mark.parametrize("user_input", [_USER_INPUT, _WITH_SPACE])
async def test_a_space_does_not_make_it_another_account(hass, stored_space, user_input):
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=_USER_INPUT[CONF_USERNAME].lower() + stored_space,
        data={**_USER_INPUT, "token": _TOKEN},
    ).add_to_hass(hass)
    result = await _submit_account(hass, user_input)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize("stored_space", ["", " "])
async def test_reauth_accepts_the_address_with_or_without_a_space(hass, stored_space):
    unique_id = _USER_INPUT[CONF_USERNAME].lower() + stored_space
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=unique_id, data={**_USER_INPUT, "token": _TOKEN}
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.postnl.config_flow.PostNLAuth.async_login",
            new=AsyncMock(return_value=_TOKEN),
        ),
        patch(
            "homeassistant.config_entries.ConfigEntries.async_reload",
            new=AsyncMock(return_value=True),
        ),
    ):
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=_WITH_SPACE
        )
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == unique_id
    assert entry.data[CONF_USERNAME] == _USER_INPUT[CONF_USERNAME]
