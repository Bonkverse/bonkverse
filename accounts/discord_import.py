"""Bringing BonxBot's Discord links onto the site, once (RFC-0003 phase 7,
ADR 0028).

Owns: `import_links`, which turns BonxBot's discord_bonk_accounts rows into
site groups and DiscordLinks, and records what it leaves alone as
`DiscordImportConflict` rows for staff (admin).
Does not own: reading BonxBot's database (integrations/bonxbot_db.py) or
groups themselves (groups.py).

Owner's decisions (2026-11-28): import fully, as real links for Discord
features, but **never into a site account its owner proved on the site**
(a password or room-code sign-in on it or on any account of its person):
BonxBot's links were made by friend request, the weakness removed from the
site. Those need `/connect` from Settings. For each Discord user:

- already linked on the site (`/connect`): left alone, that proof is stronger;
- each of their bonk.io names: no site account yet → one is made (as
  BonxBot's collect already does); proven on the site → `needs_connect`;
  its person linked to another Discord user → `other_discord`; a staff or
  admin site account → `staff_account`;
- the rest join one group under BonxBot's main (else the oldest), and the
  Discord user is linked to it (`source=import`).

Safe to run again: linked Discord users are skipped and conflicts aren't
recorded twice. `dry_run` does everything inside a transaction and rolls it
back, so its counts are what a real run would do on a quiet site. A real run
takes one transaction per Discord user, so locks stay short and one failure
doesn't undo the rest. Someone proving an account in the same moment is
covered afterwards: their proof ends an imported link (below).

Later, an owner who proves an imported account on the site (password or room
code) ends its imported link (discord_link.end_imported_link); /connect
marks the person's conflicts resolved.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict

from django.db import transaction
from django.db.models import Q

from core.bonk import BonkUsername, InvalidUsername, same_name

from . import groups
from .events import log_event
from .models import BonkAccountLink, BonkUser, DiscordImportConflict, DiscordLink
from .sign_in import ProtectedSiteAccount, site_account_for

logger = logging.getLogger(__name__)


class _DryRun(Exception):
    """Raised to roll a dry run back."""


def import_links(bot_links, *, dry_run: bool = False) -> Counter:
    """Import `bot_links` (integrations.bonxbot_db.BotLink rows). Returns
    counts, never names."""
    counts: Counter = Counter()
    by_user = defaultdict(list)
    for row in bot_links:
        by_user[row.discord_user_id].append(row)

    def run_all():
        for discord_user_id, rows in by_user.items():
            mine: Counter = Counter()
            try:
                # One transaction (a savepoint in a dry run) per Discord user:
                # short locks, and one failure doesn't undo the rest.
                with transaction.atomic():
                    _import_one(discord_user_id, rows, mine)
            except Exception:
                counts["failed_try_again"] += 1
                # No traceback: database errors can quote names and ids.
                logger.error("bonxbot link import failed for one Discord user")
                continue
            counts.update(mine)  # only what was kept
        counts["imported_links_dropped_after"] += _drop_links_on_proven_people()

    if dry_run:
        # Everything in one transaction, rolled back: exact counts, no writes.
        try:
            with transaction.atomic():
                run_all()
                raise _DryRun
        except _DryRun:
            pass
    else:
        run_all()
    logger.info("bonxbot link import | dry_run=%s | %s", dry_run, dict(counts))
    return counts


def _import_one(discord_user_id: int, rows, counts: Counter) -> None:
    counts["discord_users"] += 1
    if DiscordLink.objects.filter(discord_user_id=discord_user_id).exists():
        counts["already_linked_on_site"] += 1
        return
    usable: list[tuple[BonkUser, bool]] = []
    for row in rows:
        account = _usable_account(discord_user_id, row.bonk_username, counts)
        if account is not None and all(account.pk != a.pk for a, _ in usable):
            usable.append((account, row.is_main))
    if not usable:
        counts["discord_users_with_nothing_to_link"] += 1
        return
    main = next((account for account, is_main in usable if is_main), usable[0][0])
    for account, _ in usable:
        main.refresh_from_db()
        account.refresh_from_db()
        if account.pk != main.pk and not groups.same_group(main, account):
            groups.join(main, account)
            counts["accounts_grouped"] += 1
    main.refresh_from_db()
    anchor = main.account_group.main if main.account_group_id else main
    DiscordLink.objects.create(
        discord_user_id=discord_user_id, account=anchor, source=DiscordLink.IMPORT
    )
    log_event(anchor, "discord_imported", accounts=len(usable))
    counts["discord_users_linked"] += 1
    counts["accounts_linked"] += len(usable)


def _drop_links_on_proven_people() -> int:
    """A final sweep: an imported link whose person someone proved on the site
    while the import ran ends, as end_imported_link would have done."""
    proven = set(
        BonkAccountLink.objects.filter(
            Q(password_proven_at__isnull=False) | Q(room_proven_at__isnull=False)
        ).values_list("user_id", flat=True)
    )
    dropped = 0
    for link in DiscordLink.objects.filter(source=DiscordLink.IMPORT).select_related("account"):
        if proven & set(groups.member_ids(link.account)):
            link.delete()
            log_event(link.account, "discord_disconnected", via="proven_during_import")
            dropped += 1
    return dropped


def _usable_account(discord_user_id: int, name: str, counts: Counter) -> BonkUser | None:
    """The site account to link for `name`, or None after recording why not.
    An existing account is only read here; a new one is made only for a
    name no site account has."""
    try:
        username = BonkUsername(name or "")
    except InvalidUsername:
        _conflict(discord_user_id, name, DiscordImportConflict.INVALID_NAME, None, counts)
        return None
    account = _existing(username.value)
    if account is None:
        try:
            account = site_account_for(username)
        except ProtectedSiteAccount:  # a staff account under another spelling
            _conflict(discord_user_id, name, DiscordImportConflict.STAFF_ACCOUNT, None, counts)
            return None
        counts["site_accounts_made"] += 1
        return account
    if (
        account.is_staff
        or account.is_superuser
        or (account.password and account.has_usable_password())
    ):
        _conflict(discord_user_id, name, DiscordImportConflict.STAFF_ACCOUNT, account, counts)
        return None
    person = groups.member_ids(account)
    if BonkAccountLink.objects.filter(
        Q(password_proven_at__isnull=False) | Q(room_proven_at__isnull=False),
        user_id__in=person,
    ).exists():
        _conflict(discord_user_id, name, DiscordImportConflict.NEEDS_CONNECT, account, counts)
        return None
    if (
        DiscordLink.objects.filter(account_id__in=person)
        .exclude(discord_user_id=discord_user_id)
        .exists()
    ):
        _conflict(discord_user_id, name, DiscordImportConflict.OTHER_DISCORD, account, counts)
        return None
    return account


def _existing(name: str) -> BonkUser | None:
    return next(
        (u for u in BonkUser.objects.filter(username__iexact=name) if same_name(u.username, name)),
        None,
    )


def _conflict(discord_user_id, name, reason, account, counts: Counter) -> None:
    counts[f"left_alone_{reason}"] += 1
    DiscordImportConflict.objects.get_or_create(
        discord_user_id=discord_user_id,
        bonk_username=(name or "")[:64],
        defaults={"reason": reason, "site_account": account},
    )
