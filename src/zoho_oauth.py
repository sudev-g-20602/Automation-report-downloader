"""
Zoho OAuth 2.0 integration for SSO login.

Handles the authorization code flow:
  1. Generate authorization URL -> redirect user to Zoho
  2. Exchange authorization code for tokens
  3. Fetch user profile info
  4. Refresh expired access tokens
"""

import logging
import secrets
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlencode

import httpx

logger = logging.getLogger(__name__)


@dataclass
class ZohoTokens:
    access_token: str
    refresh_token: str
    expires_in: int = 3600
    token_type: str = "Bearer"


@dataclass
class ZohoUser:
    email: str
    display_name: str = ""
    first_name: str = ""
    last_name: str = ""
    zuid: str = ""


class ZohoOAuth:
    """Zoho OAuth 2.0 client."""

    def __init__(self, config: dict):
        oauth_cfg = config.get("zoho_oauth", {})
        self.client_id = oauth_cfg.get("client_id", "")
        self.client_secret = oauth_cfg.get("client_secret", "")
        self.redirect_uri = oauth_cfg.get("redirect_uri", "")
        self.accounts_url = oauth_cfg.get(
            "accounts_url", "https://accounts.zoho.com"
        ).rstrip("/")
        self.scopes = oauth_cfg.get("scopes", "aaaserver.profile.READ")

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)

    def get_auth_url(self, state: Optional[str] = None) -> tuple[str, str]:
        """Build the Zoho OAuth authorization URL.

        Returns (url, state) — the state value should be stored in the
        session and verified on callback to prevent CSRF.
        """
        if state is None:
            state = secrets.token_urlsafe(32)

        params = {
            "scope": self.scopes,
            "client_id": self.client_id,
            "response_type": "code",
            "access_type": "offline",
            "redirect_uri": self.redirect_uri,
            "state": state,
            "prompt": "consent",
        }
        url = f"{self.accounts_url}/oauth/v2/auth?{urlencode(params)}"
        return url, state

    def exchange_code(self, code: str) -> ZohoTokens:
        """Exchange an authorization code for access + refresh tokens."""
        data = {
            "grant_type": "authorization_code",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "redirect_uri": self.redirect_uri,
            "code": code,
        }
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                f"{self.accounts_url}/oauth/v2/token", data=data
            )
            resp.raise_for_status()
            body = resp.json()

        if "error" in body:
            raise OAuthError(
                f"Token exchange failed: {body.get('error')} - "
                f"{body.get('error_description', '')}"
            )

        return ZohoTokens(
            access_token=body["access_token"],
            refresh_token=body.get("refresh_token", ""),
            expires_in=body.get("expires_in", 3600),
            token_type=body.get("token_type", "Bearer"),
        )

    def refresh_access_token(self, refresh_token: str) -> ZohoTokens:
        """Use a refresh token to get a new access token."""
        data = {
            "grant_type": "refresh_token",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": refresh_token,
        }
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                f"{self.accounts_url}/oauth/v2/token", data=data
            )
            resp.raise_for_status()
            body = resp.json()

        if "error" in body:
            raise OAuthError(
                f"Token refresh failed: {body.get('error')} - "
                f"{body.get('error_description', '')}"
            )

        return ZohoTokens(
            access_token=body["access_token"],
            refresh_token=refresh_token,
            expires_in=body.get("expires_in", 3600),
        )

    def get_user_info(self, access_token: str) -> ZohoUser:
        """Fetch the authenticated user's profile."""
        headers = {"Authorization": f"Bearer {access_token}"}
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(
                f"{self.accounts_url}/oauth/user/info", headers=headers
            )
            resp.raise_for_status()
            body = resp.json()

        if "error" in body:
            raise OAuthError(f"User info failed: {body.get('error')}")

        return ZohoUser(
            email=body.get("Email", ""),
            display_name=body.get("Display_Name", ""),
            first_name=body.get("First_Name", ""),
            last_name=body.get("Last_Name", ""),
            zuid=str(body.get("ZUID", "")),
        )


class OAuthError(Exception):
    pass
