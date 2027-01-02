# SPDX-License-Identifier: Apache-2.0
# Derived from https://github.com/arjenbos/ha-postnl, Copyright (c) 2023 Arjen Bos; modified.
"""OAuth2 authentication for the postnl integration."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import secrets
import time
from urllib.parse import parse_qs, urljoin, urlparse

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError

from .const import USER_AGENT

_LOGGER = logging.getLogger(__name__)

_BASE = "https://login.postnl.nl"
# The login PostNL's own website uses (Universal Login). The older Hosted
# Login under the tenant path still answers, but accounts and passwords made
# after PostNL moved are unknown to it and get "invalid credentials" (#46).
_CLIENT_ID = "QialbvFQzamtg1oL3vWQCOQKVmq5tp5k"
_REDIRECT_URI = "https://www.postnl.nl/signin"
_SCOPE = "openid profile email poa-profiles-api offline_access"
_AUDIENCE = "poa-profiles-api"
# Stamped on every token this flow mints. A stored token without it comes from
# the retired login and cannot be used or refreshed here.
TOKEN_ISSUER = "https://login.postnl.nl/"

# Removing an entry waits for the sign-out, so it must not hang on it.
_REVOKE_TIMEOUT = aiohttp.ClientTimeout(total=15)

# The redirect chain after the password is short (one hop today); the cap only
# stops a loop.
_MAX_REDIRECTS = 8

# The error codes the login page renders when the credentials themselves were
# rejected. Everything else the page can answer with — a captcha, a blocked
# account, too many attempts, a code we have never seen — is not a password
# problem and must stay retryable.
_CREDENTIAL_ERROR_CODES = frozenset(
    {
        "wrong-credentials",
        "wrong-email-credentials",
        "wrong-username-credentials",
        "invalid-email-format",
    }
)

# New-issue link surfaced in the warnings below. Most of what the login page
# can answer has never been seen from here, and in the config flow such an
# answer otherwise reaches DEBUG only — the "nothing in the logs" of #46.
_NEW_ISSUE_URL = (
    "https://github.com/ha-parcel-integrations/ha-postnl/issues/new"
    "?template=unrecognised_status.yml"
)

# One-shot dedupe sets so each distinct unknown warns once per HA session
# rather than on every retry.
_LOGGED_UNKNOWN_ERROR_CODES: set[str] = set()
_LOGGED_UNKNOWN_SCREENS: set[str] = set()

_STATE_FIELD_RE = re.compile(
    r"""<input[^>]*\bname=["']state["'][^>]*\bvalue=["']([^"']+)["']"""
)
_CAPTCHA_FIELD_RE = re.compile(r"""<input[^>]*\bname=["']captcha["']""")
_ERROR_CODE_RE = re.compile(r"""data-error-code=["']([^"']+)["']""")


class PostNLAuthError(Exception):
    """Raised on an API error."""


class PostNLInvalidAuth(PostNLAuthError):
    """Raised when PostNL rejects the username/password outright.

    Distinct from a generic ``PostNLAuthError`` so callers can tell a
    definitive "your credentials are wrong" (reauth) apart from a
    transient login hiccup (retry).
    """


class PostNLConsentRequired(PostNLAuthError):
    """Raised when PostNL holds the sign-in until the account accepts new terms.

    Only the user can clear it, on postnl.nl, so it is reported on its own
    rather than as a temporary failure. It stays retryable: the credentials
    are fine and the next login succeeds once the terms are accepted.
    """


class PostNLConnectionError(PostNLAuthError):
    """Raised when the login service can't be reached or answers nonsense."""


class PostNLAuth:
    """OAuth2 session helper bound to a config entry."""

    def __init__(self, username: str, password: str) -> None:
        """Initialize the auth helper."""
        # Autofill and phone keyboards add a trailing space, which PostNL
        # rejects as wrong credentials.
        self._username = username.strip()
        self._password = password

    async def async_login(self) -> dict:
        """Run the full PKCE login flow and return a token dict."""
        jar = aiohttp.CookieJar(unsafe=True)
        try:
            async with aiohttp.ClientSession(cookie_jar=jar) as session:
                return await self._login(session)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PostNLConnectionError("login service unreachable") from err

    async def _login(self, session: aiohttp.ClientSession) -> dict:
        verifier, challenge = self._pkce_pair()
        state = base64.urlsafe_b64encode(secrets.token_bytes(24)).rstrip(b"=").decode()

        # Step 1: open the authorize endpoint, which redirects to the login page
        async with session.get(
            f"{_BASE}/authorize",
            params={
                "client_id": _CLIENT_ID,
                "response_type": "code",
                "response_mode": "query",
                "scope": _SCOPE,
                "audience": _AUDIENCE,
                "redirect_uri": _REDIRECT_URI,
                "state": state,
                "nonce": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            headers={"User-Agent": USER_AGENT},
            allow_redirects=True,
        ) as resp:
            login_url = str(resp.url)
            login_status = resp.status
            body = await resp.text()

        match = _STATE_FIELD_RE.search(body)
        if not match:
            # No login form, so this is not the login page at all — an error
            # page or a bot challenge. The status is the only clue the user
            # can report back (#46).
            raise PostNLAuthError(
                f"Could not find the login form (login page returned HTTP "
                f"{login_status}, {len(body)} bytes)"
            )
        if _CAPTCHA_FIELD_RE.search(body):
            # Shown when PostNL distrusts the client or after failed attempts;
            # it cannot be answered from here and passes with time.
            raise PostNLAuthError("PostNL asks for a captcha before signing in")

        # Step 2: submit the credentials
        async with session.post(
            login_url,
            data={
                "state": match.group(1),
                "username": self._username,
                "password": self._password,
                "action": "default",
            },
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": _BASE,
                "Referer": login_url,
                "User-Agent": USER_AGENT,
            },
            allow_redirects=False,
        ) as resp:
            location = resp.headers.get("Location")
            if not location:
                # A rejected sign-in re-renders the form (HTTP 400) with the
                # reason as an error code on the field it belongs to.
                codes = sorted(set(_ERROR_CODE_RE.findall(await resp.text())))
                if codes and set(codes) <= _CREDENTIAL_ERROR_CODES:
                    raise PostNLInvalidAuth(
                        f"PostNL rejected the credentials ({', '.join(codes)})"
                    )
                for unknown in sorted(set(codes) - _CREDENTIAL_ERROR_CODES):
                    if unknown not in _LOGGED_UNKNOWN_ERROR_CODES:
                        _LOGGED_UNKNOWN_ERROR_CODES.add(unknown)
                        _LOGGER.warning(
                            "Unrecognised PostNL sign-in answer — help us "
                            "handle it. Open an issue and paste this line: %s\n"
                            "  [login] data-error-code=%s (HTTP %s) "
                            "→ reported as a temporary failure",
                            _NEW_ISSUE_URL,
                            unknown,
                            resp.status,
                        )
                raise PostNLAuthError(
                    f"PostNL did not accept the sign-in (HTTP {resp.status}, "
                    f"{', '.join(codes) or 'no error code on the page'})"
                )

        # Step 3: follow the redirects back to the redirect URI for the code
        final_location = urljoin(login_url, location)
        for _ in range(_MAX_REDIRECTS):
            if final_location.startswith(_REDIRECT_URI):
                break
            if "/consent" in urlparse(final_location).path:
                raise PostNLConsentRequired(
                    "PostNL wants the account to accept new terms; sign in at postnl.nl to accept them"
                )
            async with session.get(
                final_location,
                headers={"User-Agent": USER_AGENT},
                allow_redirects=False,
            ) as resp:
                location = resp.headers.get("Location")
            if not location:
                # An extra screen only a person can answer (a second factor,
                # an address check); the path names it for a bug report.
                screen = urlparse(final_location).path
                if screen not in _LOGGED_UNKNOWN_SCREENS:
                    _LOGGED_UNKNOWN_SCREENS.add(screen)
                    _LOGGER.warning(
                        "Unexpected PostNL sign-in screen — help us handle "
                        "it. Open an issue and paste this line: %s\n"
                        "  [login] stopped at %s → reported as a temporary "
                        "failure",
                        _NEW_ISSUE_URL,
                        screen,
                    )
                raise PostNLAuthError(
                    f"PostNL sign-in stopped at {screen} without a redirect"
                )
            final_location = urljoin(final_location, location)
        else:
            raise PostNLAuthError("PostNL sign-in kept redirecting")

        qs_params = parse_qs(urlparse(final_location).query)
        code = qs_params.get("code", [None])[0]
        returned_state = qs_params.get("state", [None])[0]

        if not code:
            error = qs_params.get("error_description") or qs_params.get("error")
            raise PostNLAuthError(
                "OIDC authorize did not return a code"
                + (f" ({error[0]})" if error else "")
            )
        if returned_state != state:
            raise PostNLAuthError("OIDC state mismatch")

        # Step 4: exchange code for tokens
        return await self._token_request(
            session,
            {
                "grant_type": "authorization_code",
                "client_id": _CLIENT_ID,
                "code": code,
                "redirect_uri": _REDIRECT_URI,
                "code_verifier": verifier,
            },
        )

    @staticmethod
    async def async_refresh_token(refresh_token: str) -> dict:
        """Exchange a refresh token for a new token dict."""
        jar = aiohttp.CookieJar(unsafe=True)
        async with aiohttp.ClientSession(cookie_jar=jar) as session:
            return await PostNLAuth._token_request(
                session,
                {
                    "grant_type": "refresh_token",
                    "client_id": _CLIENT_ID,
                    "refresh_token": refresh_token,
                },
            )

    @staticmethod
    async def async_revoke(session: aiohttp.ClientSession, refresh_token: str) -> None:
        """End a login at PostNL, so its refresh token can't renew access."""
        try:
            async with session.post(
                f"{_BASE}/oauth/revoke",
                data={
                    "client_id": _CLIENT_ID,
                    "token": refresh_token,
                    "token_type_hint": "refresh_token",
                },
                headers={"User-Agent": USER_AGENT},
                timeout=_REVOKE_TIMEOUT,
            ) as resp:
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PostNLAuthError("sign-out service unreachable") from err
        if status != 200:
            raise PostNLAuthError(f"sign-out refused (HTTP {status})")

    @staticmethod
    async def _token_request(session: aiohttp.ClientSession, data: dict) -> dict:
        try:
            async with session.post(
                f"{_BASE}/oauth/token",
                data=data,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": USER_AGENT,
                },
            ) as resp:
                token_data = await resp.json(content_type=None)
        # ValueError: an outage answers with an HTML page instead of JSON.
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise PostNLConnectionError("token service unreachable") from err
        if not isinstance(token_data, dict):
            raise PostNLConnectionError("token service sent an unexpected answer")

        if "access_token" not in token_data:
            error = token_data.get("error_description") or token_data.get(
                "error", "unknown"
            )
            raise PostNLAuthError(f"Token request failed: {error}")

        return {
            "access_token": token_data["access_token"],
            "refresh_token": token_data.get("refresh_token"),
            "expires_in": token_data.get("expires_in", 3600),
            "expires_at": time.time() + token_data.get("expires_in", 3600),
            "token_type": token_data.get("token_type", "Bearer"),
            "issuer": TOKEN_ISSUER,
        }

    @staticmethod
    def _pkce_pair() -> tuple[str, str]:
        verifier = (
            base64.urlsafe_b64encode(secrets.token_bytes(96)).rstrip(b"=").decode()
        )
        digest = hashlib.sha256(verifier.encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        return verifier, challenge


class AsyncConfigEntryAuth:
    """Manage PostNL tokens stored in a config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the auth helper."""
        self._hass = hass
        self._entry = entry
        self._lock = asyncio.Lock()

    @staticmethod
    def _is_usable(token: dict) -> bool:
        """Whether the stored access token is from the current login and not expired.

        An entry set up before PostNL moved its login still holds a token from
        the retired one. Its userinfo endpoint is not the one ``login_api``
        calls, so it is treated as expired and replaced by a re-login.
        """
        return (
            token.get("issuer") == TOKEN_ISSUER
            and time.time() < token.get("expires_at", 0) - 30
        )

    @property
    def access_token(self) -> str:
        """Return the current access token."""
        return self._entry.data["token"]["access_token"]

    async def check_and_refresh_token(self) -> str:
        """Refresh the access token when it has expired."""
        token = self._entry.data.get("token")

        if not token or "access_token" not in token:
            raise ConfigEntryAuthFailed("No valid token in config entry")

        if self._is_usable(token):
            return token["access_token"]

        async with self._lock:
            # Another caller may have refreshed while we waited for the lock.
            # Re-read and bail out early if the token is valid again — this also
            # stops two callers from spending the same rotating refresh token
            # twice, which PostNL rejects and which would force a re-login.
            token = self._entry.data.get("token") or {}
            if "access_token" in token and self._is_usable(token):
                return token["access_token"]

            _LOGGER.debug("Access token expired, refreshing")
            # A refresh token from the retired login means nothing to the
            # current one; go straight to the re-login.
            refresh_token = (
                token.get("refresh_token")
                if token.get("issuer") == TOKEN_ISSUER
                else None
            )
            if refresh_token:
                try:
                    new_token = await PostNLAuth.async_refresh_token(refresh_token)
                    # PostNL does not always return a fresh refresh token on a
                    # refresh. Keep the existing one so the next cycle can still
                    # refresh instead of being forced into a full re-login.
                    if not new_token.get("refresh_token"):
                        new_token["refresh_token"] = refresh_token
                    self._hass.config_entries.async_update_entry(
                        self._entry,
                        data={**self._entry.data, "token": new_token},
                    )
                    return new_token["access_token"]
                except PostNLConnectionError as err:
                    # The refresh token was not refused, and a re-login would
                    # only send the password to a service that is down.
                    raise HomeAssistantError("PostNL login unreachable") from err
                except PostNLAuthError as err:
                    _LOGGER.debug(
                        "Token refresh failed, falling back to re-login: %s", err
                    )

            username = self._entry.data.get("username")
            password = self._entry.data.get("password")
            if username and password:
                try:
                    new_token = await PostNLAuth(username, password).async_login()
                    self._hass.config_entries.async_update_entry(
                        self._entry,
                        data={**self._entry.data, "token": new_token},
                    )
                    return new_token["access_token"]
                except PostNLInvalidAuth as err:
                    # Credentials are genuinely wrong — prompt the user to reauth.
                    _LOGGER.debug(
                        "Re-login rejected credentials, triggering reauth: %s", err
                    )
                    raise ConfigEntryAuthFailed("Invalid PostNL credentials") from err
                except PostNLAuthError as err:
                    # Transient login hiccup (recaptcha, rate limit, a changed
                    # login page, a network blip mid-flow). Do NOT drop the
                    # session — raise a generic error so the coordinator turns it
                    # into a retryable UpdateFailed and the next poll recovers.
                    _LOGGER.warning("PostNL re-login failed, will retry: %s", err)
                    raise HomeAssistantError("PostNL re-login failed") from err

            raise ConfigEntryAuthFailed("Unable to obtain a valid token")
