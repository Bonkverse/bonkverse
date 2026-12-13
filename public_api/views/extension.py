"""The Bonkverse extension's API (/api/ext/v1/, RFC-0007 phase 3, ADR 0029).

Owns: what each endpoint takes and answers; the key check
(`Authorization: Bearer bvx_…`), rate limits and the public API's envelope.
Does not own: making or checking keys (accounts/extension.py) or Wear
(skins/wearing.py).

    POST session/   {remember_token | session_token, install_id, typed?}  → {key, …me}   (no key needed)
    POST connect/   {code, install_id}                                   → {key, …me}   (no key needed)

`install_id` is a random id the extension keeps for its install (8-64 of
A-Z a-z 0-9 - _): the same install signing in again replaces its own key.
`session/` takes the remember-me token when bonk.io gave one (checked with
login_auto.php), else the login's session token (checked with friends.php).
    GET  me/                                        → {account, main, group, wear, connected_for_wear, source}
    POST token/   {session_token?, remember_token?} → {kept: {session_token, remember_token}, …me}
    POST alt/     {account}                         → {key, …me}   (the group main's key only)
    POST wear/    {skin_id, slot?}                  → {account, slot, skin_id}
    POST signout/                                   → {}

`wear` is "works" or "needs_password"; `connected_for_wear` is the same as a
boolean, for extension builds from before BonkverseExtension#37.

The extension's background script calls these with the extension's host
permission, so no cookies or CSRF tokens are involved (csrf_exempt). Only
Bonkverse's own sites get CORS headers, as on every route; a web page
elsewhere can't read the answers, and every answer worth having needs a key.

Errors: not_found 404 (the extension sign-in is off), unauthorized 401 (no
or bad key), method_not_allowed 405, rate_limited 429; session and
connect: invalid_install_id 400; session: invalid_remember_token 400,
invalid_session_token 400, remember_token_rejected 401,
session_token_rejected 401, protected_account 403, signed_out 403 (the
person signed this install out: only a typed bonk.io password or the connect
page signs it back in; the extension remembers it and stops calling), busy
503 (+ retry_after: the site-wide cap on sign-ins is spent), paused 503
(+ retry_after), unavailable 502, rejected 502; token: invalid_session_token
400, invalid_remember_token 400, wrong_account 409, and session's bonk.io
answers for a new remember-me token; alt: not_main 403, not_in_group 404,
signed_out 403, invalid_install_id 400; connect: invalid_code 400,
code_expired 410; wear: invalid_skin 400, invalid_slot 400, skin_not_found
404, not_connected 409, wear_in_progress 429, rate_limited 429/503
(+ retry_after), avatar_too_big 422, unavailable 502, rejected 502.
"""

import functools
import json
import logging

from django.conf import settings
from django.views.decorators.csrf import csrf_exempt

from accounts.services import (
    ExtensionProblem,
    bonk_link_for_account,
    extension_me,
    log_event,
    authenticate_extension,
    extension_open_to,
    exchange_remember_token,
    exchange_session_token,
    extension_key_for_alt,
    redeem_extension_code,
    revoke_extension,
    store_extension_tokens,
)
from core.bonk import AvatarSlot
from core.ratelimits import hit, limit
from skins.models import Skin
from skins.services import wearing

from ..responses import fail, ok
from .wear_errors import wear_refused

logger = logging.getLogger(__name__)


def extension_endpoint(*methods, keyed=True, tier="extension"):
    """Feature switch, rate limit, allowed methods and (when `keyed`) the
    extension key for an endpoint. Keyed views get the key as `token`."""

    def decorator(view):
        @functools.wraps(view)
        def switched(request, *args, **kwargs):
            # Outermost: while the sign-in is off, nothing counts or answers.
            if not settings.EXTENSION_API_ENABLED:
                return fail("not_found", 404)
            return wrapped(request, *args, **kwargs)

        @limit(tier)
        @functools.wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.method not in methods:
                return fail("method_not_allowed", 405)
            if keyed:
                header = request.headers.get("Authorization", "")
                token = authenticate_extension(header.removeprefix("Bearer ").strip())
                if token is None:
                    return fail("unauthorized", 401, auth="bonkverse")
                if not extension_open_to(token.user):
                    return fail("not_found", 404)
                kwargs["token"] = token
            return view(request, *args, **kwargs)

        # Read by `manage.py audit_rate_limits`, like a @limit view's.
        switched.rate_limit_tier = wrapped.rate_limit_tier
        switched.rate_limit_method = wrapped.rate_limit_method
        switched.rate_limit_key = wrapped.rate_limit_key
        return csrf_exempt(switched)  # called by the extension with a key, never cookies

    return decorator


def _json_body(request) -> dict:
    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return {}
    return body if isinstance(body, dict) else {}


def _problem(problem: ExtensionProblem):
    extra = {"retry_after": problem.retry_after} if problem.retry_after else {}
    return fail(problem.code, problem.status, **extra)


def _signed_in(issued) -> object:
    data = {"key": issued.key, **extension_me(issued.token)}
    return ok(data, status=201)


def _site_budget(request):
    """One counter for the whole site's bonk.io token checks, spent just
    before bonk.io is asked."""
    return lambda: hit(request, "extension_signin_all", group="extension_session", key="everyone")


@extension_endpoint("POST", keyed=False, tier="extension_signin")
def session(request):
    """The extension saw a bonk.io login: a key for that account, from the
    remember-me token when there is one, else the session token."""
    body = _json_body(request)
    remember_token = body.get("remember_token")
    session_token = body.get("session_token")
    common = {
        "user_agent": request.headers.get("User-Agent", ""),
        "install_id": body.get("install_id", ""),
        "typed": body.get("typed") is True,
        "spend_budget": _site_budget(request),
    }
    try:
        if isinstance(remember_token, str):
            issued = exchange_remember_token(remember_token, **common)
        elif isinstance(session_token, str):
            issued = exchange_session_token(session_token, **common)
        else:
            return fail("invalid_remember_token", 400)
    except ExtensionProblem as problem:
        return _problem(problem)
    return _signed_in(issued)


@extension_endpoint("POST", keyed=False, tier="extension_signin")
def connect(request):
    """The connect page handed the extension a code: a key for its account."""
    body = _json_body(request)
    code = body.get("code")
    if not isinstance(code, str):
        return fail("invalid_code", 400)
    try:
        issued = redeem_extension_code(
            code,
            user_agent=request.headers.get("User-Agent", ""),
            install_id=body.get("install_id", ""),
        )
    except ExtensionProblem as problem:
        return _problem(problem)
    return _signed_in(issued)


@extension_endpoint("GET")
def me(request, token):
    return ok(extension_me(token))


@extension_endpoint("POST")
def tokens(request, token):
    """bonk.io gave the extension newer tokens for its key's account: keep
    them for Wear (the freshest wins). No new key. The extension's own tier:
    this follows bonk.io page loads, and only a remember-me token not seen
    before reaches bonk.io (under the site-wide cap)."""
    body = _json_body(request)
    session_token = body.get("session_token")
    remember_token = body.get("remember_token")
    if session_token is not None and not isinstance(session_token, str):
        return fail("invalid_session_token", 400)
    if remember_token is not None and not isinstance(remember_token, str):
        return fail("invalid_remember_token", 400)
    try:
        kept = store_extension_tokens(
            token,
            session_token=session_token,
            remember_token=remember_token,
            spend_budget=_site_budget(request),
        )
    except ExtensionProblem as problem:
        return _problem(problem)
    return ok({"kept": kept, **extension_me(token)})


@extension_endpoint("POST", tier="extension_signin")
def alt(request, token):
    """The group main's key asks for a key for another of the person's
    accounts, the one now playing on bonk.io."""
    name = _json_body(request).get("account")
    if not isinstance(name, str) or not name or len(name) > 40:
        return fail("not_in_group", 404)
    try:
        issued = extension_key_for_alt(
            token, name, user_agent=request.headers.get("User-Agent", "")
        )
    except ExtensionProblem as problem:
        return _problem(problem)
    return _signed_in(issued)


@extension_endpoint("POST")
def signout(request, token):
    revoke_extension(token)
    return ok({})


@extension_endpoint("POST")
def wear(request, token):
    """Wear a Bonkverse skin on the key's account with its stored bonk.io
    token. Same per-account limits and one-at-a-time lock as Wear on the
    site (and BonxBot's /equip)."""
    body = _json_body(request)
    skin_id = body.get("skin_id")
    if not isinstance(skin_id, int) or isinstance(skin_id, bool) or skin_id <= 0:
        return fail("invalid_skin", 400)
    requested_slot = body.get("slot")
    if requested_slot is not None and (
        not isinstance(requested_slot, int)
        or isinstance(requested_slot, bool)
        or AvatarSlot.parse(requested_slot) is None
    ):
        return fail("invalid_slot", 400)
    account = token.user
    skin = Skin.objects.filter(pk=skin_id).only("pk", "skin_code").first()
    if skin is None or not skin.skin_code:
        return fail("skin_not_found", 404)
    link = bonk_link_for_account(account)
    if link is None:
        return fail("not_connected", 409, account=account.username)
    for tier in wearing.RATE_TIERS:
        wait = hit(request, tier, group=wearing.RATE_GROUP, key=str(account.pk))
        if wait:
            return fail("rate_limited", 429, retry_after=wait)
    slot = AvatarSlot.choose(requested_slot, link.active_slot)
    refusal = wearing.wear(account, link, skin.skin_code, slot)
    if refusal:
        return wear_refused(refusal, account)
    try:
        log_event(account, "skin_worn", skin=skin, source="extension")
    except Exception:  # bonk.io applied it: never answer an error for that
        logger.exception("could not log an extension wear")
    return ok(
        {
            "account": account.username,
            "slot": slot.number,
            "skin_id": skin.pk,
            # bonk.io adjusts a shape (too big, small or far out): a sentence; else null.
            "adjusted": wearing.adjusted_note(skin.skin_code),
        }
    )


@csrf_exempt
@limit("extension")
def version(request):
    """GET: the newest extension version, so an older one can tell the player
    to update. Always on, unlike the sign-in (EXTENSION_API_ENABLED): set
    EXTENSION_LATEST_VERSION when a new version is published. `latest` is
    null until then; the store links are null when not set."""
    if request.method != "GET":
        return fail("method_not_allowed", 405)
    return ok(
        {
            "latest": settings.EXTENSION_LATEST_VERSION or None,
            "chrome_url": settings.EXTENSION_CHROME_URL or None,
            "firefox_url": settings.EXTENSION_FIREFOX_URL or None,
        },
        cache_seconds=3600,
    )
