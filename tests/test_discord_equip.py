"""BonxBot's /equip (POST /api/bot/discord/<id>/equip/, ADR 0028): wear a
Bonkverse skin on the account Discord uses, with its stored bonk.io token,
through the same code as Wear on the site (skins/wearing.py). Names are
made up; bonk.io is mocked.
"""

import json
from urllib.parse import parse_qs

import pytest
from django.test import Client

from accounts import groups
from accounts.models import DiscordLink, UserEvent
from tests.conftest import connect_bonk, load_bonk_fixture
from tests.factories import SkinFactory, UserFactory, wear_code

pytestmark = pytest.mark.django_db

TOKEN = "test-bot-token"
AUTH = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}
ALICE = 111111111111111111
AVATAR_URL = "https://bonk2.io/scripts/avatar_update.php"


@pytest.fixture(autouse=True)
def _bot_token(settings):
    settings.BONXBOT_API_TOKEN = TOKEN


@pytest.fixture
def skin():
    return SkinFactory()


@pytest.fixture
def alice():
    """AliceMain (connected for Wear) and AliceAlt in one group, linked to Discord."""
    main = UserFactory(username="AliceMain")
    alt = UserFactory(username="AliceAlt")
    connect_bonk(Client(), main, token="main-token", slot=2)
    connect_bonk(Client(), alt, token="alt-token", slot=1)
    groups.join(main, alt)
    DiscordLink.objects.create(discord_user_id=ALICE, account=main)
    return main, alt


def _equip(client, skin_id, discord_id=ALICE, **extra):
    return client.post(
        f"/api/bot/discord/{discord_id}/equip/",
        json.dumps({"skin_id": skin_id, **extra}),
        content_type="application/json",
        **AUTH,
    )


def _sent(call) -> dict:
    return {k: v[0] for k, v in parse_qs(call.request.body).items()}


def test_wears_on_the_main_by_default(client, alice, skin, mocked_http):
    mocked_http.post(AVATAR_URL, json=load_bonk_fixture("avatar_update_success"))

    reply = _equip(client, skin.pk)

    assert reply.status_code == 200
    assert reply.json()["data"] == {
        "account": "AliceMain",
        "slot": 2,
        "skin_id": skin.pk,
        "adjusted": None,
    }
    sent = _sent(mocked_http.calls[-1])
    assert sent["token"] == "main-token" and sent["newavatarslot"] == "2"
    assert sent["newavatar"] == skin.skin_code
    assert UserEvent.objects.filter(user=alice[0], event_type="skin_worn").exists()


def test_wears_on_the_switched_account(client, alice, skin, mocked_http):
    main, alt = alice
    DiscordLink.objects.update(active=alt)
    mocked_http.post(AVATAR_URL, json=load_bonk_fixture("avatar_update_success"))

    reply = _equip(client, skin.pk, slot=3)

    assert reply.json()["data"]["account"] == "AliceAlt"
    sent = _sent(mocked_http.calls[-1])
    assert sent["token"] == "alt-token" and sent["newavatarslot"] == "3"


def test_an_account_not_connected_for_wear_is_refused(client, skin):
    lone = UserFactory(username="NotConnected")
    DiscordLink.objects.create(discord_user_id=ALICE, account=lone)

    reply = _equip(client, skin.pk)

    assert (reply.status_code, reply.json()["error"]) == (409, "not_connected")
    assert reply.json()["account"] == "NotConnected"


def test_a_skin_bonk_would_change_is_refused_before_bonk_is_asked(client, alice, mocked_http):
    skin = SkinFactory(skin_code=wear_code(layers=17))

    reply = _equip(client, skin.pk)

    assert (reply.status_code, reply.json()["error"]) == (422, "not_wearable")
    assert "17 shapes" in reply.json()["detail"]
    assert AVATAR_URL not in [c.request.url for c in mocked_http.calls]


def test_too_big_skin(client, alice, skin, mocked_http):
    mocked_http.post(AVATAR_URL, json=load_bonk_fixture("avatar_update_too_big"))

    reply = _equip(client, skin.pk)

    assert (reply.status_code, reply.json()["error"]) == (422, "avatar_too_big")


def test_a_rejected_token_twice_means_reconnect(client, alice, skin, mocked_http):
    """bonk.io refuses, the broker can't refresh (no remember-me token):
    reconnect, after one bonk.io call."""
    mocked_http.post(AVATAR_URL, json=load_bonk_fixture("avatar_update_token_expired"))

    reply = _equip(client, skin.pk)

    assert (reply.status_code, reply.json()["error"]) == (409, "not_connected")
    assert [c.request.url for c in mocked_http.calls].count(AVATAR_URL) == 1


def test_bonkio_limiting_bonkverse(client, alice, skin, mocked_http):
    mocked_http.post(AVATAR_URL, json={"r": "fail", "e": "ratelimited"})

    reply = _equip(client, skin.pk)

    assert (reply.status_code, reply.json()["error"]) == (503, "rate_limited")
    assert reply.json()["retry_after"] > 0


def test_bonkio_down(client, alice, skin, mocked_http):
    import requests

    mocked_http.post(AVATAR_URL, body=requests.ConnectionError())

    reply = _equip(client, skin.pk)

    assert (reply.status_code, reply.json()["error"]) == (502, "unavailable")


def test_the_login_pause_stops_it(client, alice, skin, monkeypatch):
    from accounts.services import TokensPaused
    from skins import wearing

    def paused(link, *, force_refresh=False):
        raise TokensPaused(120)

    monkeypatch.setattr(wearing, "usable_bonk_token", paused)

    reply = _equip(client, skin.pk)

    assert (reply.status_code, reply.json()["error"], reply.json()["retry_after"]) == (
        503,
        "rate_limited",
        120,
    )


@pytest.mark.parametrize("bad", ["2", 1.5, True, 0, 9])
def test_bad_slots(client, alice, skin, bad):
    reply = _equip(client, skin.pk, slot=bad)

    assert (reply.status_code, reply.json()["error"]) == (400, "invalid_slot")


def test_a_logging_failure_doesnt_turn_a_worn_skin_into_an_error(
    client, alice, skin, mocked_http, monkeypatch
):
    from public_api.views import bot

    mocked_http.post(AVATAR_URL, json=load_bonk_fixture("avatar_update_success"))
    monkeypatch.setattr(bot, "log_event", lambda *a, **k: 1 / 0)

    assert _equip(client, skin.pk).status_code == 200


def test_an_inactive_link_isnt_worn_on(client, alice, skin):
    from accounts.models import BonkAccountLink

    BonkAccountLink.objects.filter(user=alice[0]).update(active=False)

    assert _equip(client, skin.pk).json()["error"] == "not_connected"


def test_counts_against_the_same_wear_limit_as_the_site(alice, skin, settings, mocked_http):
    """One wear on the site uses up a 1-a-minute limit; /equip is then refused."""
    settings.RATE_LIMITS = {**settings.RATE_LIMITS, "wear_burst": "1/m"}
    mocked_http.post(AVATAR_URL, json=load_bonk_fixture("avatar_update_success"))
    site = Client()
    site.force_login(alice[0])
    connect_bonk(site, alice[0], token="main-token", slot=2)
    assert site.post(f"/api/skins/{skin.pk}/wear/").status_code == 200

    reply = _equip(Client(), skin.pk)

    assert (reply.status_code, reply.json()["error"]) == (429, "rate_limited")


def test_a_refusal_before_bonkio_costs_no_wear(client, skin, settings, mocked_http):
    """not_connected doesn't spend the account's wear budget."""
    settings.RATE_LIMITS = {**settings.RATE_LIMITS, "wear_burst": "1/m"}
    mocked_http.post(AVATAR_URL, json=load_bonk_fixture("avatar_update_success"))
    lone = UserFactory(username="NotConnected")
    DiscordLink.objects.create(discord_user_id=ALICE, account=lone)

    _equip(client, skin.pk)
    _equip(client, skin.pk)

    connect_bonk(Client(), lone, token="t")
    assert _equip(client, skin.pk).status_code == 200


def test_one_wear_at_a_time_per_account(client, alice, skin):
    from django.core.cache import cache

    cache.add(f"wear:inflight:{alice[0].pk}", 1, timeout=15)

    reply = _equip(client, skin.pk)

    assert (reply.status_code, reply.json()["error"]) == (429, "wear_in_progress")


def test_not_linked(client, skin):
    reply = _equip(client, skin.pk)

    assert (reply.status_code, reply.json()["error"]) == (404, "not_linked")


@pytest.mark.parametrize("bad", [None, "12", 0, -1, True, 1.5])
def test_bad_skin_ids(client, alice, bad):
    reply = _equip(client, bad)

    assert (reply.status_code, reply.json()["error"]) == (400, "invalid_skin")


def test_unknown_skin(client, alice):
    reply = _equip(client, 999_999)

    assert (reply.status_code, reply.json()["error"]) == (404, "skin_not_found")


def test_needs_the_bot_token(client, alice, skin):
    reply = client.post(
        f"/api/bot/discord/{ALICE}/equip/",
        json.dumps({"skin_id": skin.pk}),
        content_type="application/json",
        HTTP_AUTHORIZATION="Bearer wrong",
    )

    assert reply.status_code == 401
