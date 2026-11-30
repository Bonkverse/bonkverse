"""Players who opted out of Bonkverse profiles (players/opt_out.py): an
unavailable profile, out of search, friend lists, avatars and the public
API, with their friend data deleted. Replays are left alone."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import reverse

from players import opt_out
from players.friends_sync import add_edges
from players.models import BonkPlayer, FriendCountHistory, Friendship, WornSkinSource
from players.services import record_replay_skins, record_worn_skin
from tests.factories import SKIN_CODE, UserFactory
from tests.test_player_search_friends import circle, friend_data, friends, mock_lookup  # noqa: F401
from tests.test_players import REPLAYS, mock_player


@pytest.fixture(autouse=True)
def _replays_url(settings):
    settings.BONKVERSE_REPLAYS_URL = REPLAYS


@pytest.fixture
def cream(db):
    player = BonkPlayer.objects.create(bonk_id=13134362, username="Ycreamster", last_friend_count=2)
    record_worn_skin(player.bonk_id, SKIN_CODE, WornSkinSource.WEAR)
    return player


@pytest.mark.django_db
def test_opt_out_deletes_friend_data_and_skin(cream):
    other = BonkPlayer.objects.create(bonk_id=5, username="pal")
    friends(cream, other)
    FriendCountHistory.objects.create(player=cream, count=2)

    deleted = opt_out.opt_out(cream)

    assert deleted == {"friendships": 1, "friend_count_history": 1}
    cream.refresh_from_db()
    assert cream.opted_out_at is not None
    assert cream.worn_skin_code is None and cream.last_friend_count == 0
    assert opt_out.is_opted_out("ycreamster")


@pytest.mark.django_db
def test_every_profile_tab_is_unavailable(client, mocked_http, cream):
    opt_out.opt_out(cream)
    mock_player(mocked_http, "Ycreamster")
    for route in ["player_profile", "player_activity", "player_friends", "player_people"]:
        response = client.get(reverse(f"players:{route}", args=["Ycreamster"]))
        assert response.status_code == 404
        assert "players/unavailable.html" in [t.name for t in response.templates]
        assert b"161" not in response.content


@pytest.mark.django_db
def test_name_only_seen_in_replays_can_opt_out(client, mocked_http):
    call_command("opt_out_player", "Obvious Cream", stdout=StringIO())
    mock_player(mocked_http, "Obvious Cream")
    response = client.get(reverse("players:player_profile", args=["Obvious Cream"]))
    assert "players/unavailable.html" in [t.name for t in response.templates]


@pytest.mark.django_db
def test_owner_with_an_account_still_sees_their_profile(client, mocked_http, cream):
    user = UserFactory(username="Ycreamster")
    opt_out.opt_out(cream)
    mock_player(mocked_http, "Ycreamster")
    client.force_login(user)
    response = client.get(reverse("players:player_profile", args=["Ycreamster"]))
    assert response.status_code == 200
    assert "players/unavailable.html" not in [t.name for t in response.templates]


@pytest.mark.django_db
def test_left_out_of_other_players_friend_lists(client, mocked_http, circle):  # noqa: F811
    players, _ = circle
    opt_out.opt_out(players["ann"])
    mock_player(mocked_http, "tulip", status=404, body={"error": "x"})
    data = friend_data(client.get(reverse("players:player_friends", args=["tulip"])))
    assert [r["n"] for r in data["bonk"]] == ["claus"]


@pytest.mark.django_db
def test_friend_sync_adds_no_edges_to_them(cream):
    opt_out.opt_out(cream)
    syncing = BonkPlayer.objects.create(bonk_id=6, username="syncer")
    pal = BonkPlayer.objects.create(bonk_id=7, username="pal")
    add_edges(syncing, [cream.pk, pal.pk])
    assert Friendship.objects.count() == 1
    assert not Friendship.objects.filter(player_low=cream).exists()
    assert not Friendship.objects.filter(player_high=cream).exists()


@pytest.mark.django_db
def test_no_skin_recorded_or_served(client, cream):
    opt_out.opt_out(cream)
    assert not record_worn_skin(cream.bonk_id, SKIN_CODE, WornSkinSource.LOGIN)
    record_replay_skins({"Ycreamster": (SKIN_CODE, cream.created_at)})
    cream.refresh_from_db()
    assert cream.worn_skin_code is None
    response = client.get(reverse("players:player_skin_avatar", args=["Ycreamster"]))
    assert response.status_code == 404


@pytest.mark.django_db
def test_not_in_player_search(client, mocked_http, cream):
    BonkPlayer.objects.create(bonk_id=8, username="Ycream fan")
    opt_out.opt_out(cream)
    mock_lookup(mocked_http, [{"username": "Ycreamster", "games": 826, "level": 161}])
    response = client.get(reverse("players:players_directory") + "?q=ycream")
    assert [c["username"] for c in response.context["cards"]] == ["Ycream fan"]


@pytest.mark.django_db
def test_command_undo(cream):
    out = StringIO()
    call_command("opt_out_player", "--dbid", str(cream.bonk_id), stdout=out)
    assert "opted out" in out.getvalue()
    call_command("opt_out_player", "--undo", "ycreamster", stdout=StringIO())
    cream.refresh_from_db()
    assert cream.opted_out_at is None
    assert not opt_out.is_opted_out("Ycreamster")
