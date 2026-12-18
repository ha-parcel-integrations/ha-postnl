"""Unit tests for the login.postnl.nl API client."""

from unittest.mock import MagicMock

from custom_components.postnl.const import USER_AGENT
from custom_components.postnl.login_api import PostNLLoginAPI


def _client_with_response(json_data=None):
    client = PostNLLoginAPI(access_token="tok")
    response = MagicMock()
    response.json.return_value = json_data or {}
    client.client.get = MagicMock(return_value=response)
    return client, response


def test_userinfo_returns_parsed_json():
    client, _ = _client_with_response(json_data={"account_id": "abc"})
    assert client.userinfo() == {"account_id": "abc"}
    assert client.client.get.call_args[0][0] == "https://login.postnl.nl/userinfo"


def test_userinfo_keeps_only_the_fields_the_integration_reads():
    """PostNL answers with the whole profile; none of it may reach
    runtime_data, and so the diagnostics download."""
    client, _ = _client_with_response(
        json_data={
            "account_id": "abc",
            "email": "user@example.com",
            "given_name": "Jan",
            "family_name": "Jansen",
            "mobileNumber": "+31600000000",
            "dateOfbirth": "1980-01-01",
            "sub": "auth0|123",
            "a_field_postnl_adds_later": "x",
        }
    )
    assert client.userinfo() == {"account_id": "abc", "email": "user@example.com"}


def test_userinfo_keeps_an_error_for_setup_to_see():
    client, _ = _client_with_response(
        json_data={"error": "invalid_token", "error_description": "expired"}
    )
    assert client.userinfo() == {"error": "invalid_token"}


def test_userinfo_sends_a_timeout():
    """Without one a silent login server blocks setup forever (#50)."""
    client, _ = _client_with_response()
    client.userinfo()
    assert client.client.get.call_args.kwargs["timeout"] == (10, 30)


def test_session_sends_the_browser_user_agent():
    """A default python-requests agent is what the login host stalls on (#50)."""
    client, _ = _client_with_response()
    assert client.client.headers["User-Agent"] == USER_AGENT
    assert client.client.headers["Accept"] == "application/json"
    assert client.client.headers["Authorization"] == "Bearer tok"
