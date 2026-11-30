"""Staff token check (accounts/token_check.py): tries a bonk.io session token
once from the server, never keeping or echoing it."""

import base64
import json
import logging
import time

import pytest

from tests.factories import UserFactory
from tests.conftest import load_bonk_fixture

pytestmark = pytest.mark.django_db

FRIENDS_URL = "https://bonk2.io/scripts/friends.php"
URL = "/staff/bonk-token-check/"


def _jwt(**claims):
    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{part({'alg': 'HS256'})}.{part(claims)}.c2lnbmF0dXJl"


@pytest.fixture
def staff(client):
    client.force_login(UserFactory(username="Tulip", is_staff=True))
    return client


def test_only_staff_see_it(client):
    client.force_login(UserFactory(username="Player"))
    assert client.get(URL).status_code == 404


def test_accepted_from_the_server(staff, mocked_http, caplog):
    token = _jwt(uid="12348636", un="ArcBox", uip="203.0.113.9", exp=time.time() + 7200)
    mocked_http.post(FRIENDS_URL, json=load_bonk_fixture("friends_success"))

    with caplog.at_level(logging.DEBUG):
        response = staff.post(URL, {"token": token})

    result = response.context["result"]
    assert result["accepted"] is True
    assert (result["name"], result["bonk_id"], result["has_ip"]) == ("ArcBox", "12348636", True)
    assert 1.9 <= result["hours_left"] <= 2.0
    assert token not in response.content.decode(), "never shown back"
    assert token not in caplog.text, "never logged"
    assert len(mocked_http.calls) == 1


def test_refused_from_the_server(staff, mocked_http):
    mocked_http.post(FRIENDS_URL, json=load_bonk_fixture("friends_token_expired"))

    result = staff.post(URL, {"token": _jwt(un="ArcBox", uip="x", exp=time.time() + 3600)}).context[
        "result"
    ]

    assert result["accepted"] is False
    assert result["bonk_error"] == "token"


def test_not_a_token_never_reaches_bonk(staff, mocked_http):
    result = staff.post(URL, {"token": "hello"}).context["result"]

    assert result["looks_like_token"] is False
    assert len(mocked_http.calls) == 0
