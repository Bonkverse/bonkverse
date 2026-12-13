"""The token broker: the one place that reads or writes stored bonk.io tokens.

Owns: handing out a usable bonk.io session token for an account link
(`usable_token`), refreshing it with the link's remember-me token through
login_auto.php when it has expired, storing what a login gives us
(`store_login`) or what the extension forwards (`store_session_token`), the
player's "Forget Wear token" choice (`forget_wear_token`,
`keep_wear_token_again`).
Does not own: the bonk.io calls (integrations/bonk_api.py), the password
login and its guards (login_attempts.py), or what Wear does with the token
(skins/views/wear.py).

RFC-0003 Part 2. A player types a bonk.io password once per account and
device; after that the link keeps bonk.io's remember-me token (the "Wear
token") and the broker swaps it for a fresh 24-hour session token whenever
an action needs one.

RFC-0007 phase 3 (owner, 2026-11-29/30): there's no "Keep me connected"
checkbox any more. Every login keeps the Wear token it brings, and the
freshest token always wins: a newer session token replaces the stored one,
a newer remember-me token replaces the stored one, and a login that brings
only a session token (bonk.io without "Remember me", a room code is none)
leaves a stored remember-me token alone. The only way to keep none is
"Forget Wear token" in Settings (REMEMBER_OPTED_OUT), which stops
remember-me tokens from every source until "Keep Wear token again"; session
tokens are still kept for their day. Measured with the lab
(2026-11-24, docs/bonk/login-rate-limit.md#remember-me-tokens):
login_auto.php doesn't count toward the login limit and doesn't rotate the
remember-me token, a second remember-me login doesn't cancel the first, and
login_clearauto.php revokes only the token it's given.

usable_token(link):
1. The stored session token if it's good for more than REFRESH_MARGIN.
   No bonk.io call.
2. Else, with an active remember-me token: one refresh per link at a time
   (a short Redis lock; others wait for it), login_auto.php, store the new
   token, its expiry, the active slot, XP, and queue the friend list from
   the answer. Return the new token.
3. login_auto.php says not_found: the remember-me token is marked revoked
   and deleted; ReconnectNeeded.
4. bonk.io is limiting us, or Bonkverse's login pause is on: Paused (with the
   seconds left). Nothing is marked revoked. During a login pause nothing is
   sent at all: a request during bonk.io's block seems to restart it.
5. bonk.io can't be reached: Unavailable.
6. No remember-me token: ReconnectNeeded (the password login).

Refreshes happen only when an action needs a token; nothing refreshes on a
schedule, so an idle account costs bonk.io nothing.

Tokens never appear in logs, task arguments, admin pages, API responses or
error messages.
"""

from __future__ import annotations

import logging
import math
import time
from contextlib import contextmanager

from django.core.cache import cache
from django.utils import timezone

from integrations.bonk_api import (
    LOGIN_AUTO_SCRIPT,
    BonkError,
    BonkLoginResult,
    get_client,
    rate_limit_cooldowns,
)

from .models import BonkAccountLink

logger = logging.getLogger(__name__)

# A stored session token closer than this to its expiry is refreshed first,
# so a wear never races the token running out on bonk.io's side.
REFRESH_MARGIN_SECONDS = 5 * 60
# Longest a refresh holds its link's lock: longer than the bonk.io (connect +
# read) timeout. Others asking for the same link wait up to this long.
REFRESH_LOCK_SECONDS = 15
REFRESH_WAIT_STEP = 0.25


class ReconnectNeeded(Exception):
    """Only the bonk.io password will do (no remember-me token, or bonk.io
    revoked it)."""


class Paused(Exception):
    """bonk.io is limiting Bonkverse; try again in `seconds`."""

    def __init__(self, seconds: int):
        super().__init__(f"paused for {seconds}s")
        self.seconds = seconds


class Unavailable(Exception):
    """bonk.io couldn't be reached."""


def active_link(request) -> BonkAccountLink | None:
    """The account link this browser acts as on bonk.io: the signed-in
    user's link to the bonk.io account the session last logged in to, else
    their most recently used link. None when they have none."""
    if not request.user.is_authenticated:
        return None
    from core.token_crypto import bonk_session

    links = BonkAccountLink.objects.select_related("bonk_player").filter(
        user=request.user, active=True
    )
    bonk_id = bonk_session(request).bonk_id
    if bonk_id is not None:
        link = links.filter(bonk_player__bonk_id=bonk_id).first()
        if link is not None:
            return link
    return links.order_by("-updated_at").first()


def link_for_account(user) -> BonkAccountLink | None:
    """The link to wear on for `user` without a browser (BonxBot's /equip):
    its most recently used active link. None when it has none."""
    return (
        BonkAccountLink.objects.select_related("bonk_player")
        .filter(user=user, active=True)
        .order_by("-updated_at")
        .first()
    )


def usable_token(link: BonkAccountLink, *, force_refresh: bool = False) -> str:
    """A bonk.io session token for `link` that bonk.io should accept.

    Args:
        link: The account link to act as.
        force_refresh: bonk.io refused the stored token before its expiry
            (`e: "token"`); refresh once instead of trusting it. Callers do
            this at most once per action, never in a loop.

    Raises:
        ReconnectNeeded, Paused, Unavailable.
    """
    if not force_refresh:
        token = _fresh_session_token(link)
        if token:
            return token
    if link.remember_token() is None:
        raise ReconnectNeeded
    with _refresh_lock(link.pk) as holder:
        if not holder:
            # Another request is refreshing this link; use what it stored.
            link.refresh_from_db()
            token = _fresh_session_token(link)
            if token:
                return token
            raise Paused(5)
        if force_refresh is False:
            # A refresh may have finished while we waited for the lock.
            link.refresh_from_db()
            token = _fresh_session_token(link)
            if token:
                return token
        return _refresh(link)


def store_login(link: BonkAccountLink, result: BonkLoginResult) -> None:
    """Store what a successful bonk.io login gave for `link`: the session
    token, its expiry, the active slot, and the remember-me token when the
    login brought one. The freshest token wins (module docstring).

    After "Forget Wear token" a remember-me token is never kept. A token
    that's replaced or dropped is never signed out on bonk.io (owner,
    2026-11-30): one the extension forwarded is also what logs that browser
    in on bonk.io, and one from a Bonkverse login simply lapses unused.
    """
    fields = _session_fields(result)
    if result.remember_token and link.remember_status != BonkAccountLink.REMEMBER_OPTED_OUT:
        fields.update(
            remember_token_encrypted=BonkAccountLink.encrypt_token(result.remember_token),
            remember_status=BonkAccountLink.REMEMBER_ACTIVE,
        )
    _update(link, **fields)


def remember_slot(link: BonkAccountLink, slot, skin_code: str) -> None:
    """After a Wear: `skin_code` is now in `slot` (if the slots are known)."""
    codes = link.slot_codes
    if not isinstance(codes, list) or len(codes) != 5:
        return
    codes = list(codes)
    codes[slot.number - 1] = skin_code
    _update(link, slot_codes=codes)


def store_session_token(link: BonkAccountLink, token: str) -> bool:
    """Keep a session token the extension forwarded for `link` (its `uid`
    already matched by the caller), if it lasts longer than the stored one.
    Not checked with bonk.io (owner, 2026-11-30): a bad one is refused at
    the next Wear, which then refreshes with the remember-me token or asks
    for the password. The active slot stays as it was. Returns whether it
    was kept."""
    expires_at = BonkAccountLink.expiry_for(token)
    if expires_at is None or expires_at <= timezone.now():
        return False
    if link.bonk_token() and link.token_expires_at and link.token_expires_at >= expires_at:
        return False
    _update(
        link,
        token_encrypted=BonkAccountLink.encrypt_token(token),
        token_expires_at=expires_at,
    )
    return True


def keeps_remember_token(link: BonkAccountLink, remember_token: str) -> bool:
    """Whether `remember_token` is the one `link` already keeps."""
    stored = link.remember_token()
    return stored is not None and stored == remember_token


def wear_token_opted_out(name: str) -> bool:
    """Whether the bonk.io account `name` chose "Forget Wear token": then a
    password login doesn't ask bonk.io for a remember-me token at all.
    Checked before the login, by the typed name."""
    from core.bonk.usernames import same_name

    linked = BonkAccountLink.objects.filter(
        bonk_player__username__iexact=name,
        remember_status=BonkAccountLink.REMEMBER_OPTED_OUT,
    ).values_list("bonk_player__username", flat=True)
    return any(same_name(each, name) for each in linked)


def forget_wear_token(link: BonkAccountLink) -> None:
    """Settings' "Forget Wear token": delete the remember-me token and keep
    none from now on (from a password login, the Wear popup or the
    extension) until `keep_wear_token_again`. Today's session token stays:
    Wear works until it expires.

    Bonkverse's copy only: it isn't signed out on bonk.io (owner,
    2026-11-30), because a token the extension forwarded is the one that
    logs that browser in on bonk.io ("Remember me")."""
    _update(
        link,
        remember_token_encrypted=None,
        remember_status=BonkAccountLink.REMEMBER_OPTED_OUT,
    )
    logger.info("Wear token forgotten | link=%s", link.pk)


def keep_wear_token_again(link: BonkAccountLink) -> None:
    """Undo "Forget Wear token": the next login (or the extension) keeps one."""
    if link.remember_status == BonkAccountLink.REMEMBER_OPTED_OUT:
        _update(link, remember_status=BonkAccountLink.REMEMBER_NONE)


def forget_remember_token(link: BonkAccountLink) -> None:
    """Revoke the link's remember-me token on bonk.io and delete it here,
    keeping the session token (revoke_bonk_remember_tokens, an operator's
    tool: the next login keeps one again, unlike "Forget Wear token")."""
    _revoke_stored_remember_token(link)
    status = (
        BonkAccountLink.REMEMBER_OPTED_OUT
        if link.remember_status == BonkAccountLink.REMEMBER_OPTED_OUT
        else BonkAccountLink.REMEMBER_NONE
    )
    _update(link, remember_token_encrypted=None, remember_status=status)


def connection(link: BonkAccountLink | None) -> dict:
    """What the settings page shows for a link's Wear token (no secrets).

    `state` is "remembered" (Wear works, refreshed when needed), "connected"
    (Wear works until `until`), or "disconnected" (Wear needs the password
    once). `opted_out`: the player chose "Forget Wear token".
    """
    if link is None:
        return {"state": "disconnected", "opted_out": False}
    opted_out = link.remember_status == BonkAccountLink.REMEMBER_OPTED_OUT
    base = {"username": link.bonk_player.username, "opted_out": opted_out}
    if link.remember_status == BonkAccountLink.REMEMBER_ACTIVE:
        return {"state": "remembered", **base}
    if link.bonk_token() and link.token_expires_at:
        return {"state": "connected", "until": link.token_expires_at, **base}
    return {"state": "disconnected", **base}


def wear_works(user) -> bool:
    """Whether Wear can act as `user` without its password: one of its links
    keeps a remember-me token, or a session token that hasn't expired."""
    for link in BonkAccountLink.objects.filter(user=user, active=True):
        if link.remember_status == BonkAccountLink.REMEMBER_ACTIVE or link.bonk_token():
            return True
    return False


def _fresh_session_token(link: BonkAccountLink) -> str | None:
    token = link.bonk_token()
    if token is None:
        return None
    if link.token_expires_at is not None:
        left = (link.token_expires_at - timezone.now()).total_seconds()
        if left < REFRESH_MARGIN_SECONDS:
            return None
    return token


def _refresh(link: BonkAccountLink) -> str:
    remember = link.remember_token()
    if remember is None:
        raise ReconnectNeeded
    result = get_client().login_auto(remember)
    if result.ok:
        _update(link, **_session_fields(result), last_refreshed_at=timezone.now())
        _after_refresh(link, result)
        logger.info("bonk.io connection refreshed | link=%s", link.pk)
        return result.token
    if result.error == BonkError.RATE_LIMITED:
        seconds = math.ceil(rate_limit_cooldowns.remaining(LOGIN_AUTO_SCRIPT)) or 60
        logger.info("bonk.io refresh paused | link=%s | retry_after=%s", link.pk, seconds)
        raise Paused(seconds)
    if result.error == BonkError.UNAVAILABLE:
        raise Unavailable
    # not_found (revoked by bonk.io), or a refusal we don't know: the token is
    # no good, and only the password will do.
    _update(link, remember_token_encrypted=None, remember_status=BonkAccountLink.REMEMBER_REVOKED)
    logger.info(
        "bonk.io refused the remember-me token; marked revoked | link=%s | bonk_error=%s",
        link.pk,
        result.bonk_error,
    )
    raise ReconnectNeeded


def _after_refresh(link: BonkAccountLink, result: BonkLoginResult) -> None:
    """What a refresh answer also gives us: the friend list and XP. A failure
    here never fails the refresh."""
    try:
        from players.services import queue_login_friends

        player = link.bonk_player
        if result.xp is not None:
            player.xp = result.xp
            player.xp_seen_at = timezone.now()
            player.save(update_fields=["xp", "xp_seen_at", "updated_at"])
        if result.friends is not None:
            queue_login_friends(link.pk, result.friends, result.requests)
    except Exception:
        logger.exception("could not store what a bonk.io refresh returned | link=%s", link.pk)


def _revoke_stored_remember_token(link: BonkAccountLink) -> None:
    remember = link.remember_token()
    if remember is None:
        return
    _revoke_remember_token(link, remember)


def _revoke_remember_token(link: BonkAccountLink, remember: str) -> None:
    result = get_client().clear_auto(remember)
    if not result.ok:
        # The stored copy is deleted anyway; bonk.io's copy lapses unused.
        logger.warning(
            "could not revoke a remember-me token on bonk.io | link=%s | error=%s",
            link.pk,
            result.error,
        )


def _session_fields(result: BonkLoginResult) -> dict:
    fields = {
        "token_encrypted": BonkAccountLink.encrypt_token(result.token),
        "token_expires_at": BonkAccountLink.expiry_for(result.token),
    }
    # A session token the extension forwarded comes without the login's
    # answer: the active slot stays as the last login left it.
    if result.active_slot is not None:
        fields["active_slot"] = result.active_slot.number
    if result.slot_codes is not None:
        fields["slot_codes"] = list(result.slot_codes)
        fields["slots_seen_at"] = timezone.now()
    return fields


def _update(link: BonkAccountLink, **fields) -> None:
    """Write `fields` to the row and to the in-memory link."""
    fields.setdefault("updated_at", timezone.now())
    BonkAccountLink.objects.filter(pk=link.pk).update(**fields)
    for name, value in fields.items():
        setattr(link, name, value)


@contextmanager
def _refresh_lock(link_id: int):
    """One refresh per link at a time, across workers (Redis SET NX).

    Yields True when this request holds the lock (or the cache is down), and
    False after waiting up to REFRESH_LOCK_SECONDS for another request's
    refresh to finish.
    """
    key = f"bonk_tokens:refresh:{link_id}"
    try:
        added = cache.add(key, 1, timeout=REFRESH_LOCK_SECONDS)
    except Exception:
        added = None
    if added is False:
        deadline = time.monotonic() + REFRESH_LOCK_SECONDS
        while time.monotonic() < deadline:
            time.sleep(REFRESH_WAIT_STEP)
            try:
                if cache.get(key) is None:
                    break
            except Exception:
                break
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
