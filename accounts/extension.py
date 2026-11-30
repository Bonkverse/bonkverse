"""The Bonkverse extension's sign-in (RFC-0007 phase 3, ADR 0029).

Owns: making the extension's key (`ExtensionToken`) from a bonk.io token
(`exchange_remember_token`, `exchange_session_token`), from a code the
connect page hands over (`make_connect_code`, `redeem_connect_code`) or
from the group main's key (`key_for_alt`); taking newer bonk.io tokens from
a keyed extension (`store_tokens`); finding the account behind a key
(`authenticate`), what the extension may know about it (`me`), and taking
keys away (`revoke`, `revoke_from_settings`), plus what Settings lists
(`settings_card`).
Does not own: the HTTP side (public_api/views/extension.py), bonk.io calls
(integrations/bonk_api.py), stored bonk.io tokens (bonk_tokens.py) or Wear
(skins/wearing.py).

Owner decisions (2026-11-28/30):
- Automatic from any bonk.io login on that browser. With "Remember me" the
  extension sends bonk.io's remember-me token and the site checks it with
  login_auto.php; without it, the login's session token, which the site
  checks with one friends.php call (measured 2026-11-30: bonk.io accepts a
  player's session token from Bonkverse's server) and then trusts its
  `un`/`uid`. Neither counts toward bonk.io's login limit. The tokens are
  kept for Wear (the freshest wins; bonk_tokens.py).
- With a key, newer tokens go to `store_tokens` without a new key: a session
  token whose `uid` matches is kept without asking bonk.io; a remember-me
  token not seen before is checked once with login_auto.php.
- Alts follow a linked main: the group main's key on an install gets keys
  for the group's other accounts on that install (never the reverse).
- Otherwise the player connects on the site: signed in there by the
  account's own proof, or its group main's (a room code alone doesn't
  count), the connect page makes a one-time code (10 minutes, once, stored
  as an HMAC: the Discord link's rules, ADR 0028) and hands it to the
  extension, by itself; the extension also asks for one in the background
  (`/extension/connect/code/`) before opening the page.
- The extension only recognizes the account. It never moves accounts
  between groups or takes one back from another group: that stays with a
  sign-in on the site, which can tell whose browser it is.
- A key may identify its account and wear skins on it (with the account's
  stored bonk.io token and the site's Wear limits).

A key is 32 random bytes ("bvx_" + URL-safe base64), stored as SHA-256:
long enough that a plain hash is safe, and the lookup is one indexed query.
"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import logging
import math
import secrets
import time
from dataclasses import dataclass
from collections.abc import Callable
from datetime import timedelta

from django.conf import settings

from core.bonk.tokens import token_expiry, token_identity
from core.bonk.usernames import BonkUsername, InvalidUsername, same_name
from django.db import models, transaction
from django.utils import timezone

from integrations.bonk_api import (
    FRIENDS_SCRIPT,
    LOGIN_AUTO_SCRIPT,
    BonkError,
    BonkLoginResult,
    get_client,
    rate_limit_cooldowns,
)

from . import bonk_tokens, groups
from .devices import label_for
from .events import log_event
from .models import BonkAccountLink, BonkUser, ExtensionConnectCode, ExtensionToken
from .sign_in import ProtectedSiteAccount, link_bonk_player, site_account_for

logger = logging.getLogger(__name__)

KEY_PREFIX = "bvx_"
KEY_BYTES = 32
CODE_MINUTES = 10
CODE_LENGTH = 8
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L
# BONK: remember-me tokens seen so far are 40-64 characters; anything far
# outside that isn't one, and isn't worth a bonk.io call.
REMEMBER_TOKEN_MIN = 16
REMEMBER_TOKEN_MAX = 256
# A session token with less than this left isn't worth a bonk.io call.
SESSION_TOKEN_MARGIN_SECONDS = 60
# BONK: session tokens last about a day (measured 2026-11-10). One that says
# it lasts longer than this isn't bonk.io's: refused, so a made-up token sent
# to token/ (which doesn't ask bonk.io) can't outlast every real one.
SESSION_TOKEN_MAX_SECONDS = 3 * 24 * 3600
# How often a key's "last used" is written: often enough for Settings.
TOUCH_EVERY = timedelta(minutes=5)
# A key nobody used for this long stops working (a lost or forgotten
# browser); the extension then signs in again by itself or asks.
KEY_IDLE_DAYS = 90
# How long a sign-out mark holds against bonk.io's remember-me token.
SIGN_OUT_DAYS = 365
# Live keys one account may have; signing in past it ends the oldest.
MAX_LIVE_KEYS = 20


class ExtensionProblem(Exception):
    """Why the extension can't be signed in; `code` and `status` are for the API."""

    def __init__(self, code: str, status: int, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message
        self.retry_after = retry_after


@dataclass
class Issued:
    key: str  # given to the extension once; only its hash is stored
    token: ExtensionToken


@dataclass
class NewCode:
    code: str  # "ABCD-2345"
    expires_at: object


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _install_id(value) -> str:
    """The extension's install id: up to 64 letters, digits, - and _."""
    text = value if isinstance(value, str) else ""
    return (
        text
        if 8 <= len(text) <= 64
        and all(ch.isalnum() or ch in "-_" for ch in text)
        and text.isascii()
        else ""
    )


def _require_install_id(value) -> str:
    install_id = _install_id(value)
    if not install_id:
        raise ExtensionProblem("invalid_install_id", 400, "Update the Bonkverse extension.")
    return install_id


def _signed_out() -> ExtensionProblem:
    return ExtensionProblem(
        "signed_out", 403, "You signed out here. Connect again on Bonkverse to sign back in."
    )


def _issue(
    user: BonkUser, source: str, user_agent: str, install_id: str, *, typed: bool = False
) -> Issued:
    key = KEY_PREFIX + secrets.token_urlsafe(KEY_BYTES)
    now = timezone.now()
    with transaction.atomic():
        # One sign-in at a time per account, so two at once from the same
        # install can't both keep a key, and a sign-out (which takes the
        # same lock) can't slip between the check below and the delete.
        BonkUser.objects.select_for_update().get(pk=user.pk)
        mine = ExtensionToken.objects.filter(user=user)
        if (
            source == ExtensionToken.BONK_REMEMBER
            and not typed
            and mine.filter(install_id=install_id, signed_out=True).exists()
        ):
            raise _signed_out()
        # The same install signing in again (cleared storage, a new sign-in
        # after one ended) replaces its own old rows, sign-out mark
        # included; never another device's.
        mine.filter(install_id=install_id).delete()
        if source == ExtensionToken.SITE_CONNECT or typed:
            # The connect page, or a bonk.io password typed with "Remember
            # me": the person at this browser asked to sign in. Any sign-out
            # mark on the install ends, whichever account made it.
            ExtensionToken.objects.filter(install_id=install_id, signed_out=True).delete()
        # Keys idle past KEY_IDLE_DAYS no longer work: end them, so they don't
        # count toward MAX_LIVE_KEYS.
        cutoff = now - timedelta(days=KEY_IDLE_DAYS)
        mine.filter(revoked_at__isnull=True, created_at__lt=cutoff).filter(
            models.Q(last_used_at__isnull=True) | models.Q(last_used_at__lt=cutoff)
        ).update(revoked_at=now)
        # Ended keys stay a while for the record, then go. A sign-out mark
        # stays until that install signs in through the connect page.
        mine.filter(revoked_at__lt=cutoff, signed_out=False).delete()
        mine.filter(revoked_at__lt=now - timedelta(days=SIGN_OUT_DAYS)).delete()
        live = list(
            mine.filter(revoked_at__isnull=True)
            .order_by("-created_at")
            .values_list("pk", flat=True)
        )
        if len(live) >= MAX_LIVE_KEYS:
            ExtensionToken.objects.filter(pk__in=live[MAX_LIVE_KEYS - 1 :]).update(revoked_at=now)
        token = ExtensionToken.objects.create(
            user=user,
            token_hash=_key_hash(key),
            source=source,
            label=label_for(user_agent)[:80],
            install_id=install_id,
        )
    log_event(user, "extension_connected", source=source)
    return Issued(key=key, token=token)


# ── Automatic: bonk.io's remember-me token ───────────────────────────


def exchange_remember_token(
    remember_token: str,
    *,
    user_agent: str = "",
    install_id: str = "",
    typed: bool = False,
    spend_budget: Callable[[], int | None] = lambda: None,
) -> Issued:
    """A key for the bonk.io account a remember-me token belongs to.

    `typed`: the extension saw the token in the answer to a password the
    person just typed on bonk.io (login_legacy.php), not in bonk's own
    automatic login or storage. That's someone asking to sign in, so it
    signs a signed-out install back in, like the connect page. The site
    can't check it: the sign-out hold stops the extension signing itself
    back in, and was never a lock against the person at the browser (ADR
    0029).

    login_auto.php tells us whose token it is. The site account is found or
    made the way a password login does (`site_account_for`), linked to that
    bonk.io account without counting as a password sign-in, and keeps the
    remember-me token for Wear (the token broker).

    Raises:
        ExtensionProblem: no install id (invalid_install_id), the person
            signed this install out (signed_out: only the connect page or a
            typed bonk.io password signs it back in), not a token (invalid_remember_token), the site-wide
            cap on sign-ins is spent (busy, with retry_after), bonk.io
            didn't accept it (remember_token_rejected), bonk.io is limiting
            Bonkverse (paused, with retry_after), bonk.io can't be reached
            (unavailable), or the name belongs to a protected site account
            (protected_account).
    """
    install_id = _require_install_id(install_id)
    token = (remember_token or "").strip()
    if not (REMEMBER_TOKEN_MIN <= len(token) <= REMEMBER_TOKEN_MAX) or not token.isprintable():
        raise ExtensionProblem(
            "invalid_remember_token", 400, "That isn't a bonk.io remember-me token."
        )
    # Counted only now, once the request is well formed: junk can't use up
    # the site-wide cap on login_auto.php calls.
    # A signed-out install is refused before bonk.io is asked (install ids
    # are random, so this only ever matches that install).
    if not typed and ExtensionToken.objects.filter(install_id=install_id, signed_out=True).exists():
        raise _signed_out()
    # During bonk.io's pause nothing is sent, so nothing is spent either.
    if rate_limit_cooldowns.remaining(LOGIN_AUTO_SCRIPT) > 0:
        raise _login_problem(BonkError.RATE_LIMITED)
    wait = spend_budget()
    if wait:
        raise ExtensionProblem(
            "busy", 503, "Lots of people are signing in. Try again soon.", retry_after=wait
        )
    result = get_client().login_auto(token)
    if not result.ok:
        raise _login_problem(result.error)
    if result.username is None or result.bonk_id is None:
        raise ExtensionProblem("rejected", 502, "bonk.io didn't say whose account that is.")
    if staff_only() and not _staff_named(result.username.value):
        # Checked before site_account_for, which would make an account.
        raise _not_open()
    try:
        user = site_account_for(result.username, result.bonk_id)
    except ProtectedSiteAccount as refusal:
        raise ExtensionProblem("protected_account", 403, str(refusal)) from refusal
    # BONK: login_auto.php never sends a new remember-me token; keep the one
    # the extension gave us, so Wear can refresh with it later (unless the
    # player chose "Forget Wear token": bonk_tokens.store_login).
    link_bonk_player(user, dataclasses.replace(result, remember_token=token), proof=False)
    return _issue(user, ExtensionToken.BONK_REMEMBER, user_agent, install_id, typed=typed)


def _readable_session_token(session_token) -> tuple[str, BonkUsername, int]:
    """The token, the name and the account id it says it's for, if it can be
    one: more than a minute left, and no more than bonk.io ever gives;
    else invalid_session_token."""
    token = (session_token or "").strip() if isinstance(session_token, str) else ""
    identity = token_identity(token)
    exp = token_expiry(token)
    now = time.time()
    if (
        identity is not None
        and exp is not None
        and now + SESSION_TOKEN_MARGIN_SECONDS < exp <= now + SESSION_TOKEN_MAX_SECONDS
    ):
        try:
            return token, BonkUsername(identity[0]), identity[1]
        except InvalidUsername:
            pass
    raise ExtensionProblem("invalid_session_token", 400, "That isn't a bonk.io session token.")


def exchange_session_token(
    session_token: str,
    *,
    user_agent: str = "",
    install_id: str = "",
    typed: bool = False,
    spend_budget: Callable[[], int | None] = lambda: None,
) -> Issued:
    """A key for the bonk.io account a session token belongs to: the token
    from any bonk.io login, with or without "Remember me".

    The token says whose it is (`un`, `uid`), but only bonk.io can tell it's
    real: one friends.php call (not a login; no login budget) that bonk.io
    accepts proves it, and then its name and id are trusted. The account is
    found or made, recognized (`link_bonk_player(proof=False)`) and keeps the
    token for Wear for its day. `typed`, the sign-out hold, the site-wide cap
    and staff-only mode work as in `exchange_remember_token`.

    Raises:
        ExtensionProblem: invalid_install_id, signed_out,
            invalid_session_token (unreadable, or about to expire), busy,
            session_token_rejected (bonk.io refused it), paused, unavailable,
            rejected, protected_account.
    """
    install_id = _require_install_id(install_id)
    token, username, bonk_id = _readable_session_token(session_token)
    if not typed and ExtensionToken.objects.filter(install_id=install_id, signed_out=True).exists():
        raise _signed_out()
    if rate_limit_cooldowns.remaining(FRIENDS_SCRIPT) > 0:
        raise _login_problem(BonkError.RATE_LIMITED, script=FRIENDS_SCRIPT)
    wait = spend_budget()
    if wait:
        raise ExtensionProblem(
            "busy", 503, "Lots of people are signing in. Try again soon.", retry_after=wait
        )
    answer = get_client().get_friends(token)
    if not answer.ok:
        raise _login_problem(answer.error, script=FRIENDS_SCRIPT)
    if staff_only() and not _staff_named(username.value):
        raise _not_open()
    try:
        user = site_account_for(username, bonk_id)
    except ProtectedSiteAccount as refusal:
        raise ExtensionProblem("protected_account", 403, str(refusal)) from refusal
    link_bonk_player(
        user, BonkLoginResult(ok=True, token=token, username=username, bonk_id=bonk_id), proof=False
    )
    return _issue(user, ExtensionToken.BONK_REMEMBER, user_agent, install_id, typed=typed)


def _login_problem(error, *, script: str = LOGIN_AUTO_SCRIPT) -> ExtensionProblem:
    if error == BonkError.NOT_FOUND:
        return ExtensionProblem(
            "remember_token_rejected",
            401,
            "bonk.io doesn't know that token. Sign in on bonk.io again.",
        )
    if error == BonkError.TOKEN_REJECTED:
        return ExtensionProblem(
            "session_token_rejected",
            401,
            "bonk.io didn't accept that token. Sign in on bonk.io again.",
        )
    if error == BonkError.RATE_LIMITED:
        wait = math.ceil(rate_limit_cooldowns.remaining(script)) or 60
        return ExtensionProblem("paused", 503, "bonk.io is busy. Try again soon.", retry_after=wait)
    if error == BonkError.UNAVAILABLE:
        return ExtensionProblem("unavailable", 502, "bonk.io can't be reached right now.")
    return ExtensionProblem("rejected", 502, "bonk.io didn't accept that token.")


# ── With a key: newer bonk.io tokens, and the alts' keys ─────────────


def store_tokens(
    key: ExtensionToken,
    *,
    session_token: str | None = None,
    remember_token: str | None = None,
    spend_budget: Callable[[], int | None] = lambda: None,
) -> dict:
    """bonk.io gave the extension newer tokens for its key's account: keep
    them for Wear (the freshest wins; bonk_tokens.py). No new key.

    A session token isn't checked with bonk.io (owner, 2026-11-30): its
    `uid` must be one of the key's account's linked bonk.io accounts, and it
    must last longer than the stored one; a bad one is refused at the next
    Wear. A remember-me token the account doesn't keep yet is checked once
    with login_auto.php (it can't be read like a session token), and must be
    for that account. Returns what was kept.

    Raises:
        ExtensionProblem: invalid_session_token, invalid_remember_token,
            wrong_account (409: another bonk.io account's token), and for a
            remember-me token the bonk.io answers `exchange_remember_token`
            gives (remember_token_rejected, busy, paused, unavailable,
            rejected).
    """
    links = BonkAccountLink.objects.select_related("bonk_player").filter(user=key.user)
    kept = {"session_token": False, "remember_token": False}
    if session_token is not None:
        token, _name, bonk_id = _readable_session_token(session_token)
        link = links.filter(bonk_player__bonk_id=bonk_id).first()
        if link is None:
            raise _wrong_account()
        kept["session_token"] = bonk_tokens.store_session_token(link, token)
    if remember_token is not None:
        token = _readable_remember_token(remember_token)
        if not any(bonk_tokens.keeps_remember_token(link, token) for link in links):
            result = _checked_remember_token(token, spend_budget)
            link = links.filter(bonk_player__bonk_id=result.bonk_id).first()
            if link is None:
                raise _wrong_account()
            bonk_tokens.store_login(link, dataclasses.replace(result, remember_token=token))
            kept["remember_token"] = True
    return kept


def _readable_remember_token(remember_token) -> str:
    token = (remember_token or "").strip() if isinstance(remember_token, str) else ""
    if not (REMEMBER_TOKEN_MIN <= len(token) <= REMEMBER_TOKEN_MAX) or not token.isprintable():
        raise ExtensionProblem(
            "invalid_remember_token", 400, "That isn't a bonk.io remember-me token."
        )
    return token


def _checked_remember_token(token: str, spend_budget) -> BonkLoginResult:
    if rate_limit_cooldowns.remaining(LOGIN_AUTO_SCRIPT) > 0:
        raise _login_problem(BonkError.RATE_LIMITED)
    wait = spend_budget()
    if wait:
        raise ExtensionProblem(
            "busy", 503, "Lots of people are signing in. Try again soon.", retry_after=wait
        )
    result = get_client().login_auto(token)
    if not result.ok:
        raise _login_problem(result.error)
    if result.username is None or result.bonk_id is None:
        raise ExtensionProblem("rejected", 502, "bonk.io didn't say whose account that is.")
    return result


def _wrong_account() -> ExtensionProblem:
    return ExtensionProblem(
        "wrong_account", 409, "That bonk.io token is for another account. Sign in again."
    )


def key_for_alt(main_key: ExtensionToken, name: str, *, user_agent: str = "") -> Issued:
    """Alts follow a linked main (owner, 2026-11-30): the group main's key
    gets a key, on the same install, for another account in its group, the
    one now playing on bonk.io. Never the reverse: an alt's key (or a key
    from an ungrouped account) gets nothing, so an account someone shared
    can't reach the person's other accounts.

    An alt signed out on this install stays signed out (only a typed bonk.io
    password or the connect page signs it back in). The alt's key doesn't
    end when the main's does.

    Raises:
        ExtensionProblem: not_main (403), not_in_group (404),
            invalid_install_id (a key from before install ids), signed_out,
            not_found (staff-only mode and the alt isn't open).
    """
    main = main_key.user
    group = main.account_group if main.account_group_id else None
    if group is None or group.main_id != main.pk:
        raise ExtensionProblem(
            "not_main", 403, "Only your main account's key can link your other accounts."
        )
    install_id = _require_install_id(main_key.install_id)
    alt = next(
        (
            member
            for member in groups.members(main)
            if member.pk != main.pk and same_name(member.username, name or "")
        ),
        None,
    )
    if alt is None:
        raise ExtensionProblem("not_in_group", 404, "That account isn't one of yours on Bonkverse.")
    if not open_to(alt):
        raise _not_open()
    if ExtensionToken.objects.filter(user=alt, install_id=install_id, signed_out=True).exists():
        raise _signed_out()
    return _issue(alt, ExtensionToken.FROM_MAIN, user_agent, install_id)


# ── On the site: the connect code ────────────────────────────────────


def _normalize(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _code_hash(code: str) -> str:
    return hmac.new(
        settings.SECRET_KEY.encode(),
        f"extension-connect:{_normalize(code)}".encode(),
        hashlib.sha256,
    ).hexdigest()


def signed_in_by_own_proof(request, account: BonkUser | None = None) -> bool:
    """Whether `account` (default: the active one) is signed in on this
    browser and proved itself (password, remember-me, trusted browser, or
    unlocked by its group's main), not just a room code (ADR 0026)."""
    if not request.user.is_authenticated:
        return False
    account = account or request.user
    return account.pk in groups.signed_in_ids(request) and account.pk not in groups.code_only_ids(
        request
    )


def proven_here(request, account: BonkUser) -> bool:
    """Whether `account` may be linked to the extension from this browser:
    signed in here by its own proof, or its group's main is (owner,
    2026-11-30: "the account or its main"). The main proved the person;
    their alts are theirs, whichever way each was added."""
    if signed_in_by_own_proof(request, account):
        return True
    group = account.account_group if account.account_group_id else None
    if group is None or group.main_id == account.pk:
        return False
    return signed_in_by_own_proof(request, BonkUser(pk=group.main_id))


def connect_target(request, name: str | None) -> BonkUser | None:
    """The account the connect page connects. The extension asks for the
    one playing on bonk.io (`?account=`), which may be another account in
    this browser's account menu than the active one, or an account in the
    group of a main signed in here by its own proof; None when it's neither.
    Without a name: the active account."""
    if not name:
        return request.user
    ids = set(groups.signed_in_ids(request))
    for account in BonkUser.objects.filter(pk__in=list(ids)).select_related("account_group"):
        group = account.account_group if account.account_group_id else None
        if group and group.main_id == account.pk and signed_in_by_own_proof(request, account):
            ids |= set(
                BonkUser.objects.filter(account_group_id=group.pk).values_list("pk", flat=True)
            )
    for account in BonkUser.objects.filter(pk__in=list(ids)).select_related("account_group"):
        if same_name(account.username, name):
            return account
    return None


def make_connect_code(request, account: BonkUser | None = None) -> NewCode:
    """A code the connect page hands to the extension on this browser, for
    `account` (default: the active one; else one signed in on this
    browser). The account's earlier unused codes stop working.

    Raises:
        groups.NotAllowed: neither it nor its group's main is signed in here
            by its own proof (a room code alone doesn't count).
    """
    account = account or request.user
    if not proven_here(request, account):
        raise groups.NotAllowed("Sign in with your password (or on a trusted browser) first.")
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    expires_at = timezone.now() + timedelta(minutes=CODE_MINUTES)
    with transaction.atomic():
        # Locks the account row so two codes made at once can't both survive.
        BonkUser.objects.select_for_update().get(pk=account.pk)
        ExtensionConnectCode.objects.filter(account=account).delete()
        ExtensionConnectCode.objects.filter(expires_at__lt=timezone.now()).delete()
        ExtensionConnectCode.objects.create(
            account=account, code_hash=_code_hash(code), expires_at=expires_at
        )
    log_event(account, "extension_code_made")
    return NewCode(code=f"{code[:4]}-{code[4:]}", expires_at=expires_at)


def staff_only() -> bool:
    """The sign-in is on for staff accounts only (EXTENSION_API_ENABLED=staff)."""
    return settings.EXTENSION_API_ENABLED and settings.EXTENSION_API_MODE == "staff"


def open_to(user) -> bool:
    """Whether the extension sign-in is on for this account: off for
    everyone, on for everyone, or (staff_only) for staff accounts and the
    other accounts in a staff account's group (so staff can try it with
    their alts)."""
    if not settings.EXTENSION_API_ENABLED:
        return False
    if not staff_only():
        return True
    if user is None or not getattr(user, "pk", None):
        return False
    if user.is_staff:
        return True
    group = user.account_group if user.account_group_id else None
    return bool(group and BonkUser.objects.filter(pk=group.main_id, is_staff=True).exists())


def _staff_named(name: str) -> bool:
    return any(
        same_name(user.username, name) and open_to(user)
        for user in BonkUser.objects.filter(username__iexact=name).select_related("account_group")
    )


def _not_open() -> ExtensionProblem:
    # The same answer as the sign-in being off, so the extension waits.
    return ExtensionProblem("not_found", 404, "Not found.")


def redeem_connect_code(code: str, *, user_agent: str = "", install_id: str = "") -> Issued:
    """Use a connect code: a key for the account that made it. Signs the
    install back in after a sign-out.

    Raises:
        ExtensionProblem: invalid_install_id, invalid_code or code_expired.
    """
    install_id = _require_install_id(install_id)
    if len(_normalize(code)) != CODE_LENGTH:
        raise ExtensionProblem("invalid_code", 400, "That isn't a Bonkverse code.")
    now = timezone.now()
    code_hash = _code_hash(code)
    with transaction.atomic():
        # The account row first, then the code: the same order as
        # make_connect_code, so making and using a code at once can't deadlock.
        account_id = (
            ExtensionConnectCode.objects.filter(code_hash=code_hash)
            .values_list("account_id", flat=True)
            .first()
        )
        if account_id is not None:
            BonkUser.objects.select_for_update().get(pk=account_id)
        found = (
            ExtensionConnectCode.objects.select_for_update(of=("self",))
            .select_related("account")
            .filter(code_hash=code_hash)
            .first()
        )
        if found is None or found.used_at is not None:
            raise ExtensionProblem(
                "invalid_code", 400, "That code doesn't work. Connect again on Bonkverse."
            )
        if found.expires_at <= now:
            raise ExtensionProblem(
                "code_expired", 410, "That code has expired. Connect again on Bonkverse."
            )
        found.used_at = now
        found.save(update_fields=["used_at"])
        if not open_to(found.account):
            raise _not_open()
        return _issue(found.account, ExtensionToken.SITE_CONNECT, user_agent, install_id)


# ── Using a key ──────────────────────────────────────────────────────


def authenticate(key: str) -> ExtensionToken | None:
    """The live key behind an `Authorization: Bearer bvx_…` value, or None.
    Writes "last used" at most every TOUCH_EVERY."""
    key = (key or "").strip()
    if not key.startswith(KEY_PREFIX) or len(key) > 100:
        return None
    token = (
        ExtensionToken.objects.select_related("user")
        .filter(token_hash=_key_hash(key), revoked_at__isnull=True)
        .first()
    )
    if token is None:
        return None
    now = timezone.now()
    if _idle(token, now):
        return None
    if token.last_used_at is None or now - token.last_used_at > TOUCH_EVERY:
        ExtensionToken.objects.filter(pk=token.pk).update(last_used_at=now)
    return token


def _idle(token: ExtensionToken, now) -> bool:
    return now - (token.last_used_at or token.created_at) > timedelta(days=KEY_IDLE_DAYS)


def me(token: ExtensionToken) -> dict:
    """What the extension may know: its account, whether Wear works on it,
    and the person's other accounts only where the site would show them
    anyway: to the group's main, or when the group shows "Also plays as…".
    A key from an alt (say, an account someone shared) doesn't reveal the
    person's other accounts."""
    user = token.user
    group = user.account_group if user.account_group_id else None
    shows_group = group is not None and (group.main_id == user.pk or group.show_on_profiles)
    names = [member.username for member in groups.members(user)] if shows_group else []
    main = group.main.username if shows_group and group.main_id else user.username
    wear_works = bonk_tokens.wear_works(user)
    return {
        "account": user.username,
        "main": main,
        "group": names or [user.username],
        # "works", or "needs_password": the one set of words (owner, 2026-11-29).
        "wear": "works" if wear_works else "needs_password",
        # Extension builds from before BonkverseExtension#37 read this.
        "connected_for_wear": wear_works,
        "source": token.source,
    }


def _sign_out(user_id: int, *, pk: int) -> int:
    """End one of the account's live keys and mark its install signed out,
    under the account lock _issue takes. Returns how many keys ended."""
    with transaction.atomic():
        BonkUser.objects.select_for_update().filter(pk=user_id).first()
        return ExtensionToken.objects.filter(
            pk=pk, user_id=user_id, revoked_at__isnull=True
        ).update(revoked_at=timezone.now(), signed_out=True)


def revoke(token: ExtensionToken) -> None:
    """The extension signed out: its key stops working, and neither bonk.io's
    automatic login nor the main's key signs this install back in."""
    _sign_out(token.user_id, pk=token.pk)
    log_event(token.user, "extension_signed_out")


# ── Settings ─────────────────────────────────────────────────────────


def settings_card(request) -> dict | None:
    """The extensions signed in to this account, for Settings. None while
    the extension sign-in is off (settings.EXTENSION_API_ENABLED)."""
    if not open_to(request.user):
        return None
    rows = [
        row
        for row in ExtensionToken.objects.filter(
            user=request.user, revoked_at__isnull=True
        ).order_by("-created_at")
        if not _idle(row, timezone.now())
    ]
    return {
        "tokens": [
            {
                "id": row.pk,
                "label": row.label or "A browser",
                "source": row.get_source_display(),
                "created_at": row.created_at,
                "last_used_at": row.last_used_at,
            }
            for row in rows
        ],
    }


def revoke_from_settings(request, token_id: int) -> bool:
    """Sign one of this account's extensions out, for good: bonk.io's
    remember-me token won't sign that install back in (the connect page
    can). False if it isn't theirs."""
    changed = _sign_out(request.user.pk, pk=token_id)
    if changed:
        log_event(request.user, "extension_removed")
    return bool(changed)
