"""What's in each bonk.io avatar slot, for Wear's slot picker (owner,
2026-12-13): read from every login answer, kept on the account link, updated
by a Wear, and served by GET /api/bonk/slots/ (refreshed with login_auto.php
when it's old)."""

import time
from datetime import timedelta

import pytest
from django.utils import timezone

from accounts import bonk_tokens
from accounts.models import BonkAccountLink
from core.bonk.skin_codes import DEFAULT_SKIN_CODE
from integrations.bonk_api import _login_result
from tests.conftest import connect_bonk, load_bonk_fixture, make_bonk_token
from tests.factories import SKIN_CODE

pytestmark = pytest.mark.django_db

URL = "/api/bonk/slots/"
LOGIN_AUTO_URL = "https://bonk2.io/scripts/login_auto.php"
AVATAR_UPDATE_URL = "https://bonk2.io/scripts/avatar_update.php"
REMEMBER = "r" * 77
CODES = ["A1", "A2", DEFAULT_SKIN_CODE, DEFAULT_SKIN_CODE, "A5"]


def test_every_slot_comes_from_the_login_answer():
    answer = load_bonk_fixture("login_success")
    result = _login_result(answer, "TestPlayer")
    assert result.slot_codes == (answer["avatar1"], answer["avatar2"], *[DEFAULT_SKIN_CODE] * 3)
    # Not a string: unreadable; no avatar keys at all: unknown.
    assert _login_result({**answer, "avatar4": 7}, "x").slot_codes[3] is None
    bare = {k: v for k, v in answer.items() if not k.startswith("avatar")}
    assert _login_result(bare, "x").slot_codes is None


def test_a_refresh_keeps_the_slots(logged_in_client, user, mocked_http):
    link = connect_bonk(
        logged_in_client,
        user,
        token=make_bonk_token(exp=time.time() - 60),
        expires_in=-60,
        remember_token=REMEMBER,
    )
    answer = load_bonk_fixture("login_auto_success")
    answer.update(token=make_bonk_token(exp=time.time() + 86400), avatar2="NEW2")
    mocked_http.post(LOGIN_AUTO_URL, json=answer)

    bonk_tokens.usable_token(link)

    link.refresh_from_db()
    assert link.slot_codes[1] == "NEW2" and link.slots_seen_at is not None


def _with_slots(link, *, seen_ago=timedelta(seconds=10), active=2):
    BonkAccountLink.objects.filter(pk=link.pk).update(
        slot_codes=CODES, slots_seen_at=timezone.now() - seen_ago, active_slot=active
    )


def test_fresh_slots_are_served_without_asking_bonk(bonk_session_client, mocked_http):
    _with_slots(bonk_session_client.link)
    reply = bonk_session_client.get(URL).json()
    assert reply["ok"] and reply["connected"] and reply["active_slot"] == 2
    assert reply["account"] == bonk_session_client.player.username
    assert [s["skin_code"] for s in reply["slots"]] == CODES
    assert [s["default"] for s in reply["slots"]] == [False, False, True, True, False]
    assert [s["number"] for s in reply["slots"]] == [1, 2, 3, 4, 5]
    assert len(mocked_http.calls) == 0


def test_old_slots_are_refreshed_with_the_wear_token(logged_in_client, user, mocked_http):
    link = connect_bonk(logged_in_client, user, remember_token=REMEMBER)
    _with_slots(link, seen_ago=timedelta(hours=1))
    answer = load_bonk_fixture("login_auto_success")
    answer.update(
        token=make_bonk_token(exp=time.time() + 86400), avatar5="CHANGED", activeAvatarNumber=5
    )
    mocked_http.post(LOGIN_AUTO_URL, json=answer)

    reply = logged_in_client.get(URL).json()

    assert reply["slots"][4]["skin_code"] == "CHANGED" and reply["active_slot"] == 5
    assert len(mocked_http.calls) == 1


def test_if_bonk_cant_be_asked_the_stored_slots_still_come(logged_in_client, user, mocked_http):
    link = connect_bonk(logged_in_client, user, remember_token=REMEMBER)
    _with_slots(link, seen_ago=timedelta(hours=1))
    mocked_http.post(LOGIN_AUTO_URL, status=503, body="down")

    reply = logged_in_client.get(URL).json()

    assert reply["ok"] and [s["skin_code"] for s in reply["slots"]] == CODES


def test_without_a_wear_token_old_slots_are_served_as_they_are(bonk_session_client, mocked_http):
    _with_slots(bonk_session_client.link, seen_ago=timedelta(days=2))
    assert bonk_session_client.get(URL).json()["slots"][0]["skin_code"] == "A1"
    assert len(mocked_http.calls) == 0


def test_no_slots_known_yet(bonk_session_client):
    reply = bonk_session_client.get(URL).json()
    assert reply["connected"] and reply["slots"] is None


def test_no_bonk_account_yet(logged_in_client):
    reply = logged_in_client.get(URL).json()
    assert reply == {"ok": True, "connected": False, "slots": None, "active_slot": None}


def test_signed_out_is_told_to_sign_in(client):
    assert client.get(URL).status_code == 401


def test_a_wear_puts_its_code_in_its_slot(bonk_session_client, mocked_http):
    _with_slots(bonk_session_client.link)
    mocked_http.post(AVATAR_UPDATE_URL, json=load_bonk_fixture("avatar_update_success"))

    reply = bonk_session_client.post("/api/skins/wear-code/", {"skin_code": SKIN_CODE, "slot": "4"})

    assert reply.json()["ok"]
    link = BonkAccountLink.objects.get(pk=bonk_session_client.link.pk)
    assert link.slot_codes == ["A1", "A2", DEFAULT_SKIN_CODE, SKIN_CODE, "A5"]
