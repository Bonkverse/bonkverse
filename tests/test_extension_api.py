"""The Bonkverse extension's sign-in (accounts/extension.py,
public_api/views/extension.py, ADR 0029).

A key comes from bonk.io's remember-me token (login_auto.php, mocked here)
or from a one-time code the connect page makes for an account signed in by
its own proof. With a key the extension may ask who it is, wear skins on
that account and sign out. The extension never moves accounts between
groups. Names are made up; bonk.io is mocked.
"""

import json
import time
from datetime import timedelta
from urllib.parse import parse_qs

import pytest
from django.test import Client
from django.utils import timezone

from accounts import groups
from accounts.models import (
    BonkAccountLink,
    BonkUser,
    DiscordLink,
    ExtensionConnectCode,
    ExtensionToken,
)
from integrations.bonk_api import LOGIN_SCRIPT, rate_limit_cooldowns
from tests.conftest import connect_bonk, load_bonk_fixture, make_bonk_token
from tests.factories import BonkPlayerFactory, SkinFactory, UserFactory

pytestmark = pytest.mark.django_db

LOGIN_AUTO_URL = "https://bonk2.io/scripts/login_auto.php"
AVATAR_URL = "https://bonk2.io/scripts/avatar_update.php"
REMEMBER = "r" * 64


@pytest.fixture(autouse=True)
def _on(settings):
    settings.EXTENSION_API_ENABLED = True
    settings.EXTENSION_API_MODE = "everyone"


def _auto_answer(**changes) -> dict:
    answer = load_bonk_fixture("login_auto_success")
    answer["token"] = make_bonk_token(exp=time.time() + 86400)
    answer.update(changes)
    return answer


INSTALL = "install-aaaa-1111"


def _post(client, path, body=None, key=None, **meta):
    extra = {"HTTP_AUTHORIZATION": f"Bearer {key}"} if key else {}
    extra.update(meta)
    if path in ("session/", "connect/") and isinstance(body, dict):
        body = {"install_id": INSTALL, **body}
    return client.post(
        f"/api/ext/v1/{path}", json.dumps(body or {}), content_type="application/json", **extra
    )


def _session(client, mocked_http, install_id=INSTALL, **answer):
    mocked_http.post(LOGIN_AUTO_URL, json=_auto_answer(**answer))
    return _post(client, "session/", {"remember_token": REMEMBER, "install_id": install_id})


# ── Automatic: bonk.io's remember-me token ──────────────────────────────


def test_a_remember_me_token_gets_a_key_for_its_account(client, mocked_http):
    response = _session(client, mocked_http)

    assert response.status_code == 201
    data = response.json()["data"]
    assert data["key"].startswith("bvx_")
    assert data["account"] == "TestPlayer"
    assert data["group"] == ["TestPlayer"]
    assert data["wear"] == "works"
    assert data["connected_for_wear"] is True
    sent = {k: v[0] for k, v in parse_qs(mocked_http.calls[0].request.body).items()}
    assert sent["rememberToken"] == REMEMBER
    # Only a hash of the key is stored.
    stored = ExtensionToken.objects.get()
    assert stored.source == ExtensionToken.BONK_REMEMBER
    assert data["key"] not in stored.token_hash


def test_the_remember_me_token_is_kept_for_wear_but_isnt_a_password_sign_in(client, mocked_http):
    _session(client, mocked_http)

    link = BonkAccountLink.objects.get(user__username="TestPlayer")
    assert link.remember_status == BonkAccountLink.REMEMBER_ACTIVE
    assert link.remember_token() == REMEMBER
    assert link.password_proven_at is None


def test_the_extension_never_moves_an_account_out_of_its_group(client, mocked_http):
    """Owner (2026-11-29): taking an account back stays with a sign-in on the
    site. TestPlayer never used its password here, as an alt added by a room
    code: a password sign-in from elsewhere would take it out of the group."""
    main = UserFactory(username="AliceMain")
    player = UserFactory(username="TestPlayer")
    groups.join(main, player)

    _session(client, mocked_http)

    player.refresh_from_db()
    main.refresh_from_db()
    assert player.account_group_id is not None
    assert player.account_group_id == main.account_group_id


def test_a_link_that_never_kept_a_wear_token_keeps_this_one(client, mocked_http):
    """Fresh start (owner, 2026-11-30): a link without a remember-me token
    (an old unticked box included) keeps the one the extension brings."""
    player = UserFactory(username="TestPlayer")
    bonk_player = BonkPlayerFactory(bonk_id=1234567, username="TestPlayer")
    connect_bonk(Client(), player, player=bonk_player, token="old")

    _session(client, mocked_http)

    link = BonkAccountLink.objects.get(user=player)
    assert link.remember_status == BonkAccountLink.REMEMBER_ACTIVE
    assert link.remember_token() == REMEMBER
    assert link.bonk_token() not in (None, "old")


def test_an_extension_sign_in_keeps_an_earlier_password_sign_in(client, mocked_http):
    player = UserFactory(username="TestPlayer")
    bonk_player = BonkPlayerFactory(bonk_id=1234567, username="TestPlayer")
    link = connect_bonk(Client(), player, player=bonk_player)
    proven = timezone.now() - timedelta(days=3)
    BonkAccountLink.objects.filter(pk=link.pk).update(password_proven_at=proven)

    _session(client, mocked_http)

    link.refresh_from_db()
    assert link.password_proven_at == proven


def test_an_extension_sign_in_leaves_an_existing_link_as_it_is(client, mocked_http):
    player = UserFactory(username="TestPlayer")
    bonk_player = BonkPlayerFactory(bonk_id=1234567, username="TestPlayer")
    link = connect_bonk(Client(), player, player=bonk_player)
    BonkAccountLink.objects.filter(pk=link.pk).update(active=False, scopes={"friends": False})

    _session(client, mocked_http)

    link.refresh_from_db()
    assert (link.active, link.scopes) == (False, {"friends": False})


def test_an_extension_sign_in_keeps_a_discord_link_imported_from_bonxbot(client, mocked_http):
    """Only the owner's own proof ends an import (discord_link.end_imported_link)."""
    player = UserFactory(username="TestPlayer")
    DiscordLink.objects.create(discord_user_id=555, account=player, source=DiscordLink.IMPORT)

    _session(client, mocked_http)

    assert DiscordLink.objects.filter(account=player, source=DiscordLink.IMPORT).exists()


def test_forget_wear_token_in_settings_stays_forgotten(client, mocked_http):
    """ "Forget Wear token" keeps no remember-me token from the extension
    either; the day's session token still works."""
    from accounts import bonk_tokens

    player = UserFactory(username="TestPlayer")
    bonk_player = BonkPlayerFactory(bonk_id=1234567, username="TestPlayer")
    link = connect_bonk(Client(), player, player=bonk_player, remember_token="k" * 40)
    bonk_tokens.forget_wear_token(link)

    _session(client, mocked_http)

    link.refresh_from_db()
    assert link.remember_status == BonkAccountLink.REMEMBER_OPTED_OUT
    assert link.remember_token_encrypted is None
    assert link.bonk_token() is not None


def test_another_device_with_the_same_browser_keeps_its_key(client, mocked_http):
    """Two computers both "Firefox on Windows": neither signs the other out."""
    first = _session(client, mocked_http, install_id="install-aaaa-1111").json()["data"]["key"]
    _session(client, mocked_http, install_id="install-bbbb-2222")

    assert client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {first}").status_code == 200
    assert ExtensionToken.objects.filter(revoked_at__isnull=True).count() == 2


def test_making_keys_is_rate_limited(client, mocked_http, settings):
    settings.RATE_LIMITS = {**settings.RATE_LIMITS, "extension_signin": "2/h"}
    mocked_http.post(LOGIN_AUTO_URL, json=_auto_answer())

    codes = [_post(client, "session/", {"remember_token": REMEMBER}).status_code for _ in range(3)]

    assert codes == [201, 201, 429]


def test_the_whole_site_s_sign_ins_are_capped(client, mocked_http, settings):
    """Junk tokens from many IPs can't spend bonk.io's login_auto.php budget."""
    settings.RATE_LIMITS = {**settings.RATE_LIMITS, "extension_signin_all": "2/h"}
    mocked_http.post(LOGIN_AUTO_URL, json=_auto_answer())

    junk = [
        _post(client, "session/", {"remember_token": "short"}, REMOTE_ADDR=f"198.51.100.{n}")
        for n in range(5)
    ]
    answers = [
        _post(client, "session/", {"remember_token": REMEMBER}, REMOTE_ADDR=f"203.0.113.{n}")
        for n in range(3)
    ]

    assert {r.status_code for r in junk} == {400}  # junk doesn't spend the cap
    assert [r.status_code for r in answers] == [201, 201, 503]
    assert answers[2].json()["error"] == "busy"
    assert answers[2].json()["retry_after"] > 0
    assert len(mocked_http.calls) == 2


@pytest.mark.parametrize("install_id", [None, "", "short", "x" * 65, "has space here", 42])
def test_a_sign_in_needs_an_install_id(client, mocked_http, install_id):
    body = {"remember_token": REMEMBER, "install_id": install_id}

    response = _post(client, "session/", body)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_install_id"
    assert len(mocked_http.calls) == 0


def test_an_account_keeps_at_most_20_live_keys(client, mocked_http, monkeypatch):
    from accounts import extension

    monkeypatch.setattr(extension, "MAX_LIVE_KEYS", 3)
    keys = [
        _session(client, mocked_http, install_id=f"install-{n:04d}").json()["data"]["key"]
        for n in range(4)
    ]

    assert ExtensionToken.objects.filter(revoked_at__isnull=True).count() == 3
    assert client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {keys[0]}").status_code == 401
    assert client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {keys[3]}").status_code == 200


def test_idle_keys_don_t_count_toward_the_cap(client, mocked_http, monkeypatch):
    from accounts import extension

    monkeypatch.setattr(extension, "MAX_LIVE_KEYS", 2)
    _session(client, mocked_http, install_id="install-idle-0001")
    ExtensionToken.objects.update(
        created_at=timezone.now() - timedelta(days=200),
        last_used_at=timezone.now() - timedelta(days=100),
    )
    keys = [
        _session(client, mocked_http, install_id=f"install-new-{n:04d}").json()["data"]["key"]
        for n in range(2)
    ]

    for key in keys:
        assert client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {key}").status_code == 200


def test_ended_keys_are_cleared_after_90_days(client, mocked_http):
    _session(client, mocked_http, install_id="install-old-1111")
    ExtensionToken.objects.update(revoked_at=timezone.now() - timedelta(days=91))

    _session(client, mocked_http, install_id="install-new-2222")

    assert list(ExtensionToken.objects.values_list("install_id", flat=True)) == ["install-new-2222"]


def test_the_same_browser_signing_in_again_replaces_its_key(client, mocked_http):
    first = _session(client, mocked_http).json()["data"]["key"]
    second = _session(client, mocked_http).json()["data"]["key"]

    assert ExtensionToken.objects.filter(revoked_at__isnull=True).count() == 1
    assert client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {first}").status_code == 401
    assert client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {second}").status_code == 200


def test_a_revoked_remember_me_token_is_refused(client, mocked_http):
    mocked_http.post(LOGIN_AUTO_URL, json=load_bonk_fixture("login_auto_not_found"))

    response = _post(client, "session/", {"remember_token": REMEMBER})

    assert response.status_code == 401
    assert response.json()["error"] == "remember_token_rejected"
    assert not ExtensionToken.objects.exists()


@pytest.mark.parametrize("token", ["", "short", "x" * 300, "has\nnewline" * 3, 12345])
def test_something_that_isnt_a_remember_me_token_never_reaches_bonk(client, mocked_http, token):
    response = _post(client, "session/", {"remember_token": token})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_remember_token"
    assert len(mocked_http.calls) == 0


def test_during_bonks_pause_nothing_is_sent(client, mocked_http):
    """bonk.io's login pause stops every script (docs/bonk/login-rate-limit.md)."""
    rate_limit_cooldowns.for_script(LOGIN_SCRIPT).start(600)
    try:
        response = _post(client, "session/", {"remember_token": REMEMBER})
    finally:
        rate_limit_cooldowns.reset()

    assert response.status_code == 503
    assert response.json()["error"] == "paused"
    assert response.json()["retry_after"] > 0
    assert len(mocked_http.calls) == 0


def test_a_staff_account_cant_be_reached_by_a_bonk_name(client, mocked_http):
    UserFactory(username="TestPlayer", is_staff=True)

    response = _session(client, mocked_http)

    assert response.status_code == 403
    assert response.json()["error"] == "protected_account"
    assert not ExtensionToken.objects.exists()


# ── On the site: the connect code ───────────────────────────────────────


def _signed_in(client, user, *, code_only=False):
    client.force_login(user)
    if code_only:
        session = client.session
        session[groups.CODE_ONLY_KEY] = [user.pk]
        session.save()


def _code_from_page(client) -> str:
    response = client.post("/extension/connect/")
    assert response.status_code == 200
    return response.context["code"].code


def test_the_connect_page_hands_over_a_code_that_gets_a_key(client):
    alice = UserFactory(username="Alice")
    _signed_in(client, alice)
    code = _code_from_page(client)

    response = _post(Client(), "connect/", {"code": code})

    assert response.status_code == 201
    assert response.json()["data"]["account"] == "Alice"
    assert ExtensionToken.objects.get().source == ExtensionToken.SITE_CONNECT


def test_a_code_works_once(client):
    _signed_in(client, UserFactory(username="Alice"))
    code = _code_from_page(client)
    _post(Client(), "connect/", {"code": code})

    again = _post(Client(), "connect/", {"code": code})

    assert again.status_code == 400
    assert again.json()["error"] == "invalid_code"
    assert ExtensionToken.objects.count() == 1


def test_a_code_expires(client):
    _signed_in(client, UserFactory(username="Alice"))
    code = _code_from_page(client)
    ExtensionConnectCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

    response = _post(Client(), "connect/", {"code": code})

    assert response.status_code == 410
    assert response.json()["error"] == "code_expired"


def test_a_new_code_cancels_the_last(client):
    _signed_in(client, UserFactory(username="Alice"))
    first = _code_from_page(client)
    _code_from_page(client)

    assert _post(Client(), "connect/", {"code": first}).json()["error"] == "invalid_code"


def test_a_room_code_sign_in_cant_connect_the_extension(client):
    """A room code can be relayed: it isn't the account's own proof (ADR 0026)."""
    alice = UserFactory(username="Alice")
    _signed_in(client, alice, code_only=True)

    response = client.post("/extension/connect/")

    assert response.context["code"] is None
    assert not ExtensionConnectCode.objects.exists()


def test_the_connect_page_needs_a_sign_in(client):
    response = client.get("/extension/connect/")

    assert response.status_code == 302


# ── With a key ──────────────────────────────────────────────────────────


@pytest.fixture
def keyed(client, mocked_http):
    """A key for TestPlayer, and the account."""
    key = _session(client, mocked_http).json()["data"]["key"]
    return key, BonkUser.objects.get(username="TestPlayer")


def test_an_alt_s_key_doesnt_reveal_the_person_s_other_accounts(client, keyed):
    """Only where the site shows them ("Also plays as…")."""
    key, player = keyed
    main = UserFactory(username="AliceMain")
    groups.join(main, player)

    data = client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {key}").json()["data"]

    assert data["account"] == "TestPlayer"
    assert data["main"] == "TestPlayer"
    assert data["group"] == ["TestPlayer"]


def test_me_names_the_group_when_it_shows_on_profiles(client, keyed):
    key, player = keyed
    main = UserFactory(username="AliceMain")
    groups.join(main, player)
    main.refresh_from_db()
    main.account_group.show_on_profiles = True
    main.account_group.save(update_fields=["show_on_profiles"])

    data = client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {key}").json()["data"]

    assert data["main"] == "AliceMain"
    assert sorted(data["group"]) == ["AliceMain", "TestPlayer"]


def test_the_main_s_key_names_the_group(client):
    main = UserFactory(username="AliceMain")
    groups.join(main, UserFactory(username="AliceAlt"))
    _signed_in(client, main)
    key = _post(Client(), "connect/", {"code": _code_from_page(client)}).json()["data"]["key"]

    data = Client().get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {key}").json()["data"]

    assert sorted(data["group"]) == ["AliceAlt", "AliceMain"]


def test_a_key_unused_for_90_days_stops_working_and_leaves_settings(client, keyed):
    key, player = keyed
    ExtensionToken.objects.update(
        last_used_at=timezone.now() - timedelta(days=91),
        created_at=timezone.now() - timedelta(days=200),
    )

    assert client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {key}").status_code == 401
    client.force_login(player)
    assert b"Not signed in anywhere" in client.get("/settings/profile/").content


def test_the_connect_page_s_code_is_never_cached(client):
    _signed_in(client, UserFactory(username="Alice"))

    response = client.post("/extension/connect/")

    assert "no-store" in response["Cache-Control"]


@pytest.mark.parametrize(
    "header", ["", "Bearer ", "Bearer bvx_nope", "Bearer not-a-key", "Basic abc"]
)
def test_no_or_a_wrong_key_is_refused(client, header):
    response = client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=header)

    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"


def test_signing_out_ends_the_key(client, keyed):
    key, _ = keyed

    assert _post(client, "signout/", key=key).status_code == 200
    assert client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {key}").status_code == 401


def test_after_signing_out_the_remember_me_token_can_t_sign_back_in(client, keyed, mocked_http):
    key, _ = keyed
    _post(client, "signout/", key=key)
    calls = len(mocked_http.calls)

    response = _session(client, mocked_http)

    assert response.status_code == 403
    assert response.json()["error"] == "signed_out"
    assert len(mocked_http.calls) == calls  # refused before bonk.io is asked
    assert not ExtensionToken.objects.filter(revoked_at__isnull=True).exists()


def test_the_connect_page_clears_another_account_s_sign_out_on_that_install(
    client, keyed, mocked_http
):
    """A signs out on this browser; B connects here: the browser signs in again."""
    key, _ = keyed
    _post(client, "signout/", key=key)
    bob = UserFactory(username="Bob")
    _signed_in(client, bob)

    assert _post(Client(), "connect/", {"code": _code_from_page(client)}).status_code == 201
    assert not ExtensionToken.objects.filter(signed_out=True).exists()
    assert _session(Client(), mocked_http).status_code == 201


def test_during_bonks_pause_the_site_wide_cap_isn_t_spent(client, mocked_http, settings):
    settings.RATE_LIMITS = {**settings.RATE_LIMITS, "extension_signin_all": "1/h"}
    rate_limit_cooldowns.for_script(LOGIN_SCRIPT).start(600)
    try:
        assert _session(client, mocked_http).status_code == 503
    finally:
        rate_limit_cooldowns.reset()

    assert _session(client, mocked_http).status_code == 201


def test_a_typed_bonk_password_signs_a_signed_out_install_back_in(client, keyed, mocked_http):
    """Typing the password with Remember me is asking to sign in; bonk's
    automatic login isn't."""
    key, _ = keyed
    _post(client, "signout/", key=key)
    assert _session(client, mocked_http).status_code == 403

    mocked_http.post(LOGIN_AUTO_URL, json=_auto_answer())
    typed = _post(client, "session/", {"remember_token": REMEMBER, "typed": True})

    assert typed.status_code == 201
    assert not ExtensionToken.objects.filter(signed_out=True).exists()
    assert _session(client, mocked_http).status_code == 201  # the hold is gone


def test_typed_must_be_true_not_just_truthy(client, keyed, mocked_http):
    key, _ = keyed
    _post(client, "signout/", key=key)
    mocked_http.post(LOGIN_AUTO_URL, json=_auto_answer())

    response = _post(client, "session/", {"remember_token": REMEMBER, "typed": "yes"})

    assert response.status_code == 403


def test_another_install_can_still_sign_in_after_one_signed_out(client, keyed, mocked_http):
    key, _ = keyed
    _post(client, "signout/", key=key)

    assert _session(client, mocked_http, install_id="install-bbbb-2222").status_code == 201


def test_the_connect_page_signs_a_signed_out_install_back_in(client, keyed, mocked_http):
    key, player = keyed
    _post(client, "signout/", key=key)
    _signed_in(client, player)
    assert _post(Client(), "connect/", {"code": _code_from_page(client)}).status_code == 201
    client.logout()
    assert _session(Client(), mocked_http).status_code == 201


def test_wear_puts_a_skin_on_the_key_s_account(client, keyed, mocked_http):
    key, player = keyed
    skin = SkinFactory()
    mocked_http.post(AVATAR_URL, json={"r": "success"})

    response = _post(client, "wear/", {"skin_id": skin.pk}, key=key)

    assert response.status_code == 200, response.json()
    assert response.json()["data"]["account"] == "TestPlayer"
    assert response.json()["data"]["skin_id"] == skin.pk


def test_wear_on_an_account_not_connected_for_wear(client):
    alice = UserFactory(username="Alice")
    _signed_in(client, alice)
    key = _post(Client(), "connect/", {"code": _code_from_page(client)}).json()["data"]["key"]

    response = _post(Client(), "wear/", {"skin_id": SkinFactory().pk}, key=key)

    assert response.status_code == 409
    assert response.json()["error"] == "not_connected"


@pytest.mark.parametrize("body", [{}, {"skin_id": "1"}, {"skin_id": True}, {"skin_id": -1}])
def test_wear_needs_a_skin_id(client, keyed, body):
    key, _ = keyed

    assert _post(client, "wear/", body, key=key).json()["error"] == "invalid_skin"


def test_wear_shares_the_site_s_per_account_limit(client, keyed, mocked_http):
    key, _ = keyed
    skin = SkinFactory()
    mocked_http.post(AVATAR_URL, json={"r": "success"})

    codes = [_post(client, "wear/", {"skin_id": skin.pk}, key=key).status_code for _ in range(3)]

    assert codes[-1] == 429


# ── Off, and Settings ───────────────────────────────────────────────────


def test_everything_is_off_until_enabled(client, settings, keyed, mocked_http):
    key, player = keyed
    settings.EXTENSION_API_ENABLED = False
    calls = len(mocked_http.calls)

    assert client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {key}").status_code == 404
    for path in ("session/", "connect/", "wear/", "signout/"):
        assert (
            _post(
                client, path, {"remember_token": REMEMBER, "code": "ABCD2345"}, key=key
            ).status_code
            == 404
        )
    assert len(mocked_http.calls) == calls
    client.force_login(player)
    assert client.get("/extension/connect/").status_code == 404


def test_settings_lists_and_signs_out_an_extension(client, keyed):
    key, player = keyed
    client.force_login(player)

    page = client.get("/settings/profile/")
    assert b"Bonkverse extension" in page.content
    token = ExtensionToken.objects.get()
    client.post("/accounts/extension/remove/", {"token": token.pk, "next": "/settings/profile/"})

    assert client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {key}").status_code == 401
    assert ExtensionToken.objects.get().signed_out


@pytest.mark.parametrize("value", ["", "abc", "99999"])
def test_settings_sign_out_with_a_bad_id_changes_nothing(client, keyed, value):
    key, player = keyed
    client.force_login(player)

    response = client.post("/accounts/extension/remove/", {"token": value})

    assert response.status_code == 302
    assert Client().get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {key}").status_code == 200


def test_settings_cant_sign_out_someone_else_s_extension(client, keyed):
    key, _ = keyed
    other = UserFactory(username="Mallory")
    client.force_login(other)

    client.post("/accounts/extension/remove/", {"token": ExtensionToken.objects.get().pk})

    assert Client().get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {key}").status_code == 200


# ── Staff only (EXTENSION_API_ENABLED=staff) ─────────────────────────


@pytest.fixture
def staff_only(settings):
    settings.EXTENSION_API_MODE = "staff"


def test_staff_only_signs_in_a_staff_account(client, mocked_http, staff_only):
    """A staff account linked to its bonk.io account (an unlinked one is
    protected from bonk.io sign-ins either way)."""
    staff = UserFactory(username="TestPlayer", is_staff=True)
    connect_bonk(Client(), staff, player=BonkPlayerFactory(bonk_id=1234567, username="TestPlayer"))

    assert _session(client, mocked_http).status_code == 201


def test_staff_only_refuses_everyone_else_without_making_an_account(
    client, mocked_http, staff_only
):
    response = _session(client, mocked_http)

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"
    assert not BonkUser.objects.filter(username__iexact="TestPlayer").exists()
    assert not ExtensionToken.objects.exists()


def test_staff_only_hides_the_connect_page_and_card_from_everyone_else(client, staff_only):
    player = UserFactory(username="Alice")
    _signed_in(client, player)

    assert client.get("/extension/connect/").status_code == 404
    assert b"Bonkverse extension" not in client.get("/settings/profile/").content

    player.is_staff = True
    player.save(update_fields=["is_staff"])
    assert client.get("/extension/connect/").status_code == 200
    assert b"Bonkverse extension" in client.get("/settings/profile/").content


def test_staff_only_connect_works_for_staff(client, staff_only):
    _signed_in(client, UserFactory(username="Alice", is_staff=True))

    assert _post(Client(), "connect/", {"code": _code_from_page(client)}).status_code == 201


def test_a_key_stops_answering_when_its_account_isn_t_staff(client, keyed, settings):
    key, _ = keyed
    settings.EXTENSION_API_MODE = "staff"

    response = client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {key}")

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("value", "mode"),
    [("1", "everyone"), ("staff", "staff"), (" Staff ", "staff"), ("", ""), ("0", ""), ("yes", "")],
)
def test_the_setting_s_values(monkeypatch, value, mode):
    import importlib

    from bonk_skin_search import settings as site_settings

    monkeypatch.setenv("EXTENSION_API_ENABLED", value)
    reloaded = importlib.reload(site_settings)
    try:
        assert (reloaded.EXTENSION_API_MODE, reloaded.EXTENSION_API_ENABLED) == (mode, bool(mode))
    finally:
        monkeypatch.delenv("EXTENSION_API_ENABLED")
        importlib.reload(site_settings)


# ── version/ (the update reminder) ───────────────────────────────────


def test_version_answers_the_newest_version_even_with_the_sign_in_off(client, settings):
    settings.EXTENSION_API_ENABLED = False
    settings.EXTENSION_LATEST_VERSION = "1.2.0"
    settings.EXTENSION_CHROME_URL = "https://chromewebstore.google.com/detail/x"
    settings.EXTENSION_FIREFOX_URL = ""

    response = client.get("/api/ext/v1/version/")

    assert response.status_code == 200
    assert response.json()["data"] == {
        "latest": "1.2.0",
        "chrome_url": "https://chromewebstore.google.com/detail/x",
        "firefox_url": None,
    }
    assert "max-age=3600" in response["Cache-Control"]


def test_version_is_null_until_set(client, settings):
    settings.EXTENSION_LATEST_VERSION = ""

    assert client.get("/api/ext/v1/version/").json()["data"]["latest"] is None


def test_version_is_get_only(client):
    assert client.post("/api/ext/v1/version/").status_code == 405


# ── Connecting the account playing on bonk.io (?account=) ────────────


def _in_one_group_signed_in(client, main, alt):
    groups.join(main, alt)
    main.refresh_from_db()
    alt.refresh_from_db()
    client.force_login(main)
    session = client.session
    session[groups.SIGNED_IN_KEY] = [main.pk, alt.pk]
    session.save()


def test_the_connect_page_links_the_account_the_extension_asked_for(client):
    """Signed in as the main; the extension is playing as an alt in the menu."""
    main, alt = UserFactory(username="Tulip"), UserFactory(username="ArcBox")
    _in_one_group_signed_in(client, main, alt)

    page = client.get("/extension/connect/?account=arcbox")
    assert page.context["target"] == alt
    code = client.post("/extension/connect/", {"account": "arcbox"}).context["code"].code

    answer = _post(Client(), "connect/", {"code": code}).json()["data"]
    assert answer["account"] == "ArcBox"
    main.refresh_from_db()
    assert client.session["_auth_user_id"] == str(main.pk), (
        "the site's active account didn't change"
    )


def test_an_account_not_signed_in_here_gets_a_way_to_add_it(client):
    _signed_in(client, UserFactory(username="Tulip"))
    UserFactory(username="Stranger")

    page = client.get("/extension/connect/?account=Stranger")

    assert page.context["target"] is None
    assert page.context["can_connect"] is False
    assert "add=1" in page.context["add_url"] and "username=Stranger" in page.context["add_url"]
    assert "account%3DStranger" in page.context["add_url"], "comes back to this page after"
    assert client.post("/extension/connect/", {"account": "Stranger"}).context["code"] is None


def test_staff_only_opens_to_a_staff_account_s_alts(client, settings):
    settings.EXTENSION_API_MODE = "staff"
    main = UserFactory(username="Tulip", is_staff=True)
    alt = UserFactory(username="ArcBox")
    _in_one_group_signed_in(client, main, alt)

    code = client.post("/extension/connect/", {"account": "ArcBox"}).context["code"].code

    assert _post(Client(), "connect/", {"code": code}).status_code == 201


def test_staff_only_still_refuses_an_account_with_no_staff_in_its_group(client, settings):
    settings.EXTENSION_API_MODE = "staff"
    main, alt = UserFactory(username="Someone"), UserFactory(username="TheirAlt")
    _in_one_group_signed_in(client, main, alt)

    assert client.get("/extension/connect/?account=TheirAlt").status_code == 404


# ── Any bonk.io login: the session token (phase 3 rework, 2026-11-30) ───

FRIENDS_URL = "https://bonk2.io/scripts/friends.php"


def _session_token(**fields) -> str:
    return make_bonk_token(
        exp=time.time() + 86400, **{"un": "TestPlayer", "uid": 1234567, "uip": "x", **fields}
    )


def _by_session_token(client, mocked_http, token=None, *, friends="friends_success", **body):
    mocked_http.post(FRIENDS_URL, json=load_bonk_fixture(friends))
    return _post(client, "session/", {"session_token": token or _session_token(), **body})


def test_a_session_token_from_any_login_gets_a_key(client, mocked_http):
    token = _session_token()
    response = _by_session_token(client, mocked_http, token)

    assert response.status_code == 201
    data = response.json()["data"]
    assert data["account"] == "TestPlayer"
    assert data["wear"] == "works"
    # Checked with one friends.php call (not a login).
    assert len(mocked_http.calls) == 1
    assert mocked_http.calls[0].request.url == FRIENDS_URL
    assert parse_qs(mocked_http.calls[0].request.body)["token"] == [token]
    link = BonkAccountLink.objects.get(user__username="TestPlayer")
    assert link.bonk_player.bonk_id == 1234567
    assert link.bonk_token() == token
    assert link.remember_token() is None
    assert link.password_proven_at is None
    assert ExtensionToken.objects.get().source == ExtensionToken.BONK_REMEMBER


def test_a_session_token_keeps_a_stored_wear_token(client, mocked_http):
    player = UserFactory(username="TestPlayer")
    bonk_player = BonkPlayerFactory(bonk_id=1234567, username="TestPlayer")
    connect_bonk(Client(), player, player=bonk_player, remember_token="k" * 40)

    _by_session_token(client, mocked_http)

    link = BonkAccountLink.objects.get(user=player)
    assert link.remember_token() == "k" * 40


def test_a_session_token_bonk_refuses_gets_no_key(client, mocked_http):
    response = _by_session_token(client, mocked_http, friends="friends_token_expired")

    assert response.status_code == 401
    assert response.json()["error"] == "session_token_rejected"
    assert not ExtensionToken.objects.exists()
    assert not BonkUser.objects.filter(username="TestPlayer").exists()


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        make_bonk_token(exp=time.time() - 10, un="TestPlayer", uid=1234567),
        make_bonk_token(exp=time.time() + 30, un="TestPlayer", uid=1234567),
        make_bonk_token(exp=time.time() + 30 * 86400, un="TestPlayer", uid=1234567),
        make_bonk_token(exp=time.time() + 86400, un="", uid=1234567),
        make_bonk_token(exp=time.time() + 86400, un="TestPlayer", uid="abc"),
    ],
)
def test_an_unreadable_or_spent_session_token_never_reaches_bonk(client, mocked_http, token):
    response = _post(client, "session/", {"session_token": token})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_session_token"
    assert len(mocked_http.calls) == 0


def test_a_session_token_respects_a_sign_out_unless_typed(client, keyed, mocked_http):
    key, _player = keyed
    _post(client, "signout/", key=key)

    refused = _by_session_token(client, mocked_http)
    typed = _by_session_token(client, mocked_http, typed=True)

    assert refused.json()["error"] == "signed_out"
    assert typed.status_code == 201


def test_staff_only_refuses_a_session_token_without_making_an_account(
    client, mocked_http, staff_only
):
    response = _by_session_token(client, mocked_http)

    assert response.status_code == 404
    assert not BonkUser.objects.filter(username="TestPlayer").exists()


# ── With a key: newer tokens (token/) ───────────────────────────────────


def test_a_newer_session_token_is_kept_without_asking_bonk(client, keyed, mocked_http):
    key, player = keyed
    calls = len(mocked_http.calls)
    newer = make_bonk_token(exp=time.time() + 2 * 86400, un="TestPlayer", uid=1234567)

    response = _post(client, "token/", {"session_token": newer}, key=key)

    assert response.status_code == 200
    assert response.json()["data"]["kept"] == {"session_token": True, "remember_token": False}
    assert len(mocked_http.calls) == calls
    assert BonkAccountLink.objects.get(user=player).bonk_token() == newer


def test_a_session_token_lasting_longer_than_bonk_gives_is_refused(client, keyed):
    """token/ doesn't ask bonk.io: a made-up token mustn't outlast real ones."""
    key, player = keyed
    forever = make_bonk_token(exp=time.time() + 365 * 86400, un="TestPlayer", uid=1234567)

    response = _post(client, "token/", {"session_token": forever}, key=key)

    assert response.status_code == 400
    assert BonkAccountLink.objects.get(user=player).bonk_token() != forever


def test_another_account_s_session_token_is_refused(client, keyed):
    key, player = keyed
    other = make_bonk_token(exp=time.time() + 2 * 86400, un="Someone", uid=999)

    response = _post(client, "token/", {"session_token": other}, key=key)

    assert response.status_code == 409
    assert response.json()["error"] == "wrong_account"


def test_a_remember_me_token_already_kept_isn_t_checked_again(client, keyed, mocked_http):
    key, _player = keyed
    calls = len(mocked_http.calls)

    response = _post(client, "token/", {"remember_token": REMEMBER}, key=key)

    assert response.json()["data"]["kept"]["remember_token"] is False
    assert len(mocked_http.calls) == calls


def test_a_new_remember_me_token_is_checked_once_and_kept(client, keyed, mocked_http):
    key, player = keyed
    mocked_http.post(LOGIN_AUTO_URL, json=_auto_answer())

    response = _post(client, "token/", {"remember_token": "n" * 64}, key=key)

    assert response.json()["data"]["kept"]["remember_token"] is True
    assert BonkAccountLink.objects.get(user=player).remember_token() == "n" * 64


def test_another_account_s_remember_me_token_is_refused(client, keyed, mocked_http):
    key, player = keyed
    mocked_http.post(LOGIN_AUTO_URL, json=_auto_answer(id=999, username="Someone"))

    response = _post(client, "token/", {"remember_token": "n" * 64}, key=key)

    assert response.status_code == 409
    assert BonkAccountLink.objects.get(user=player).remember_token() == REMEMBER


def test_token_needs_a_key(client):
    assert _post(client, "token/", {"session_token": _session_token()}).status_code == 401


# ── Alts follow a linked main (alt/) ───────────────────────────────────


def _main_with_alt(client, mocked_http):
    """A key for TestPlayer, the main of a group with AltBox."""
    key, main = _session(client, mocked_http).json()["data"]["key"], None
    main = BonkUser.objects.get(username="TestPlayer")
    alt = UserFactory(username="AltBox")
    groups.join(main, alt)
    return key, main, alt


def test_the_main_s_key_gets_a_key_for_its_alt(client, mocked_http):
    key, _main, alt = _main_with_alt(client, mocked_http)

    response = _post(client, "alt/", {"account": "altbox"}, key=key)

    assert response.status_code == 201
    data = response.json()["data"]
    assert data["account"] == "AltBox"
    issued = ExtensionToken.objects.get(user=alt)
    assert issued.source == ExtensionToken.FROM_MAIN
    assert issued.install_id == INSTALL
    # The alt's key doesn't reveal the person's other accounts.
    assert data["group"] == ["AltBox"]


def test_an_alt_s_key_never_gets_the_main_s(client, mocked_http):
    key, _main, _alt = _main_with_alt(client, mocked_http)
    alt_key = _post(client, "alt/", {"account": "AltBox"}, key=key).json()["data"]["key"]

    response = _post(client, "alt/", {"account": "TestPlayer"}, key=alt_key)

    assert response.status_code == 403
    assert response.json()["error"] == "not_main"


def test_an_ungrouped_key_gets_nothing(client, keyed):
    key, _player = keyed
    UserFactory(username="AltBox")

    response = _post(client, "alt/", {"account": "AltBox"}, key=key)

    assert response.json()["error"] == "not_main"


def test_an_account_outside_the_group_is_refused(client, mocked_http):
    key, _main, _alt = _main_with_alt(client, mocked_http)
    UserFactory(username="Stranger")

    response = _post(client, "alt/", {"account": "Stranger"}, key=key)

    assert response.status_code == 404
    assert response.json()["error"] == "not_in_group"


def test_an_alt_unlinked_here_stays_unlinked(client, mocked_http):
    key, _main, _alt = _main_with_alt(client, mocked_http)
    alt_key = _post(client, "alt/", {"account": "AltBox"}, key=key).json()["data"]["key"]
    _post(client, "signout/", key=alt_key)

    response = _post(client, "alt/", {"account": "AltBox"}, key=key)

    assert response.json()["error"] == "signed_out"


def test_the_alt_s_key_outlives_the_main_s(client, mocked_http):
    key, _main, _alt = _main_with_alt(client, mocked_http)
    alt_key = _post(client, "alt/", {"account": "AltBox"}, key=key).json()["data"]["key"]

    _post(client, "signout/", key=key)

    assert client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {alt_key}").status_code == 200


def test_wear_says_needs_password_for_an_account_without_a_token(client, mocked_http):
    key, _main, _alt = _main_with_alt(client, mocked_http)
    alt_key = _post(client, "alt/", {"account": "AltBox"}, key=key).json()["data"]["key"]

    me = client.get("/api/ext/v1/me/", HTTP_AUTHORIZATION=f"Bearer {alt_key}").json()["data"]

    assert me["wear"] == "needs_password"
    assert me["connected_for_wear"] is False


# ── The connect page links by itself; the background check ────────────


def test_the_connect_page_links_without_a_button(client):
    alice = UserFactory(username="Alice")
    _signed_in(client, alice)

    response = client.get("/extension/connect/")

    assert response.context["code"] is not None
    assert b"Connect Alice</button>" not in response.content
    assert _post(Client(), "connect/", {"code": response.context["code"].code}).status_code == 201


def test_a_code_only_alt_links_when_its_main_signed_in_here(client):
    """ "The account or its main" (owner, 2026-11-30)."""
    main = UserFactory(username="AliceMain")
    alt = UserFactory(username="AliceAlt")
    groups.join(main, alt)
    _in_one_group_signed_in(client, main, alt)
    session = client.session
    session[groups.CODE_ONLY_KEY] = [alt.pk]
    session.save()

    response = client.get("/extension/connect/?account=AliceAlt")

    assert response.context["code"] is not None
    assert ExtensionConnectCode.objects.get().account == alt


def test_a_code_only_account_without_its_main_still_can_t(client):
    main = UserFactory(username="AliceMain")
    alt = UserFactory(username="AliceAlt")
    groups.join(main, alt)
    _signed_in(client, alt, code_only=True)

    response = client.get("/extension/connect/?account=AliceAlt")

    assert response.context["code"] is None
    assert not ExtensionConnectCode.objects.exists()


CODE_URL = "/extension/connect/code/"
EXT_HEADER = {"HTTP_X_BONKVERSE_EXTENSION": "1"}


def _ask_for_code(client, account="Alice", **headers):
    return client.post(
        CODE_URL, json.dumps({"account": account}), content_type="application/json", **headers
    )


def test_the_background_check_gets_a_code_that_links(client):
    _signed_in(client, UserFactory(username="Alice"))

    response = _ask_for_code(client, **EXT_HEADER)

    assert response.status_code == 200
    body = response.json()
    assert body["account"] == "Alice"
    assert _post(Client(), "connect/", {"code": body["code"]}).status_code == 201
    assert "no-cache" in response["Cache-Control"] or "no-store" in response["Cache-Control"]


def test_the_background_check_needs_the_extension_s_header(client):
    """Without it any site could ask with the visitor's cookie (CSRF)."""
    _signed_in(client, UserFactory(username="Alice"))

    response = _ask_for_code(client)

    assert response.status_code == 403
    assert response.json()["error"] == "extension_only"
    assert not ExtensionConnectCode.objects.exists()


def test_the_background_check_without_a_sign_in(client):
    response = _ask_for_code(client, **EXT_HEADER)

    assert response.status_code == 401
    assert response.json()["error"] == "not_signed_in"


def test_the_background_check_for_an_account_not_signed_in_here(client):
    _signed_in(client, UserFactory(username="Alice"))
    UserFactory(username="Bob")

    response = _ask_for_code(client, "Bob", **EXT_HEADER)

    assert response.status_code == 401
    assert not ExtensionConnectCode.objects.exists()


def test_the_background_check_refuses_a_room_code_sign_in(client):
    _signed_in(client, UserFactory(username="Alice"), code_only=True)

    response = _ask_for_code(client, **EXT_HEADER)

    assert response.status_code == 401
    assert not ExtensionConnectCode.objects.exists()


def test_the_background_check_is_post_only_and_off_when_the_sign_in_is(client, settings):
    _signed_in(client, UserFactory(username="Alice"))
    assert client.get(CODE_URL, **EXT_HEADER).status_code == 405

    settings.EXTENSION_API_ENABLED = False

    assert _ask_for_code(client, **EXT_HEADER).status_code == 404
