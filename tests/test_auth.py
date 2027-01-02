"""Tests for the PostNL auth module.

Covers the orchestration helper ``AsyncConfigEntryAuth`` plus the
small static helpers on ``PostNLAuth``. The PKCE login flow itself is
covered by tests that drive a mocked aiohttp session through every step.
"""

from __future__ import annotations

import base64
from contextlib import asynccontextmanager
import hashlib
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest

from custom_components.postnl import auth as auth_module
from custom_components.postnl.auth import (
    TOKEN_ISSUER,
    AsyncConfigEntryAuth,
    PostNLAuth,
    PostNLAuthError,
    PostNLConnectionError,
    PostNLConsentRequired,
    PostNLInvalidAuth,
)

# ---------------------------------------------------------------------------
# Static helpers
# ---------------------------------------------------------------------------


def test_pkce_pair_challenge_matches_verifier():
    verifier, challenge = PostNLAuth._pkce_pair()
    assert verifier and challenge
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    assert challenge == expected


def test_pkce_pair_returns_new_values_each_time():
    a = PostNLAuth._pkce_pair()
    b = PostNLAuth._pkce_pair()
    assert a != b


# ---------------------------------------------------------------------------
# _token_request / async_refresh_token
# ---------------------------------------------------------------------------


def _aiohttp_session(*responses):
    """Build a fake aiohttp session whose `.get`/`.post` yield responses in order."""
    queue = list(responses)

    @asynccontextmanager
    async def _ctx(*_args, **_kwargs):
        yield queue.pop(0)

    session = MagicMock()
    session.get = MagicMock(side_effect=_ctx)
    session.post = MagicMock(side_effect=_ctx)
    return session


def _response(*, json_data=None, text="", headers=None, status=200):
    resp = MagicMock()
    resp.json = AsyncMock(return_value=json_data or {})
    resp.text = AsyncMock(return_value=text)
    resp.read = AsyncMock(return_value=b"")
    resp.headers = headers or {}
    resp.status = status
    resp.url = "https://login.postnl.nl/u/login?state=abc"
    return resp


@pytest.mark.asyncio
async def test_token_request_returns_normalised_dict():
    session = _aiohttp_session(
        _response(
            json_data={
                "access_token": "newat",
                "refresh_token": "newrt",
                "expires_in": 1800,
                "token_type": "Bearer",
            }
        )
    )
    before = time.time()
    token = await PostNLAuth._token_request(session, {"grant_type": "refresh_token"})
    after = time.time()

    assert token["access_token"] == "newat"
    assert token["refresh_token"] == "newrt"
    assert token["expires_in"] == 1800
    assert before + 1800 <= token["expires_at"] <= after + 1800
    assert token["token_type"] == "Bearer"
    assert token["issuer"] == TOKEN_ISSUER


@pytest.mark.asyncio
async def test_token_request_raises_with_error_description():
    session = _aiohttp_session(
        _response(
            json_data={
                "error": "invalid_grant",
                "error_description": "Refresh token expired",
            }
        )
    )
    with pytest.raises(PostNLAuthError, match="Refresh token expired"):
        await PostNLAuth._token_request(session, {})


@pytest.mark.asyncio
async def test_token_request_raises_with_error_when_no_description():
    session = _aiohttp_session(_response(json_data={"error": "invalid_grant"}))
    with pytest.raises(PostNLAuthError, match="invalid_grant"):
        await PostNLAuth._token_request(session, {})


@pytest.mark.asyncio
async def test_token_request_raises_with_unknown_when_no_error_info():
    session = _aiohttp_session(_response(json_data={}))
    with pytest.raises(PostNLAuthError, match="unknown"):
        await PostNLAuth._token_request(session, {})


@pytest.mark.asyncio
async def test_token_request_defaults_expires_in_when_missing():
    session = _aiohttp_session(_response(json_data={"access_token": "x"}))
    token = await PostNLAuth._token_request(session, {})
    assert token["expires_in"] == 3600
    assert token["refresh_token"] is None


@pytest.mark.asyncio
async def test_async_refresh_token_delegates_to_token_request():
    with patch(
        "custom_components.postnl.auth.PostNLAuth._token_request",
        new=AsyncMock(return_value={"access_token": "from_refresh"}),
    ) as mock_call:
        result = await PostNLAuth.async_refresh_token("oldrt")

    assert result == {"access_token": "from_refresh"}
    # The data dict passed in must include grant_type=refresh_token + the rt.
    payload = mock_call.call_args[0][1]
    assert payload["grant_type"] == "refresh_token"
    assert payload["refresh_token"] == "oldrt"


# ---------------------------------------------------------------------------
# AsyncConfigEntryAuth
# ---------------------------------------------------------------------------


def _entry(
    token: dict | None,
    *,
    username: str | None = "user@example.com",
    password: str | None = "secret",  # noqa: S107 - test value
    current: bool = True,
) -> MagicMock:
    entry = MagicMock()
    if token is not None and current:
        token = {"issuer": TOKEN_ISSUER, **token}
    data: dict = {"token": token} if token is not None else {}
    if username:
        data["username"] = username
    if password:
        data["password"] = password
    entry.data = data
    return entry


def _hass() -> MagicMock:
    hass = MagicMock()
    hass.config_entries = MagicMock()
    hass.config_entries.async_update_entry = MagicMock()
    return hass


@pytest.mark.asyncio
async def test_check_and_refresh_token_raises_when_no_token():
    auth = AsyncConfigEntryAuth(_hass(), _entry(None))
    with pytest.raises(ConfigEntryAuthFailed):
        await auth.check_and_refresh_token()


@pytest.mark.asyncio
async def test_check_and_refresh_token_raises_when_token_lacks_access_token():
    auth = AsyncConfigEntryAuth(_hass(), _entry({"refresh_token": "x"}))
    with pytest.raises(ConfigEntryAuthFailed):
        await auth.check_and_refresh_token()


@pytest.mark.asyncio
async def test_check_and_refresh_token_returns_current_when_still_valid():
    far_future = time.time() + 3600
    entry = _entry(
        {"access_token": "current", "expires_at": far_future, "refresh_token": "rt"}
    )
    auth = AsyncConfigEntryAuth(_hass(), entry)
    assert await auth.check_and_refresh_token() == "current"


@pytest.mark.asyncio
async def test_check_and_refresh_token_uses_refresh_when_expired():
    new_token = {
        "access_token": "rotated",
        "refresh_token": "newrt",
        "expires_at": time.time() + 1800,
    }
    entry = _entry(
        {"access_token": "old", "expires_at": time.time() - 60, "refresh_token": "rt"}
    )
    hass = _hass()
    auth = AsyncConfigEntryAuth(hass, entry)

    with patch(
        "custom_components.postnl.auth.PostNLAuth.async_refresh_token",
        new=AsyncMock(return_value=new_token),
    ) as mock_refresh:
        result = await auth.check_and_refresh_token()

    assert result == "rotated"
    mock_refresh.assert_awaited_once_with("rt")
    hass.config_entries.async_update_entry.assert_called_once()
    updated_data = hass.config_entries.async_update_entry.call_args.kwargs["data"]
    assert updated_data["token"] == new_token


@pytest.mark.asyncio
async def test_check_and_refresh_token_falls_back_to_login_when_refresh_fails():
    new_token = {"access_token": "fresh"}
    entry = _entry({"access_token": "old", "expires_at": 0, "refresh_token": "rt"})
    hass = _hass()
    auth = AsyncConfigEntryAuth(hass, entry)

    with (
        patch(
            "custom_components.postnl.auth.PostNLAuth.async_refresh_token",
            new=AsyncMock(side_effect=PostNLAuthError("expired")),
        ),
        patch(
            "custom_components.postnl.auth.PostNLAuth.async_login",
            new=AsyncMock(return_value=new_token),
        ),
    ):
        result = await auth.check_and_refresh_token()

    assert result == "fresh"


@pytest.mark.asyncio
async def test_check_and_refresh_token_skips_refresh_when_no_refresh_token_present():
    new_token = {"access_token": "fresh"}
    entry = _entry({"access_token": "old", "expires_at": 0})
    hass = _hass()
    auth = AsyncConfigEntryAuth(hass, entry)

    with patch(
        "custom_components.postnl.auth.PostNLAuth.async_login",
        new=AsyncMock(return_value=new_token),
    ) as mock_login:
        result = await auth.check_and_refresh_token()

    assert result == "fresh"
    mock_login.assert_awaited_once()


@pytest.mark.asyncio
async def test_check_and_refresh_token_reauths_when_credentials_invalid():
    """A definitive credential rejection during re-login → reauth."""
    entry = _entry({"access_token": "old", "expires_at": 0, "refresh_token": "rt"})
    auth = AsyncConfigEntryAuth(_hass(), entry)

    with (
        patch(
            "custom_components.postnl.auth.PostNLAuth.async_refresh_token",
            new=AsyncMock(side_effect=PostNLAuthError("expired")),
        ),
        patch(
            "custom_components.postnl.auth.PostNLAuth.async_login",
            new=AsyncMock(side_effect=PostNLInvalidAuth("check your credentials")),
        ),
        pytest.raises(ConfigEntryAuthFailed),
    ):
        await auth.check_and_refresh_token()


@pytest.mark.asyncio
async def test_check_and_refresh_token_retries_when_login_transiently_fails():
    """A transient re-login hiccup must NOT log the user out — it should
    surface as a generic (retryable) error, not ConfigEntryAuthFailed."""
    entry = _entry({"access_token": "old", "expires_at": 0, "refresh_token": "rt"})
    auth = AsyncConfigEntryAuth(_hass(), entry)

    with (
        patch(
            "custom_components.postnl.auth.PostNLAuth.async_refresh_token",
            new=AsyncMock(side_effect=PostNLAuthError("expired")),
        ),
        patch(
            "custom_components.postnl.auth.PostNLAuth.async_login",
            new=AsyncMock(side_effect=PostNLAuthError("recaptcha challenge")),
        ),
        pytest.raises(HomeAssistantError) as excinfo,
    ):
        await auth.check_and_refresh_token()

    assert not isinstance(excinfo.value, ConfigEntryAuthFailed)


@pytest.mark.asyncio
async def test_check_and_refresh_token_preserves_refresh_token_when_response_omits_it():
    """PostNL sometimes refreshes without returning a new refresh token; the
    existing one must be kept so the next cycle can still refresh."""
    new_token = {
        "access_token": "rotated",
        "refresh_token": None,
        "expires_at": time.time() + 1800,
    }
    entry = _entry({"access_token": "old", "expires_at": 0, "refresh_token": "keepme"})
    hass = _hass()
    auth = AsyncConfigEntryAuth(hass, entry)

    with patch(
        "custom_components.postnl.auth.PostNLAuth.async_refresh_token",
        new=AsyncMock(return_value=new_token),
    ):
        result = await auth.check_and_refresh_token()

    assert result == "rotated"
    updated = hass.config_entries.async_update_entry.call_args.kwargs["data"]
    assert updated["token"]["refresh_token"] == "keepme"


@pytest.mark.asyncio
async def test_check_and_refresh_token_returns_early_when_another_caller_refreshed():
    """If a concurrent caller refreshes while we wait for the lock, the
    re-check inside the lock returns the fresh token without refreshing again."""
    expired = {"access_token": "old", "expires_at": 0, "refresh_token": "rt"}
    refreshed = {
        "access_token": "by-other",
        "expires_at": time.time() + 3600,
        "refresh_token": "rt",
        "issuer": TOKEN_ISSUER,
    }
    entry = MagicMock()
    # First read (outer check) sees the expired token; the read inside the lock
    # sees the token a concurrent caller already refreshed.
    entry.data = MagicMock()
    entry.data.get = MagicMock(side_effect=[expired, refreshed])
    hass = _hass()
    auth = AsyncConfigEntryAuth(hass, entry)

    with patch(
        "custom_components.postnl.auth.PostNLAuth.async_refresh_token", new=AsyncMock()
    ) as mock_refresh:
        result = await auth.check_and_refresh_token()

    assert result == "by-other"
    mock_refresh.assert_not_awaited()
    hass.config_entries.async_update_entry.assert_not_called()


_LOGIN_URL = "https://login.postnl.nl/u/login?state=PAGESTATE"
_LOGIN_PAGE = (
    '<form method="POST"><input type="hidden" name="state" value="PAGESTATE">'
    '<input name="username"><input name="password"></form>'
)


def _login_page(text=_LOGIN_PAGE, status=200):
    resp = _response(text=text, status=status)
    resp.url = _LOGIN_URL
    return resp


def _rejected(*codes, status=400):
    """The login page as PostNL re-renders it after a refused sign-in."""
    fields = "".join(f'<span data-error-code="{code}"></span>' for code in codes)
    return _response(text=_LOGIN_PAGE + fields, status=status)


async def _run_failing_login(*responses, username="user"):
    """Drive async_login through the given responses, expecting it to fail.

    The session and the raised error come back so a test can assert on both
    the classification and what was sent.
    """
    session = _aiohttp_session(*responses)

    with (
        patch(
            "custom_components.postnl.auth.aiohttp.ClientSession",
            return_value=_AsyncContext(session),
        ),
        patch.object(PostNLAuth, "_pkce_pair", return_value=("v", "c")),
        pytest.raises(PostNLAuthError) as excinfo,
    ):
        await PostNLAuth(username, "pw").async_login()

    return session, excinfo.value


@pytest.mark.asyncio
async def test_login_raises_invalid_auth_when_postnl_rejects_the_credentials():
    """The page's own credential error code is the only thing that means the
    password is wrong, so only it may trigger reauth."""
    _session, err = await _run_failing_login(
        _login_page(), _rejected("wrong-email-credentials", "wrong-email-credentials")
    )

    assert isinstance(err, PostNLInvalidAuth)
    assert "wrong-email-credentials" in str(err)


@pytest.mark.asyncio
async def test_login_strips_spaces_around_the_email_address():
    """Autofill's trailing space made PostNL reject valid credentials (#46)."""
    session, _err = await _run_failing_login(
        _login_page(),
        _rejected("wrong-email-credentials"),
        username=" user@example.com \n",
    )

    submitted = session.post.call_args.kwargs["data"]
    assert submitted["username"] == "user@example.com"
    assert submitted["state"] == "PAGESTATE"


@pytest.mark.asyncio
async def test_login_keeps_a_non_credential_rejection_retryable():
    """Too many attempts is not a credential problem: it must stay a
    retryable PostNLAuthError, never PostNLInvalidAuth."""
    _session, err = await _run_failing_login(
        _login_page(), _rejected("too-many-attempts", status=429)
    )

    assert not isinstance(err, PostNLInvalidAuth)
    assert "too-many-attempts" in str(err)
    assert "HTTP 429" in str(err)


@pytest.mark.asyncio
async def test_login_keeps_a_mixed_rejection_retryable():
    """A credential code next to one we do not know is not a clean verdict."""
    _session, err = await _run_failing_login(
        _login_page(), _rejected("wrong-email-credentials", "invalid-captcha")
    )

    assert not isinstance(err, PostNLInvalidAuth)


@pytest.mark.asyncio
async def test_login_keeps_a_rejection_without_an_error_code_retryable():
    _session, err = await _run_failing_login(
        _login_page(), _response(text="<html>oops</html>", status=500)
    )

    assert not isinstance(err, PostNLInvalidAuth)
    assert "no error code on the page" in str(err)


@pytest.mark.asyncio
async def test_login_does_not_submit_when_the_page_asks_for_a_captcha():
    """A captcha cannot be answered from here; the password is not sent."""
    session, err = await _run_failing_login(
        _login_page(_LOGIN_PAGE + '<input type="text" name="captcha">')
    )

    assert not isinstance(err, PostNLInvalidAuth)
    assert "captcha" in str(err)
    session.post.assert_not_called()


@pytest.mark.asyncio
async def test_login_reports_the_consent_screen_on_its_own():
    """PostNL holding the sign-in for new terms is the user's to clear, and
    is not a rejection of the credentials (#51)."""
    _session, err = await _run_failing_login(
        _login_page(),
        _response(headers={"Location": "/authorize/resume?state=x"}, status=302),
        _response(headers={"Location": "/u/consent?state=y"}, status=302),
    )

    assert isinstance(err, PostNLConsentRequired)
    assert not isinstance(err, PostNLInvalidAuth)


@pytest.mark.asyncio
async def test_login_names_the_screen_it_stopped_at():
    """An extra screen we cannot answer is reported by its path."""
    _session, err = await _run_failing_login(
        _login_page(),
        _response(headers={"Location": "/u/mfa-otp-challenge?state=x"}, status=302),
        _response(text="<html>code?</html>"),
    )

    assert not isinstance(err, (PostNLInvalidAuth, PostNLConsentRequired))
    assert "/u/mfa-otp-challenge" in str(err)


@pytest.mark.asyncio
async def test_login_warns_once_about_an_unrecognised_error_code():
    """An answer we have never seen must reach the default log level with the
    issue link — at DEBUG nobody could report it (#46) — and only once."""
    with (
        patch.object(auth_module, "_LOGGED_UNKNOWN_ERROR_CODES", set()),
        patch.object(auth_module, "_LOGGER") as logger,
    ):
        for _ in range(2):
            await _run_failing_login(
                _login_page(),
                _rejected("wrong-email-credentials", "never-seen", status=400),
            )

    logger.warning.assert_called_once()
    logged = logger.warning.call_args.args
    assert "issues/new" in logged[1]
    assert logged[2:] == ("never-seen", 400)


@pytest.mark.asyncio
async def test_login_does_not_warn_about_a_credential_rejection():
    with (
        patch.object(auth_module, "_LOGGED_UNKNOWN_ERROR_CODES", set()),
        patch.object(auth_module, "_LOGGER") as logger,
    ):
        await _run_failing_login(_login_page(), _rejected("wrong-email-credentials"))

    logger.warning.assert_not_called()


@pytest.mark.asyncio
async def test_login_warns_once_about_an_unexpected_screen():
    with (
        patch.object(auth_module, "_LOGGED_UNKNOWN_SCREENS", set()),
        patch.object(auth_module, "_LOGGER") as logger,
    ):
        for _ in range(2):
            await _run_failing_login(
                _login_page(),
                _response(
                    headers={"Location": "/u/mfa-otp-challenge?state=secret"},
                    status=302,
                ),
                _response(text="<html>code?</html>"),
            )

    logger.warning.assert_called_once()
    logged = logger.warning.call_args.args
    assert "issues/new" in logged[1]
    # The path only: the query carries the session's state.
    assert logged[2:] == ("/u/mfa-otp-challenge",)


@pytest.mark.asyncio
async def test_login_gives_up_on_a_redirect_loop():
    loop = [
        _response(headers={"Location": "/authorize/resume?state=x"}, status=302)
        for _ in range(12)
    ]
    session, err = await _run_failing_login(_login_page(), *loop)

    assert "kept redirecting" in str(err)
    assert session.get.call_count == 1 + 8


@pytest.mark.asyncio
async def test_login_reports_an_error_on_the_callback():
    _session, err = await _run_failing_login(
        _login_page(),
        _response(
            headers={
                "Location": "https://www.postnl.nl/signin?error=access_denied"
                "&error_description=Account+blocked"
            },
            status=302,
        ),
    )

    assert not isinstance(err, PostNLInvalidAuth)
    assert "Account blocked" in str(err)


@pytest.mark.asyncio
async def test_login_rejects_a_state_mismatch():
    _session, err = await _run_failing_login(
        _login_page(),
        _response(
            headers={"Location": "https://www.postnl.nl/signin?code=C&state=other"},
            status=302,
        ),
    )

    assert "state mismatch" in str(err)


@pytest.mark.asyncio
async def test_login_reports_the_http_status_when_the_login_form_is_missing():
    """No form on the page, so this was not the login page — the status is
    the only clue the user can report back."""
    session, err = await _run_failing_login(
        _login_page("<html>Access Denied</html>", status=403)
    )

    assert "HTTP 403" in str(err)
    session.post.assert_not_called()


@pytest.mark.asyncio
async def test_check_and_refresh_token_replaces_a_token_from_the_retired_login():
    """An entry set up before PostNL moved its login holds a token the new
    endpoints do not know, however long it claims to live. It is neither
    used nor refreshed: the stored credentials sign in again."""
    new_token = {"access_token": "fresh", "issuer": TOKEN_ISSUER}
    entry = _entry(
        {
            "access_token": "old",
            "expires_at": time.time() + 3600,
            "refresh_token": "oldrt",
        },
        current=False,
    )
    hass = _hass()
    auth = AsyncConfigEntryAuth(hass, entry)

    with (
        patch(
            "custom_components.postnl.auth.PostNLAuth.async_refresh_token",
            new=AsyncMock(),
        ) as mock_refresh,
        patch(
            "custom_components.postnl.auth.PostNLAuth.async_login",
            new=AsyncMock(return_value=new_token),
        ) as mock_login,
    ):
        result = await auth.check_and_refresh_token()

    assert result == "fresh"
    mock_refresh.assert_not_awaited()
    mock_login.assert_awaited_once()
    updated_data = hass.config_entries.async_update_entry.call_args.kwargs["data"]
    assert updated_data["token"] == new_token


@pytest.mark.asyncio
async def test_check_and_refresh_token_raises_when_no_creds_and_refresh_fails():
    entry = _entry(
        {"access_token": "old", "expires_at": 0, "refresh_token": "rt"},
        username=None,
        password=None,
    )
    hass = _hass()
    auth = AsyncConfigEntryAuth(hass, entry)

    with (
        patch(
            "custom_components.postnl.auth.PostNLAuth.async_refresh_token",
            new=AsyncMock(side_effect=PostNLAuthError("expired")),
        ),
        pytest.raises(ConfigEntryAuthFailed),
    ):
        await auth.check_and_refresh_token()


def test_access_token_property_reads_from_entry():
    entry = _entry({"access_token": "abc"})
    auth = AsyncConfigEntryAuth(_hass(), entry)
    assert auth.access_token == "abc"


# ---------------------------------------------------------------------------
# async_login — end-to-end mocked PKCE flow
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_async_login_walks_full_pkce_flow():
    """Drive a full successful login through a mocked aiohttp session.

    Each of the four steps in PostNLAuth._login is satisfied by a pre-canned
    response: authorize (lands on the login page) → credentials → the
    redirect back to the redirect URI → token exchange.
    """
    final_redirect = "https://www.postnl.nl/signin?code=AUTHCODE&state=STATE_VALUE"

    token_resp = _response(
        json_data={
            "access_token": "finaltoken",
            "refresh_token": "rt",
            "expires_in": 3600,
            "token_type": "Bearer",
        }
    )

    session = _aiohttp_session(
        _login_page(),  # step 1: GET authorize
        _response(  # step 2: POST credentials
            headers={"Location": "/authorize/resume?state=x"}, status=302
        ),
        _response(headers={"Location": final_redirect}, status=302),  # step 3
        token_resp,  # step 4: POST token
    )

    with (
        patch(
            "custom_components.postnl.auth.aiohttp.ClientSession",
            return_value=_AsyncContext(session),
        ),
        patch(
            "custom_components.postnl.auth.secrets.token_bytes",
            return_value=b"\x00" * 24,
        ),
        patch.object(PostNLAuth, "_pkce_pair", return_value=("verifier", "challenge")),
        # Patch out the state check so the canned final_redirect's
        # static "STATE_VALUE" matches whatever we generated.
        patch(
            "custom_components.postnl.auth.base64.urlsafe_b64encode",
            return_value=b"STATE_VALUE",
        ),
    ):
        token = await PostNLAuth("user", "pw").async_login()

    assert token["access_token"] == "finaltoken"
    assert token["refresh_token"] == "rt"
    assert token["issuer"] == TOKEN_ISSUER

    authorize = session.get.call_args_list[0]
    assert authorize.args[0] == "https://login.postnl.nl/authorize"
    assert authorize.kwargs["params"]["redirect_uri"] == "https://www.postnl.nl/signin"
    # The relative redirect is resolved against the login host.
    assert session.get.call_args_list[1].args[0] == (
        "https://login.postnl.nl/authorize/resume?state=x"
    )
    credentials, exchange = session.post.call_args_list
    assert credentials.args[0] == _LOGIN_URL
    assert exchange.args[0] == "https://login.postnl.nl/oauth/token"
    assert exchange.kwargs["data"]["code"] == "AUTHCODE"
    assert exchange.kwargs["data"]["code_verifier"] == "verifier"


class _AsyncContext:
    """Async context manager that yields the wrapped session."""

    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, exc_type, exc, tb):
        return False


# ---------------------------------------------------------------------------
# async_revoke
# ---------------------------------------------------------------------------


async def test_revoke_sends_the_refresh_token(aioclient_mock, hass):
    aioclient_mock.post("https://login.postnl.nl/oauth/revoke", status=200)
    await PostNLAuth.async_revoke(async_get_clientsession(hass), "ref")
    assert aioclient_mock.mock_calls[0][2]["token"] == "ref"


@pytest.mark.parametrize(
    "answer", [{"status": 401}, {"exc": aiohttp.ClientError()}, {"exc": TimeoutError()}]
)
async def test_revoke_failure_is_an_auth_error(aioclient_mock, hass, answer):
    aioclient_mock.post("https://login.postnl.nl/oauth/revoke", **answer)
    with pytest.raises(PostNLAuthError):
        await PostNLAuth.async_revoke(async_get_clientsession(hass), "ref")


@pytest.mark.parametrize(
    "failure",
    [
        aiohttp.ClientConnectionError("dns"),
        TimeoutError(),
        json.JSONDecodeError("x", "<html>", 0),
    ],
)
async def test_token_request_reports_an_outage_as_a_connection_error(failure):
    response = _response()
    response.json.side_effect = failure
    with pytest.raises(PostNLConnectionError):
        await PostNLAuth._token_request(_aiohttp_session(response), {})


async def test_token_request_refuses_an_answer_that_is_no_object():
    with pytest.raises(PostNLConnectionError):
        await PostNLAuth._token_request(
            _aiohttp_session(_response(json_data=["x"])), {}
        )


@pytest.mark.parametrize(
    "failure", [aiohttp.ClientConnectionError("dns"), TimeoutError()]
)
async def test_login_reports_an_outage_as_a_connection_error(failure):
    with (
        patch.object(PostNLAuth, "_login", AsyncMock(side_effect=failure)),
        pytest.raises(PostNLConnectionError),
    ):
        await PostNLAuth("user@example.com", "secret").async_login()


async def test_check_and_refresh_token_does_not_log_in_during_an_outage():
    entry = _entry(
        {
            "access_token": "old",
            "expires_at": 0,
            "refresh_token": "rt",
            "issuer": TOKEN_ISSUER,
        }
    )
    hass = _hass()
    with (
        patch.object(
            PostNLAuth,
            "async_refresh_token",
            AsyncMock(side_effect=PostNLConnectionError("down")),
        ),
        patch.object(PostNLAuth, "async_login", AsyncMock()) as login,
        pytest.raises(HomeAssistantError) as error,
    ):
        await AsyncConfigEntryAuth(hass, entry).check_and_refresh_token()
    assert not isinstance(error.value, ConfigEntryAuthFailed)
    login.assert_not_awaited()
    hass.config_entries.async_update_entry.assert_not_called()
