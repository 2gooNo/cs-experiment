"""Sign in with Google: the OpenID Connect "authorization code" flow, run by the server.

The website and the app both send the person to GET /api/auth/google/start, which redirects to
Google; Google sends them back to GET /api/auth/google/callback with a one-time code, which the
server exchanges for the person's ID token at Google's token endpoint (with the client secret and
a PKCE verifier). The app opens the start page in the phone's browser (an ASWebAuthenticationSession
on iOS, a Custom Tab on Android), so one Web client ID serves both.

The ID token comes straight from Google's token endpoint over HTTPS (certificate and host name
checked), which OpenID Connect Core 3.1.3.7 accepts in place of checking its signature, so no
crypto library is needed. Its issuer, audience, expiry and nonce are still checked.

Settings (config.env): ZASYA_GOOGLE_CLIENT_ID and ZASYA_GOOGLE_CLIENT_SECRET, from Google Cloud
Console > APIs & Services > Credentials (an OAuth client ID of type "Web application"). Google
sign-in is offered only while both are set. Its redirect URI there must be
ZASYA_PUBLIC_URL + CALLBACK_PATH.
"""

import base64
import hashlib
import json
import secrets
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

import config

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
CALLBACK_PATH = "/api/auth/google/callback"
TIMEOUT = 15       # seconds for Google's token endpoint
CLOCK_SKEW = 300   # seconds of difference between our clock and Google's that are tolerated


class GoogleError(Exception):
    """The sign-in didn't work out: `reason` is one of 'cancelled' (the person said no at Google),
    'failed' (anything else: a bad answer from Google, a network error, a token that doesn't check
    out). Never carries a token or a code."""

    def __init__(self, reason, detail=""):
        super().__init__(detail or reason)
        self.reason = reason


def client_id():
    return config.get("ZASYA_GOOGLE_CLIENT_ID")


def client_secret():
    return config.get("ZASYA_GOOGLE_CLIENT_SECRET")


def enabled():
    return bool(client_id() and client_secret())


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def new_secret():
    return secrets.token_urlsafe(32)  # 256 random bits, URL-safe: states, nonces, PKCE verifiers


def pkce_challenge(verifier):
    """The S256 code challenge of a PKCE verifier (RFC 7636)."""
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def authorization_url(redirect_uri, state, nonce, verifier):
    """Where to send the person: Google's account chooser, then its consent screen."""
    query = urllib.parse.urlencode({
        "client_id": client_id(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": pkce_challenge(verifier),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    })
    return f"{AUTH_URL}?{query}"


def exchange_code(code, redirect_uri, verifier):
    """POST the code to Google's token endpoint. Returns the ID token (a JWT string)."""
    data = urllib.parse.urlencode({
        "code": code,
        "client_id": client_id(),
        "client_secret": client_secret(),
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    }).encode("ascii")
    request = urllib.request.Request(TOKEN_URL, data=data, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=ssl.create_default_context()) as res:
            answer = json.loads(res.read(65536))
    except urllib.error.HTTPError as e:  # e.g. invalid_grant (code used or expired), invalid_client
        try:
            why = json.loads(e.read(4096)).get("error", "")
        except Exception:
            why = ""
        raise GoogleError("failed", f"Google's token endpoint answered {e.code} {why}".strip())
    except (OSError, ValueError) as e:  # network, TLS, timeout, not JSON
        raise GoogleError("failed", f"Google's token endpoint could not be reached: {type(e).__name__}")
    token = answer.get("id_token") if isinstance(answer, dict) else None
    if not isinstance(token, str):
        raise GoogleError("failed", "Google's answer had no ID token")
    return token


def read_id_token(token, nonce, now=None):
    """The claims of an ID token received from Google's token endpoint, checked: issuer, audience
    (this client ID), expiry, nonce, a subject, and a verified email. Returns
    {"sub", "email", "name"}."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError, TypeError):
        raise GoogleError("failed", "the ID token could not be read")
    if not isinstance(claims, dict):
        raise GoogleError("failed", "the ID token could not be read")
    now = time.time() if now is None else now
    aud = claims.get("aud")
    if claims.get("iss") not in ISSUERS:
        raise GoogleError("failed", "the ID token is not from Google")
    if aud != client_id() and not (isinstance(aud, list) and client_id() in aud):
        raise GoogleError("failed", "the ID token is for another client")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or exp + CLOCK_SKEW < now:
        raise GoogleError("failed", "the ID token has expired")
    if not (isinstance(claims.get("nonce"), str) and secrets.compare_digest(claims["nonce"], nonce)):
        raise GoogleError("failed", "the ID token's nonce is wrong")
    sub, email = claims.get("sub"), claims.get("email")
    if not isinstance(sub, str) or not sub or len(sub) > 255:
        raise GoogleError("failed", "the ID token has no subject")
    if not isinstance(email, str) or claims.get("email_verified") not in (True, "true"):
        raise GoogleError("failed", "the Google account has no verified email address")
    name = claims.get("name")
    return {"sub": sub, "email": email, "name": name if isinstance(name, str) else ""}
