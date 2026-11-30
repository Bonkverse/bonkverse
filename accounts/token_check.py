"""Staff check: does bonk.io accept a player's session token from Bonkverse?

Owns: trying one bonk.io session token once, from this server, and saying
what happened (`check_session_token`).
Does not own: storing tokens (accounts/bonk_tokens.py, the token broker) or
the bonk.io calls themselves (integrations/bonk_api.py).

Why (RFC-0007 phase 3 rework, 2026-11-30): when a player logs in on bonk.io
without "Remember me", bonk.io gives their browser only a session token, a
JWT whose claims include the login's IP (`uip`; Demystify-Bonk, "Token
Format"). If bonk.io still accepts that token from Bonkverse's server (a
different IP), the extension can hand it over and every bonk.io login can
prove who's playing and make Wear work. If bonk.io refuses it, only
remember-me tokens (swapped server-side through login_auto.php) can. This
answers that once, by hand, before anything is built on it.

The token is used for one friends.php call (not a login: it doesn't count
toward bonk.io's login limit) and then dropped. It is never stored, logged,
or shown back; only the claims a staff member needs to read the result
(name, id, whether an IP is in it, how long it has left) are returned.
"""

from __future__ import annotations

import base64
import binascii
import json
import time

from integrations.bonk_api import get_client

# A JWT is three base64url parts; anything much longer isn't a bonk.io token.
MAX_TOKEN_LENGTH = 2000


def _claims(token: str) -> dict | None:
    """The JWT's payload, unverified (only bonk.io can check its signature;
    the friends.php call below is what proves it)."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(payload))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def check_session_token(token: str) -> dict:
    """Try `token` once against bonk.io from this server.

    Returns {"accepted": bool, "error": str | None, "bonk_error": str | None,
    "name": str | None, "bonk_id": str | None, "has_ip": bool,
    "hours_left": float | None, "looks_like_token": bool}. Never the token.
    """
    token = (token or "").strip()
    claims = _claims(token) if 0 < len(token) <= MAX_TOKEN_LENGTH else None
    result = {
        "accepted": False,
        "error": None,
        "bonk_error": None,
        "name": None,
        "bonk_id": None,
        "has_ip": False,
        "hours_left": None,
        "looks_like_token": claims is not None,
    }
    if claims is None:
        result["error"] = "not_a_token"
        return result
    result["name"] = str(claims.get("un")) if claims.get("un") is not None else None
    result["bonk_id"] = str(claims.get("uid")) if claims.get("uid") is not None else None
    result["has_ip"] = bool(claims.get("uip"))
    if isinstance(claims.get("exp"), (int, float)):
        result["hours_left"] = round((claims["exp"] - time.time()) / 3600, 1)

    answer = get_client().get_friends(token)
    result["accepted"] = answer.ok
    result["error"] = None if answer.ok else answer.error
    result["bonk_error"] = None if answer.ok else answer.bonk_error
    return result
