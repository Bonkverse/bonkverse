"""Importing BonxBot's Discord links (accounts/discord_import.py, ADR 0028).

Owner, 2026-11-28: import fully, but never into a site account its owner
proved on the site (those need /connect). Names are made up; BonxBot's
rows are plain BotLink values, no database.
"""

import io
import secrets

import pytest
from django.core.management import call_command
from django.utils import timezone

from accounts import groups
from accounts.discord_import import import_links
from accounts.models import BonkAccountLink, BonkUser, DiscordImportConflict, DiscordLink
from integrations.bonxbot_db import BotLink
from players.models import BonkPlayer
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

ALICE = 111111111111111111
BOB = 222222222222222222


def _row(discord_id, name, main=False):
    return BotLink(discord_user_id=discord_id, bonk_username=name, is_main=main)


def _site_account(name, bonk_id, *, proven=None):
    user = UserFactory(username=name)
    BonkAccountLink.objects.create(
        user=user,
        bonk_player=BonkPlayer.objects.create(username=name, bonk_id=bonk_id),
        active=True,
        **({proven: timezone.now()} if proven else {}),
    )
    return user


def test_names_new_to_the_site_become_one_group_under_bonxbots_main():
    counts = import_links([_row(ALICE, "AliceAlt"), _row(ALICE, "AliceMain", main=True)])

    main = BonkUser.objects.get(username="AliceMain")
    alt = BonkUser.objects.get(username="AliceAlt")
    assert groups.same_group(main, alt) and groups.is_main(main)
    link = DiscordLink.objects.get(discord_user_id=ALICE)
    assert link.account == main and link.source == DiscordLink.IMPORT
    assert counts["discord_users_linked"] == 1 and counts["site_accounts_made"] == 2


def test_a_single_account_links_without_a_group():
    import_links([_row(ALICE, "Solo")])

    solo = BonkUser.objects.get(username="Solo")
    assert solo.account_group_id is None
    assert DiscordLink.objects.get().account == solo


def test_the_oldest_is_main_when_bonxbot_has_none():
    import_links([_row(ALICE, "First"), _row(ALICE, "Second")])

    assert DiscordLink.objects.get().account.username == "First"


@pytest.mark.parametrize("proof", ["password_proven_at", "room_proven_at"])
def test_an_account_proven_on_the_site_is_never_touched(proof):
    """The guard: a friend-request link can't pull a proven account anywhere."""
    owners = _site_account("OwnersAccount", 5, proven=proof)

    counts = import_links([_row(ALICE, "OwnersAccount", main=True), _row(ALICE, "Fresh")])

    owners.refresh_from_db()
    assert owners.account_group_id is None
    assert not DiscordLink.objects.filter(account=owners).exists()
    conflict = DiscordImportConflict.objects.get(bonk_username="OwnersAccount")
    assert conflict.reason == DiscordImportConflict.NEEDS_CONNECT
    assert conflict.site_account == owners
    assert DiscordLink.objects.get().account.username == "Fresh"
    assert counts["left_alone_needs_connect"] == 1


def test_an_account_whose_group_has_a_proven_member_is_left_alone():
    main = _site_account("ProvenMain", 6, proven="password_proven_at")
    unproven = _site_account("UnprovenAlt", 7)
    groups.join(main, unproven)

    import_links([_row(ALICE, "UnprovenAlt")])

    main.refresh_from_db()
    unproven.refresh_from_db()
    assert groups.same_group(main, unproven)
    assert DiscordImportConflict.objects.get().reason == DiscordImportConflict.NEEDS_CONNECT
    assert not DiscordLink.objects.exists()


def test_an_unproven_site_account_is_imported():
    """Made by BonxBot's collect, never signed in to: nobody proved it."""
    collected = UserFactory(username="Collected")

    import_links([_row(ALICE, "Collected")])

    assert DiscordLink.objects.get().account == collected


def test_a_person_linked_to_another_discord_user_is_left_alone():
    taken = _site_account("Taken", 8)
    DiscordLink.objects.create(discord_user_id=BOB, account=taken)

    import_links([_row(ALICE, "Taken")])

    assert DiscordImportConflict.objects.get().reason == DiscordImportConflict.OTHER_DISCORD
    assert DiscordLink.objects.get().discord_user_id == BOB


def test_a_discord_user_already_linked_on_the_site_is_skipped():
    """/connect is the stronger proof."""
    mine = _site_account("Mine", 9, proven="password_proven_at")
    DiscordLink.objects.create(discord_user_id=ALICE, account=mine)

    counts = import_links([_row(ALICE, "SomethingElse")])

    assert counts["already_linked_on_site"] == 1
    assert not BonkUser.objects.filter(username="SomethingElse").exists()


def test_staff_accounts_are_left_alone():
    BonkUser.objects.create_superuser(username="admin", password=secrets.token_urlsafe(16))
    staff = _site_account("ModName", 10)
    BonkUser.objects.filter(pk=staff.pk).update(is_staff=True)

    import_links([_row(ALICE, "ADMIN"), _row(BOB, "ModName")])

    reasons = set(DiscordImportConflict.objects.values_list("reason", flat=True))
    assert reasons == {DiscordImportConflict.STAFF_ACCOUNT}
    assert not DiscordLink.objects.exists()


def test_bad_names_are_recorded():
    import_links([_row(ALICE, "x" * 80)])

    assert DiscordImportConflict.objects.get().reason == DiscordImportConflict.INVALID_NAME


def test_a_dry_run_writes_nothing_and_counts_the_same():
    rows = [_row(ALICE, "AliceMain", main=True), _row(ALICE, "AliceAlt"), _row(BOB, "BobOnly")]

    dry = import_links(rows, dry_run=True)

    assert not BonkUser.objects.exists() and not DiscordLink.objects.exists()
    assert not DiscordImportConflict.objects.exists()
    assert import_links(rows) == dry


def test_running_it_again_changes_nothing():
    rows = [_row(ALICE, "AliceMain", main=True), _row(ALICE, "OwnersAccount")]
    _site_account("OwnersAccount", 11, proven="password_proven_at")
    import_links(rows)

    again = import_links(rows)

    assert again["already_linked_on_site"] == 1
    assert DiscordImportConflict.objects.count() == 1
    assert DiscordLink.objects.count() == 1


def test_the_command(monkeypatch):
    from accounts.management.commands import import_bonxbot_links as command

    class FakeDB:
        def __init__(self, url):
            assert url == "postgres://bonx"

        def read_only(self):
            self.read_only_set = True
            return self

        def links(self):
            assert self.read_only_set
            return [_row(ALICE, "AliceMain", main=True)]

        def close(self):
            pass

    monkeypatch.setattr(command, "BonxBotDB", FakeDB)
    out = io.StringIO()

    call_command(
        "import_bonxbot_links", "--database-url", "postgres://bonx", "--dry-run", stdout=out
    )

    assert "discord_users_linked: 1" in out.getvalue()
    assert "dry run" in out.getvalue()
    assert "AliceMain" not in out.getvalue()  # counts only
    assert not DiscordLink.objects.exists()


# ── Review of 8f32df4 ───────────────────────────────────────────────────


def test_the_owner_proving_an_imported_account_ends_its_imported_link():
    """A friend-request link doesn't outlive the owner's own proof."""
    from accounts.sign_in import link_by_room_code

    import_links([_row(ALICE, "Claimed")])
    claimed = BonkUser.objects.get(username="Claimed")
    player = BonkPlayer.objects.create(username="Claimed", bonk_id=None)

    link_by_room_code(claimed, player=player, level=10)

    assert not DiscordLink.objects.exists()


def test_a_connect_link_survives_the_owners_proof():
    from accounts.discord_link import end_imported_link

    mine = _site_account("Mine", 20)
    DiscordLink.objects.create(discord_user_id=ALICE, account=mine)  # source=connect

    end_imported_link(mine)

    assert DiscordLink.objects.exists()


def test_existing_accounts_are_only_read(monkeypatch):
    """site_account_for isn't called for an account that already exists."""
    from accounts import discord_import

    _site_account("Existing", 21, proven="password_proven_at")
    called = []
    real = discord_import.site_account_for
    monkeypatch.setattr(discord_import, "site_account_for", lambda u: called.append(u) or real(u))

    import_links([_row(ALICE, "Existing")])

    assert called == []


def test_an_unproven_multi_member_group_gives_up_only_the_listed_account():
    old_main = UserFactory(username="OldMain")
    listed = UserFactory(username="Listed")
    stays = UserFactory(username="Stays")
    groups.join(old_main, listed)
    old_main.refresh_from_db()
    groups.join(old_main, stays)

    import_links([_row(ALICE, "NewMain", main=True), _row(ALICE, "Listed")])

    new_main = BonkUser.objects.get(username="NewMain")
    for user in (old_main, listed, stays):
        user.refresh_from_db()
    assert groups.same_group(new_main, listed)
    assert groups.same_group(old_main, stays)
    assert DiscordLink.objects.get().account == new_main


def test_connect_resolves_the_persons_conflicts():
    from accounts.discord_link import connect
    from accounts.models import DiscordConnectCode

    owner = _site_account("OwnersAccount", 22, proven="password_proven_at")
    import_links([_row(ALICE, "OwnersAccount")])
    code = "ABCD2345"
    from accounts.discord_link import _hash

    DiscordConnectCode.objects.create(
        account=owner,
        code_hash=_hash(code),
        expires_at=timezone.now() + __import__("datetime").timedelta(minutes=5),
    )

    import_links([_row(BOB, "OwnersAccount")])  # someone else claims it too

    connect(ALICE, code)

    assert DiscordImportConflict.objects.get(discord_user_id=ALICE).resolved_at is not None
    assert DiscordImportConflict.objects.get(discord_user_id=BOB).resolved_at is None


# ── Review of 1ba3959 ───────────────────────────────────────────────────


def test_three_accounts_end_up_in_one_group():
    import_links([_row(ALICE, "One", main=True), _row(ALICE, "Two"), _row(ALICE, "Three")])

    one, two, three = (BonkUser.objects.get(username=n) for n in ("One", "Two", "Three"))
    assert groups.same_group(one, two) and groups.same_group(one, three)
    assert groups.is_main(one)


def test_a_password_sign_in_takes_an_imported_account_out_of_its_group(client, mocked_http):
    """The owner's proof undoes the grouping too (sign_in._reclaim)."""
    from tests.conftest import load_bonk_fixture

    import_links([_row(ALICE, "ClaimerMain", main=True), _row(ALICE, "TestPlayer")])
    claimed = BonkUser.objects.get(username="TestPlayer")
    mocked_http.post(
        "https://bonk2.io/scripts/login_legacy.php", json=load_bonk_fixture("login_success")
    )

    client.post("/login/", {"username": "TestPlayer", "password": "hunter2"})

    claimed.refresh_from_db()
    assert claimed.account_group_id is None
    assert not DiscordLink.objects.filter(account_id__in=groups.member_ids(claimed)).exists()


def test_a_link_on_someone_proven_during_the_run_is_swept(monkeypatch):
    """The owner proves the account between the import's check and its link."""
    from accounts import discord_import

    real = discord_import._import_one

    def prove_meanwhile(discord_user_id, rows, counts):
        real(discord_user_id, rows, counts)
        account = BonkUser.objects.get(username="Racer")
        BonkAccountLink.objects.create(
            user=account,
            bonk_player=BonkPlayer.objects.create(username="Racer", bonk_id=30),
            active=True,
            password_proven_at=timezone.now(),
        )

    monkeypatch.setattr(discord_import, "_import_one", prove_meanwhile)

    counts = import_links([_row(ALICE, "Racer")])

    assert counts["imported_links_dropped_after"] == 1
    assert not DiscordLink.objects.exists()


def test_one_person_failing_doesnt_stop_the_rest(monkeypatch):
    from accounts import discord_import

    real = discord_import._import_one

    def flaky(discord_user_id, rows, counts):
        if discord_user_id == ALICE:
            counts["discord_users"] += 1  # not kept: that transaction is undone
            raise RuntimeError("boom")
        real(discord_user_id, rows, counts)

    monkeypatch.setattr(discord_import, "_import_one", flaky)

    counts = import_links([_row(ALICE, "AliceOnly"), _row(BOB, "BobOnly")])

    assert counts["failed_try_again"] == 1
    assert counts["discord_users"] == 1 and counts["discord_users_linked"] == 1
    assert DiscordLink.objects.get().discord_user_id == BOB


def test_a_missing_name_is_recorded_not_crashed():
    import_links([BotLink(discord_user_id=ALICE, bonk_username=None, is_main=False)])

    assert DiscordImportConflict.objects.get().reason == DiscordImportConflict.INVALID_NAME
