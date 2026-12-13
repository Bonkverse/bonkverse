"""Sending a skin to a bonk.io account: the part of Wear that doesn't need a
browser (skins/views/wear.py for the site, public_api/views/bot.py for
BonxBot's /equip, ADR 0028).

Owns: one wear at a time per account (`_wear_lock`), the token from the
broker with one forced refresh if bonk.io refuses it, the bonk.io call, and
recording the worn skin when it's the account's active slot.
Does not own: the replies (each caller turns a `Refusal` into its own JSON),
rate limits (the callers), or tokens (accounts/bonk_tokens.py).
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass

from django.core.cache import cache

from accounts.services import (
    ReconnectNeeded,
    TokensPaused,
    TokensUnavailable,
    remember_bonk_slot,
    usable_bonk_token,
)
from core.bonk import AvatarSlot, InvalidSkinCode, SkinCode
from integrations.bonk_api import BonkAvatarUpdateResult, BonkError, get_client
from players.services import WornSkinSource, forget_user_skin, record_worn_skin

logger = logging.getLogger(__name__)

# One per-account counter for every way to wear (site and BonxBot), per
# rate tier "wear_burst" and "wear" (settings.RATE_LIMITS).
RATE_GROUP = "skins.wear"
RATE_TIERS = ("wear_burst", "wear")

# Longest a wear can hold its account's lock: longer than the bonk.io
# (connect + read) timeout, so a stuck call can't lock an account for good.
WEAR_LOCK_SECONDS = 15

# Refusal kinds.
RECONNECT = "reconnect"  # no usable token: log in to bonk.io again
IN_PROGRESS = "wear_in_progress"  # another wear for this account is waiting on bonk.io
PAUSED = "paused"  # bonk.io's login pause is on; `seconds` left
UNAVAILABLE = "unavailable"  # bonk.io couldn't be reached
BONK = "bonk"  # bonk.io answered and didn't apply it; `result`
NOT_WEARABLE = "not_wearable"  # not a skin bonk.io would wear as it is; `reason`


@dataclass
class Refusal:
    kind: str
    seconds: int | None = None
    result: BonkAvatarUpdateResult | None = None
    reason: str | None = None


@contextmanager
def _wear_lock(user_id):
    """Hold this account's one-wear-at-a-time lock.

    Yields True if this call holds the lock (or the cache is down, in which
    case the wear goes through rather than block everyone), False if another
    wear for the account is still waiting on bonk.io.

    cache.add is atomic (Redis SET NX): of several requests arriving in the
    same instant, exactly one gets True.
    """
    key = f"wear:inflight:{user_id}"
    try:
        added = cache.add(key, 1, timeout=WEAR_LOCK_SECONDS)
    except Exception:
        added = None
    if added is False:
        yield False
        return
    try:
        yield True
    finally:
        if added:
            try:
                cache.delete(key)
            except Exception:
                pass


def _token(link, *, force_refresh=False) -> tuple[str | None, Refusal | None]:
    try:
        return usable_bonk_token(link, force_refresh=force_refresh), None
    except ReconnectNeeded:
        return None, Refusal(RECONNECT)
    except TokensPaused as paused:
        return None, Refusal(PAUSED, seconds=paused.seconds)
    except TokensUnavailable:
        return None, Refusal(UNAVAILABLE)


def wear_refusal_reason(skin_code: str) -> str | None:
    """Why this code can't be worn, as a sentence; None if it can."""
    try:
        problems = SkinCode(skin_code).parse().wear_problems()
    except (InvalidSkinCode, ValueError):
        return "This isn't a bonk.io skin code."
    if not problems:
        return None
    more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
    return f"This skin can't be worn: {problems[0]}{more}."


def wear(user, link, skin_code: str, slot: AvatarSlot) -> Refusal | None:
    """Send `skin_code` to `link`'s bonk.io account, in `slot`.

    The token comes from the token broker, which refreshes an expired one
    with the remember-me token when there is one. If bonk.io refuses a token
    before its expiry ("token"), it's refreshed once and the wear tried
    again; never more.

    A code bonk.io would change (a value it resets) or show other players
    only as the base color (17+ shapes) is refused before anything is sent,
    with no override (owner, 2026-12-12; ParsedSkin.wear_problems).

    Returns None when bonk.io applied it, else why not.
    """
    reason = wear_refusal_reason(skin_code)
    if reason:
        return Refusal(NOT_WEARABLE, reason=reason)
    with _wear_lock(user.pk) as acquired:
        if not acquired:
            return Refusal(IN_PROGRESS)
        token, refusal = _token(link)
        if refusal:
            return refusal
        result = get_client().update_avatar(token, slot, skin_code)
        if result.error == BonkError.TOKEN_REJECTED:
            token, refusal = _token(link, force_refresh=True)
            if refusal:
                return refusal
            result = get_client().update_avatar(token, slot, skin_code)
    if not result.ok:
        # integrations/bonk_api.py logs bonk.io's refusal code.
        return Refusal(BONK, result=result)
    try:
        remember_bonk_slot(link, slot, skin_code)
    except Exception:
        logger.exception("could not remember the slot's new skin after a wear")
    if link.active_slot is not None and slot.number == link.active_slot:
        # Only the active slot is what the player wears in game. A failure
        # here must not turn a skin bonk.io applied into an error.
        try:
            if record_worn_skin(link.bonk_player.bonk_id, skin_code, WornSkinSource.WEAR):
                forget_user_skin(user)
        except Exception:
            logger.exception("could not record the worn skin after a wear")
    return None
