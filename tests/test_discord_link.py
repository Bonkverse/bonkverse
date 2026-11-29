"""Linking Discord with a code from the site (accounts/discord_link.py, ADR 0028).

The group's main, signed in here by its own proof, gets a code in Settings;
BonxBot's /connect CODE links that Discord user to the person. One Discord
account per person. /whois follows "Also plays as…"; /switch picks which
account Discord actions use. Names are made up.
"""

import datetime
import json
import re

import pytest
from django.utils import timezone

from accounts import groups
from accounts.models import BonkAccountLink, DiscordConnectCode, DiscordLink
from players.models import BonkPlayer
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

TOKEN = "test-bot-token"
AUTH = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}
ALICE = 111111111111111111
BOB = 222222222222222222


@pytest.fixture(autouse=True)
def _bot_token(settings):
    settings.BONXBOT_API_TOKEN = TOKEN
    settings.DISCORD_CONNECT_ENABLED = True


def _account(name, bonk_id):
    user = UserFactory(username=name)
    BonkAccountLink.objects.create(
        user=user,
        bonk_player=BonkPlayer.objects.create(username=name, bonk_id=bonk_id),
        active=True,
        password_proven_at=timezone.now(),
    )
    return user


def _signed_in_as_main(client, main):
    client.force_login(main)
    session = client.session
    session[groups.SIGNED_IN_KEY] = [main.pk]
    session.save()


def _code(client):
    client.post("/accounts/discord/code/", {"next": "/settings/profile/"})
    page = client.get("/settings/profile/").content.decode()
    found = re.search(r"/connect ([A-Z0-9]{4}-[A-Z0-9]{4})", page)
    assert found, "the code is shown in Settings"
    return found.group(1)


def _connect(client, discord_id, code, name="alice_d"):
    return client.post(
        "/api/bot/discord/connect/",
        json.dumps({"discord_user_id": str(discord_id), "code": code, "discord_name": name}),
        content_type="application/json",
        **AUTH,
    )


@pytest.fixture
def person(client):
    """Alice: main AliceMain plus alt AliceAlt, main signed in on `client`."""
    main = _account("AliceMain", 1)
    alt = _account("AliceAlt", 2)
    groups.join(main, alt)
    main.refresh_from_db()
    _signed_in_as_main(client, main)
    return main, alt


# ── The code ────────────────────────────────────────────────────────────


def test_connect_with_a_code_from_settings(client, person):
    main, alt = person
    code = _code(client)

    reply = _connect(client, ALICE, code)

    assert reply.status_code == 200
    data = reply.json()["data"]
    assert data["accounts"] == ["AliceMain", "AliceAlt"] and data["active"] == "AliceMain"
    link = DiscordLink.objects.get(discord_user_id=ALICE)
    assert link.account == main and link.discord_name == "alice_d"
    page = client.get("/settings/profile/").content.decode()
    assert "Linked to Discord as <strong>alice_d</strong>" in page


def test_a_code_works_once(client, person):
    code = _code(client)
    _connect(client, ALICE, code)

    reply = _connect(client, BOB, code)

    assert (reply.status_code, reply.json()["error"]) == (400, "invalid_code")
    assert not DiscordLink.objects.filter(discord_user_id=BOB).exists()


def test_a_code_expires(client, person):
    code = _code(client)
    DiscordConnectCode.objects.update(expires_at=timezone.now() - datetime.timedelta(seconds=1))

    reply = _connect(client, ALICE, code)

    assert (reply.status_code, reply.json()["error"]) == (410, "code_expired")


def test_a_new_code_cancels_the_last(client, person):
    first = _code(client)
    _code(client)

    assert _connect(client, ALICE, first).json()["error"] == "invalid_code"


def test_codes_are_stored_hashed(client, person):
    from accounts import discord_link

    code = _code(client)

    row = DiscordConnectCode.objects.values().get()
    assert row["code_hash"] == discord_link._hash(code)
    plain = code.replace("-", "")
    assert not any(plain in str(value).upper() for value in row.values())


def test_lowercase_and_spaces_are_fine(client, person):
    code = _code(client)

    assert _connect(client, ALICE, f" {code.lower().replace('-', ' ')} ").status_code == 200


def test_only_the_main_signed_in_here_gets_a_code(client, person):
    main, alt = person
    client.force_login(alt)
    session = client.session
    session[groups.SIGNED_IN_KEY] = [alt.pk]
    session.save()

    client.post("/accounts/discord/code/", {"next": "/settings/profile/"})

    assert not DiscordConnectCode.objects.exists()


def test_a_room_code_sign_in_of_the_main_cant_get_a_code(client, person):
    """Code-only (a relayed room code) isn't the main's own proof."""
    main, _ = person
    session = client.session
    session[groups.CODE_ONLY_KEY] = [main.pk]
    session.save()

    client.post("/accounts/discord/code/", {"next": "/settings/profile/"})

    assert not DiscordConnectCode.objects.exists()


def test_an_account_without_a_group_can_link(client):
    solo = _account("Solo", 9)
    _signed_in_as_main(client, solo)

    assert _connect(client, ALICE, _code(client)).json()["data"]["accounts"] == ["Solo"]


# ── One Discord account per person ──────────────────────────────────────


def test_linking_another_discord_account_replaces_it(client, person):
    _connect(client, ALICE, _code(client))

    _connect(client, BOB, _code(client))

    assert list(DiscordLink.objects.values_list("discord_user_id", flat=True)) == [BOB]


def test_a_discord_account_moves_to_the_person_who_linked_it_last(client, person):
    _connect(client, ALICE, _code(client))
    other = _account("Other", 7)
    _signed_in_as_main(client, other)

    _connect(client, ALICE, _code(client))

    assert DiscordLink.objects.get(discord_user_id=ALICE).account == other


def test_unlink_from_settings(client, person):
    _connect(client, ALICE, _code(client))

    client.post("/accounts/discord/disconnect/", {"next": "/settings/profile/"})

    assert not DiscordLink.objects.exists()


def test_unlink_from_discord(client, person):
    _connect(client, ALICE, _code(client))

    reply = client.post(f"/api/bot/discord/{ALICE}/disconnect/", **AUTH)

    assert reply.status_code == 200 and not DiscordLink.objects.exists()


# ── /whois and /switch ──────────────────────────────────────────────────


def test_others_see_only_the_main_unless_the_group_shows_its_accounts(client, person):
    main, _ = person
    _connect(client, ALICE, _code(client))

    hidden = client.get(f"/api/bot/discord/{ALICE}/?viewer={BOB}", **AUTH).json()["data"]
    main.account_group.show_on_profiles = True
    main.account_group.save()
    shown = client.get(f"/api/bot/discord/{ALICE}/?viewer={BOB}", **AUTH).json()["data"]

    assert hidden["accounts"] == ["AliceMain"] and "active" not in hidden
    assert shown["accounts"] == ["AliceMain", "AliceAlt"]


def test_you_see_all_your_own_accounts(client, person):
    _connect(client, ALICE, _code(client))

    data = client.get(f"/api/bot/discord/{ALICE}/?viewer={ALICE}", **AUTH).json()["data"]

    assert data["accounts"] == ["AliceMain", "AliceAlt"] and data["active"] == "AliceMain"


def test_whois_by_account_doesnt_give_away_a_hidden_alt(client, person):
    _connect(client, ALICE, _code(client))

    main = client.get("/api/bot/discord/by-account/AliceMain/", **AUTH)
    alt = client.get("/api/bot/discord/by-account/AliceAlt/", **AUTH)
    nobody = client.get("/api/bot/discord/by-account/NoSuchName/", **AUTH)

    assert main.json()["data"]["discord_user_id"] == str(ALICE)
    assert alt.status_code == nobody.status_code == 404
    assert alt.json()["error"] == nobody.json()["error"] == "not_linked"


def test_the_linked_list_shows_what_whois_by_account_shows(client, person):
    from django.test import Client

    main, _ = person
    _connect(client, ALICE, _code(client))
    other = Client()
    _signed_in_as_main(other, _account("Solo", 9))
    _connect(other, BOB, _code(other))

    def linked():
        reply = client.get("/api/bot/discord/linked/", **AUTH)
        return {r["username"]: r["discord_user_id"] for r in reply.json()["data"]["accounts"]}

    def by_name(name):
        reply = client.get(f"/api/bot/discord/by-account/{name}/", **AUTH)
        return reply.json()["data"]["discord_user_id"] if reply.status_code == 200 else None

    for shows_group in (False, True):
        main.account_group.show_on_profiles = shows_group
        main.account_group.save()
        listed = linked()
        assert listed == {
            name: discord_id
            for name in ("AliceMain", "AliceAlt", "Solo")
            if (discord_id := by_name(name))
        }
        assert ("AliceAlt" in listed) is shows_group  # a hidden alt is in neither
    assert listed == {"AliceMain": str(ALICE), "AliceAlt": str(ALICE), "Solo": str(BOB)}


def test_the_linked_list_takes_two_queries_however_many_links(
    client, django_assert_max_num_queries
):
    from django.test import Client

    for number in range(4):
        browser = Client()
        main = _account(f"Main{number}", 100 + number)
        groups.join(main, _account(f"Alt{number}", 200 + number))
        main.refresh_from_db()
        main.account_group.show_on_profiles = True
        main.account_group.save()
        _signed_in_as_main(browser, main)
        _connect(browser, 300 + number, _code(browser))

    from accounts.discord_link import linked_accounts

    with django_assert_max_num_queries(2):
        rows = linked_accounts()
    assert len(rows) == 8


def test_switch_picks_the_account_discord_uses(client, person):
    _connect(client, ALICE, _code(client))

    reply = client.post(
        f"/api/bot/discord/{ALICE}/switch/",
        json.dumps({"username": "alicealt"}),
        content_type="application/json",
        **AUTH,
    )
    mine = client.get(f"/api/bot/discord/{ALICE}/?viewer={ALICE}", **AUTH).json()["data"]

    assert reply.json()["data"]["active"] == "AliceAlt"
    assert mine["active"] == "AliceAlt"


def test_switch_to_someone_elses_account_is_refused(client, person):
    _account("Stranger", 5)
    _connect(client, ALICE, _code(client))

    reply = client.post(
        f"/api/bot/discord/{ALICE}/switch/",
        json.dumps({"username": "Stranger"}),
        content_type="application/json",
        **AUTH,
    )

    assert (reply.status_code, reply.json()["error"]) == (404, "not_your_account")


def test_an_account_that_left_the_group_isnt_active_any_more(client, person):
    main, alt = person
    _connect(client, ALICE, _code(client))
    DiscordLink.objects.update(active=alt)

    groups.take_out(alt)

    data = client.get(f"/api/bot/discord/{ALICE}/?viewer={ALICE}", **AUTH).json()["data"]
    assert data["active"] == "AliceMain"


# ── The bot API's edges ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [f"discord/{ALICE}/", "discord/by-account/AliceMain/", "discord/linked/"],
)
def test_needs_the_bot_token(client, path):
    assert client.get(f"/api/bot/{path}", HTTP_AUTHORIZATION="Bearer wrong").status_code == 401


@pytest.mark.parametrize("bad", ["", "abc", "-5", "0", "1" * 21, "²", "①", "9" * 19, "١٢٣"])
def test_bad_discord_ids_are_refused(client, bad):
    reply = _connect(client, bad, "ABCD-2345")

    assert (reply.status_code, reply.json()["error"]) == (400, "invalid_discord_id")


def test_unknown_discord_user(client):
    reply = client.get(f"/api/bot/discord/{BOB}/", **AUTH)

    assert (reply.status_code, reply.json()["error"]) == (404, "not_linked")


# ── Review of 2fc926a ───────────────────────────────────────────────────


def test_the_main_leaving_ends_the_link(client, person):
    """The link hangs on the main; it can't tell which side is the person."""
    main, alt = person
    _connect(client, ALICE, _code(client))

    groups.take_out(main)

    assert not DiscordLink.objects.exists()


def test_a_new_main_takes_the_link_and_keeps_it_when_the_old_one_goes(client, person):
    main, alt = person
    _connect(client, ALICE, _code(client))

    client.post("/accounts/main/", {"account": alt.pk})
    groups.take_out(main)

    link = DiscordLink.objects.get()
    assert link.account == alt
    data = client.get(f"/api/bot/discord/{ALICE}/?viewer={ALICE}", **AUTH).json()["data"]
    assert data["main"] == "AliceAlt"


def test_joining_a_linked_group_drops_the_newcomers_own_link(client, person):
    main, _ = person
    _connect(client, ALICE, _code(client))
    newcomer = _account("Newcomer", 8)
    DiscordLink.objects.create(discord_user_id=BOB, account=newcomer)

    groups.join(main, newcomer)

    assert list(DiscordLink.objects.values_list("discord_user_id", flat=True)) == [ALICE]


def test_the_code_shows_once_and_not_after_it_expires(client, person):
    client.post("/accounts/discord/code/", {"next": "/settings/profile/"})
    first = client.get("/settings/profile/").content.decode()
    again = client.get("/settings/profile/").content.decode()

    shown = re.compile(r"/connect [A-Z0-9]{4}-[A-Z0-9]{4}")
    assert shown.search(first) and not shown.search(again)

    client.post("/accounts/discord/code/", {"next": "/settings/profile/"})
    session = client.session
    session["bv_discord_code"]["expires_at"] = "2000-01-01T00:00:00+00:00"
    session.save()
    assert not shown.search(client.get("/settings/profile/").content.decode())


def test_settings_actions_need_sign_in_and_post(client):
    assert client.post("/accounts/discord/code/").status_code == 302
    assert "/login/" in client.post("/accounts/discord/code/")["Location"]
    assert not DiscordConnectCode.objects.exists()


def test_settings_actions_are_post_only(client, person):
    assert client.get("/accounts/discord/code/").status_code == 405


def test_replacing_a_link_is_logged(client, person):
    from accounts.models import UserEvent

    _connect(client, ALICE, _code(client))
    _connect(client, BOB, _code(client))

    event = UserEvent.objects.get(event_type="discord_replaced")
    assert event.metadata["previous"] == [str(ALICE)]


def test_old_codes_are_cleaned_up(client, person):
    stale = DiscordConnectCode.objects.create(
        account=_account("Someone", 3),
        code_hash="0" * 64,
        expires_at=timezone.now() - datetime.timedelta(hours=1),
    )

    _code(client)

    assert not DiscordConnectCode.objects.filter(pk=stale.pk).exists()


# ── Review of ff21025 ───────────────────────────────────────────────────


def test_the_card_is_hidden_until_bonxbot_uses_it(client, person, settings):
    settings.DISCORD_CONNECT_ENABLED = False

    page = client.get("/settings/profile/").content.decode()
    client.post("/accounts/discord/code/", {"next": "/settings/profile/"})

    assert 'id="discord"' not in page
    assert not DiscordConnectCode.objects.exists()


def test_a_code_dies_when_its_maker_joins_another_group(client, person):
    """It would otherwise link the holder's Discord to the other person."""
    main, alt = person
    code = _code(client)
    other_main = _account("OtherMain", 40)

    groups.join(other_main, main)

    assert _connect(client, ALICE, code).json()["error"] == "invalid_code"


def test_a_code_dies_when_the_main_changes(client, person):
    main, alt = person
    code = _code(client)

    client.post("/accounts/main/", {"account": alt.pk})

    assert _connect(client, ALICE, code).json()["error"] == "invalid_code"


def test_an_active_account_that_leaves_is_cleared(client, person):
    main, alt = person
    _connect(client, ALICE, _code(client))
    DiscordLink.objects.update(active=alt)

    groups.take_out(alt)
    groups.join(main, alt)

    assert DiscordLink.objects.get().active is None


def test_a_discord_account_taken_by_someone_else_leaves_a_trail(client, person):
    from accounts.models import UserEvent

    main, _ = person
    _connect(client, ALICE, _code(client))
    other = _account("Other", 7)
    _signed_in_as_main(client, other)

    _connect(client, ALICE, _code(client))

    assert UserEvent.objects.filter(
        user=main, event_type="discord_disconnected", metadata__via="linked_elsewhere"
    ).exists()


# ── Review of 03cb4f0 ───────────────────────────────────────────────────


def test_unlinking_cancels_a_code_still_out(client, person):
    _connect(client, ALICE, _code(client))
    spare = _code(client)  # made, never used

    client.post("/accounts/discord/disconnect/", {"next": "/settings/profile/"})

    assert _connect(client, BOB, spare).json()["error"] == "invalid_code"


def test_relinking_the_same_discord_account_keeps_which_account_it_uses(client, person):
    main, alt = person
    _connect(client, ALICE, _code(client))
    DiscordLink.objects.update(active=alt)

    _connect(client, ALICE, _code(client))

    assert DiscordLink.objects.get().active == alt
