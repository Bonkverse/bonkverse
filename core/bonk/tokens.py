"""Reading a bonk.io session token's own expiry.

A bonk.io session token is a JWT. Its payload is readable without any key
(docs/bonk/accounts.md, "Token format"): `uid`, `un`, `lv`, `ev`, `uip`,
`exp` and `g`. Bonkverse reads `exp`, the Unix time bonk.io stops accepting
the token (measured on 2026-11-10: about 24 hours after login), and, for the
extension's sign-in, `un` and `uid` (`token_identity`): whose token it says
it is. Only a bonk.io call that accepts the token proves that.

Nothing here verifies the token: bonk.io does that. A token we can't read is
treated as having no known expiry, and bonk.io's own answer ("token") still
decides.

Free of Django, like the rest of core.bonk.
"""

from __future__ import annotations

import base64
import binascii
import json


# A JWT is three base64url parts; anything much longer isn't a bonk.io token.
MAX_TOKEN_LENGTH = 2000


def token_claims(token: str | None) -> dict | None:
    """The token's payload, unverified, or None if it can't be read."""
    if not token or not isinstance(token, str) or len(token) > MAX_TOKEN_LENGTH:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload = parts[1]
    try:
        raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        data = json.loads(raw)
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def token_identity(token: str | None) -> tuple[str, int] | None:
    """The bonk.io name and account id the token says it belongs to (`un`,
    `uid`), or None when either is missing or isn't usable. Unverified."""
    data = token_claims(token)
    if data is None:
        return None
    name, uid = data.get("un"), data.get("uid")
    if isinstance(uid, str) and uid.isdigit():
        uid = int(uid)
    if not isinstance(name, str) or not name or isinstance(uid, bool) or not isinstance(uid, int):
        return None
    if uid <= 0:
        return None
    return name, uid


def token_expiry(token: str | None) -> float | None:
    """The Unix time `token` expires (its `exp`), or None if it can't be read."""
    data = token_claims(token)
    if data is None:
        return None
    exp = data.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    return float(exp)
