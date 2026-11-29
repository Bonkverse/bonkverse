"""A person's Discord account on Bonkverse (RFC-0003 phase 7, ADR 0028).

Owns: the one-time code the group's main gets in Settings (`make_code`),
BonxBot's `/connect CODE` (`connect`), what `/whois` may show (`whois`,
`whois_account`), which account Discord actions use (`switch`), and taking
the link away (`disconnect`, `disconnect_here`).
Does not own: groups themselves (groups.py) or the bot API's HTTP side
(public_api/views/bot.py).

One Discord account per person: the person is the group of the account the
link is anchored to (the main when it was linked), or that account alone.
Linking another Discord account replaces it. Making a code needs the main
signed in on that browser by its own proof (groups.main_signed_in_here: a
room code alone doesn't count), the same rule as changing the group.
Changing the main or removing accounts stays on the site; Discord only
switches between the group's accounts.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import groups
from .events import log_event
from .models import BonkUser, DiscordConnectCode, DiscordImportConflict, DiscordLink

CODE_MINUTES = 10
CODE_LENGTH = 8
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L
NAME_MAX = 64
# The code just made, until Settings shows it once (then it's dropped).
FRESH_CODE_KEY = "bv_discord_code"


class LinkProblem(Exception):
    """Why a code can't be made or used; `code` is for the bot API."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class NewCode:
    code: str  # shown once, as "ABCD-2345"
    expires_at: object


# ── The code (Settings) ───────────────────────────────────────────────


def _normalize(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _hash(code: str) -> str:
    return hmac.new(
        settings.SECRET_KEY.encode(), f"discord-connect:{_normalize(code)}".encode(), hashlib.sha256
    ).hexdigest()


def make_code(request) -> NewCode:
    """A fresh code for the signed-in group's Discord link. Earlier unused
    codes for the person stop working.

    Raises:
        groups.NotAllowed: the main isn't signed in here by its own proof.
    """
    if not settings.DISCORD_CONNECT_ENABLED:
        raise groups.NotAllowed("Linking Discord isn't open yet.")
    if not groups.main_signed_in_here(request):
        raise groups.NotAllowed("Sign in to your main account on this browser first.")
    anchor = _main_of(request.user)
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    expires_at = timezone.now() + timedelta(minutes=CODE_MINUTES)
    with transaction.atomic():
        # Same lock as connect(): one code per person at a time.
        BonkUser.objects.select_for_update().get(pk=anchor.pk)
        # The person's earlier codes stop working; everyone's spent ones go.
        DiscordConnectCode.objects.filter(account_id__in=groups.member_ids(anchor)).delete()
        DiscordConnectCode.objects.filter(expires_at__lt=timezone.now()).delete()
        DiscordConnectCode.objects.create(
            account=anchor, code_hash=_hash(code), expires_at=expires_at
        )
    log_event(anchor, "discord_code_made")
    return NewCode(code=f"{code[:4]}-{code[4:]}", expires_at=expires_at)


def _main_of(user: BonkUser) -> BonkUser:
    if user.account_group_id and user.account_group.main_id:
        return user.account_group.main
    return user


# ── BonxBot: /connect ─────────────────────────────────────────────────


def connect(discord_user_id: int, code: str, discord_name: str = "") -> DiscordLink:
    """Use a code: `discord_user_id` becomes the person's Discord account,
    replacing whatever Discord account they had, and leaving whatever person
    this Discord account was linked to before.

    Raises:
        LinkProblem: unknown, used or expired code.
    """
    if len(_normalize(code)) != CODE_LENGTH:
        raise LinkProblem("invalid_code", "That isn't a Bonkverse code.")
    now = timezone.now()
    # Who made it, read without a lock. Locks are always taken person first,
    # then their codes (as make_code and groups.py do), so none can deadlock.
    peek = (
        DiscordConnectCode.objects.select_related("account").filter(code_hash=_hash(code)).first()
    )
    if peek is None:
        raise LinkProblem("invalid_code", "That code doesn't work. Get a new one in Settings.")
    with transaction.atomic():
        anchor = _main_of(peek.account)
        BonkUser.objects.select_for_update().get(pk=anchor.pk)
        found = DiscordConnectCode.objects.select_for_update().filter(pk=peek.pk).first()
        if found is None or found.used_at is not None:
            raise LinkProblem("invalid_code", "That code doesn't work. Get a new one in Settings.")
        if found.expires_at <= now:
            raise LinkProblem("code_expired", "That code has expired. Get a new one in Settings.")
        found.used_at = now
        found.save(update_fields=["used_at"])
        person_ids = groups.member_ids(anchor)
        # One per person, one person per Discord account.
        existing = list(DiscordLink.objects.filter(account_id__in=person_ids))
        replaced = [
            link.discord_user_id for link in existing if link.discord_user_id != discord_user_id
        ]
        # Re-linking the same Discord account keeps which account it uses.
        kept_active = next(
            (link.active_id for link in existing if link.discord_user_id == discord_user_id),
            None,
        )
        DiscordLink.objects.filter(account_id__in=person_ids).delete()
        moved_from = DiscordLink.objects.filter(discord_user_id=discord_user_id).first()
        if moved_from is not None:
            # This Discord account was someone else's: a trail for them.
            log_event(moved_from.account, "discord_disconnected", via="linked_elsewhere")
            moved_from.delete()
        try:
            link = DiscordLink.objects.create(
                discord_user_id=discord_user_id,
                discord_name=(discord_name or "")[:NAME_MAX],
                account=anchor,
                active_id=kept_active if kept_active in person_ids else None,
                source=DiscordLink.CONNECT,
            )
        except IntegrityError as error:  # two /connects for one Discord account at once
            raise LinkProblem("try_again", "Try again in a moment.") from error
    # What the BonxBot import left alone for this Discord user's own accounts
    # is now settled. Another Discord user's conflict over the same name isn't.
    DiscordImportConflict.objects.filter(
        resolved_at__isnull=True,
        discord_user_id=discord_user_id,
        site_account_id__in=person_ids,
    ).update(resolved_at=now)
    log_event(anchor, "discord_connected")
    if replaced:
        # A trail for the owner if someone else used their code.
        log_event(anchor, "discord_replaced", previous=[str(i) for i in replaced])
    return link


# ── Reading ───────────────────────────────────────────────────────────


def link_for(user: BonkUser) -> DiscordLink | None:
    """The Discord link of `user`'s person, if any (the newest, should a
    group ever hold two after accounts joined it)."""
    return (
        DiscordLink.objects.filter(account_id__in=groups.member_ids(user))
        .order_by("-linked_at")
        .first()
    )


def _person(discord_user_id: int) -> tuple[DiscordLink, list[BonkUser]] | None:
    link = (
        DiscordLink.objects.select_related("account", "active")
        .filter(discord_user_id=discord_user_id)
        .first()
    )
    if link is None:
        return None
    return link, groups.members(link.account)


def _active(link: DiscordLink, accounts: list[BonkUser]) -> BonkUser:
    ids = {account.pk for account in accounts}
    if link.active_id in ids:
        return link.active
    return accounts[0]  # members() puts the main first


def _shows_group(accounts: list[BonkUser]) -> bool:
    first = accounts[0]
    return bool(first.account_group_id and first.account_group.show_on_profiles)


def whois(discord_user_id: int, *, viewer_discord_id: int | None = None) -> dict | None:
    """What `/whois @someone` shows. The person themselves sees every
    account and which one Discord uses; others see the main, plus the rest
    only when the group shows them ("Also plays as…")."""
    found = _person(discord_user_id)
    if found is None:
        return None
    link, accounts = found
    is_self = viewer_discord_id == discord_user_id
    shown = accounts if is_self or _shows_group(accounts) else accounts[:1]
    data = {
        "discord_user_id": str(link.discord_user_id),
        "main": accounts[0].username,
        "accounts": [account.username for account in shown],
    }
    if is_self:
        data["active"] = _active(link, accounts).username
    return data


def whois_account(username: str) -> dict | None:
    """Which Discord account a bonk.io account belongs to, when that's
    shown: always for a main (or an account with no group), for the others
    only when the group shows them. Otherwise None, as for no link, so a
    lookup can't tell grouped accounts apart."""
    account = BonkUser.objects.filter(username__iexact=username).first()
    if account is None:
        return None
    link = link_for(account)
    if link is None:
        return None
    accounts = groups.members(account)
    if account.pk != accounts[0].pk and not _shows_group(accounts):
        return None
    return {"discord_user_id": str(link.discord_user_id), "username": account.username}


def linked_accounts() -> list[dict]:
    """Every account `whois_account` would show, with its Discord user, for
    BonxBot's replay feed: each person's main, plus the rest of the group
    when it shows them. Each name once. Two queries, however many links there are."""
    links = list(DiscordLink.objects.select_related("account__account_group").order_by("pk"))
    showing = {
        link.account.account_group_id
        for link in links
        if link.account.account_group_id and link.account.account_group.show_on_profiles
    }
    by_group: dict[int, list[str]] = {}
    for group_id, username in (
        BonkUser.objects.filter(account_group_id__in=showing)
        .order_by("joined_group_at", "pk")
        .values_list("account_group_id", "username")
    ):
        by_group.setdefault(group_id, []).append(username)
    rows, listed = [], set()
    # A link's own account first: if two links ever reached the same name (a
    # group has one link: groups.join drops the newcomer's), the one anchored
    # on it keeps it, as whois_account would answer. Names compare like
    # whois_account's lookup (iexact).
    for link in links:
        listed.add(link.account.username.casefold())
        rows.append(
            {"username": link.account.username, "discord_user_id": str(link.discord_user_id)}
        )
    for link in links:
        for name in by_group.get(link.account.account_group_id, []):
            if name.casefold() not in listed:
                listed.add(name.casefold())
                rows.append({"username": name, "discord_user_id": str(link.discord_user_id)})
    return rows


def discord_account(discord_user_id: int) -> BonkUser | None:
    """The account Discord actions use for this Discord user (/switch's
    choice, else the main), or None when they aren't linked."""
    found = _person(discord_user_id)
    if found is None:
        return None
    link, accounts = found
    return _active(link, accounts)


# ── BonxBot: /switch, disconnect ──────────────────────────────────────


def switch(discord_user_id: int, username: str) -> BonkUser:
    """Discord actions use `username` from now on.

    Raises:
        LinkProblem: not linked, or not one of the person's accounts.
    """
    found = _person(discord_user_id)
    if found is None:
        raise LinkProblem("not_linked", "Link your Bonkverse account first with /connect.")
    link, accounts = found
    target = next((a for a in accounts if a.username.casefold() == username.casefold()), None)
    if target is None:
        raise LinkProblem("not_your_account", "That isn't one of your linked accounts.")
    DiscordLink.objects.filter(pk=link.pk).update(active=target)
    log_event(link.account, "discord_switched", account_id=target.pk)
    return target


def disconnect(discord_user_id: int) -> bool:
    """From Discord: unlink this Discord account. Returns whether it was linked."""
    link = DiscordLink.objects.filter(discord_user_id=discord_user_id).first()
    if link is None:
        return False
    link.delete()
    DiscordConnectCode.objects.filter(account_id__in=groups.member_ids(link.account)).delete()
    log_event(link.account, "discord_disconnected", via="discord")
    return True


def disconnect_here(request) -> None:
    """From Settings: unlink the person's Discord account.

    Raises:
        groups.NotAllowed: the main isn't signed in here by its own proof.
    """
    if not groups.main_signed_in_here(request):
        raise groups.NotAllowed("Sign in to your main account on this browser first.")
    ids = groups.member_ids(request.user)
    deleted, _ = DiscordLink.objects.filter(account_id__in=ids).delete()
    # A code still out couldn't link it again right after.
    DiscordConnectCode.objects.filter(account_id__in=ids).delete()
    if deleted:
        log_event(request.user, "discord_disconnected", via="site")


# ── The owner's proof ends an imported link ───────────────────────────


def end_imported_link(user: BonkUser) -> None:
    """`user`'s owner just proved it on the site (password or room code): a
    link imported from BonxBot for its person ends, and `user` leaves the
    group that import made. Those were made by friend request
    (discord_import.py); the owner links Discord with /connect and groups
    their accounts again if they want. Links made with /connect stay."""
    ids = groups.member_ids(user)
    imported = DiscordLink.objects.filter(account_id__in=ids, source=DiscordLink.IMPORT)
    if imported.delete()[0]:
        log_event(user, "discord_disconnected", via="owner_proved_on_site")
        # The group came from the same import: the account leaves it too.
        # (sign_in._reclaim can't see this: imported accounts have no bonk.io
        # link to compare proofs on.)
        if user.account_group_id is not None:
            groups.take_out(user)
            user.refresh_from_db()


# ── Settings ──────────────────────────────────────────────────────────


def settings_card(request) -> dict | None:
    """What Settings shows: the linked Discord account, whether this
    browser may change it, and a code made a moment ago (shown once). None
    while the card is off (settings.DISCORD_CONNECT_ENABLED)."""
    if not settings.DISCORD_CONNECT_ENABLED:
        return None
    link = link_for(request.user)
    # Shown once, and only while it still works.
    fresh = request.session.pop(FRESH_CODE_KEY, None) or {}
    code = ""
    try:
        if timezone.now() < datetime.fromisoformat(fresh.get("expires_at", "")):
            code = fresh.get("code", "")
    except (TypeError, ValueError):
        pass
    return {
        "linked": link is not None,
        "name": link.discord_name if link else "",
        "imported": bool(link and link.source == DiscordLink.IMPORT),
        "can_change": groups.main_signed_in_here(request),
        "code": code,
        "minutes": CODE_MINUTES,
    }


def remember_fresh_code(request, new: NewCode) -> None:
    """Keep a code just made for the next Settings page (and only that one)."""
    request.session[FRESH_CODE_KEY] = {
        "code": new.code,
        "expires_at": new.expires_at.isoformat(),
    }
