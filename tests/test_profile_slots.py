"""The Skins tab's "Skin slots" (owner, 2026-12-13): the bonk.io account's 5
avatar slots, the active one marked. Only the owner sees them, unless they
switch "Skin slots" on in profile settings."""

import base64

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import BonkAccountLink
from core.bonk.skin_codes import DEFAULT_SKIN_CODE
from players.models import ProfileVisibility
from tests.conftest import connect_bonk
from tests.factories import SKIN_CODE, BonkPlayerFactory, UserFactory
from tests.test_players import REPLAYS, mock_player

pytestmark = pytest.mark.django_db

EDITOR = "https://editor.test"
THUMB = b"\x89PNG\r\n\x1a\n small"


@pytest.fixture(autouse=True)
def _settings(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.BONKVERSE_RENDER_URL = EDITOR
    settings.BONKVERSE_REPLAYS_URL = REPLAYS
    settings.BONKVERSE_BETA_EDITOR_URL = "https://beta.editor.test"


@pytest.fixture
def owner(client, mocked_http):
    """An account named Tulip linked to the bonk.io account Tulip, with its
    slots known (slot 2 active, slot 3 empty)."""
    user = UserFactory(username="Tulip")
    link = connect_bonk(client, user, player=BonkPlayerFactory(username="Tulip"))
    BonkAccountLink.objects.filter(pk=link.pk).update(
        slot_codes=[SKIN_CODE, SKIN_CODE, DEFAULT_SKIN_CODE, SKIN_CODE, SKIN_CODE],
        slots_seen_at=timezone.now(),
        active_slot=2,
    )
    mock_player(mocked_http, "Tulip", status=404, body={"error": "No replays"})
    client.logout()
    return user


def tab(client):
    return client.get(reverse("players:player_skins", args=["Tulip"])).content.decode()


def slot_image(client, n=1):
    return client.get(f"/player/Tulip/slot/{n}.png")


def make_public(user, on=True):
    ProfileVisibility.objects.update_or_create(user=user, defaults={"skin_slots": on})


def test_private_by_default_and_the_owner_sees_them(client, owner):
    client.force_login(owner)
    html = tab(client)
    assert "Skin slots" in html and "Only you see this" in html and "Make public" in html
    assert html.count('class="pv-slot') >= 5 and "pv-slot pv-slot--active" in html
    assert "Default" in html
    assert "https://beta.editor.test/?skin=" in html  # Edit in beta, for the owner


def test_visitors_dont_see_private_slots_or_their_images(client, owner):
    html = tab(client)
    assert "Skin slots" not in html
    # Private by default isn't listed as a hidden section either.
    assert (
        "Skin slots"
        not in client.get(reverse("players:player_profile", args=["Tulip"])).content.decode()
    )
    assert slot_image(client).status_code == 404


def test_made_public_visitors_see_them_without_edit_links(client, owner, mocked_http):
    make_public(owner)
    html = tab(client)
    assert "Skin slots" in html and "pv-slot--active" in html
    assert "beta.editor.test" not in html and "Only you see this" not in html


def test_slot_images_for_whoever_may_see_them(client, owner, mocked_http):
    mocked_http.post(
        f"{EDITOR}/api/render-bundle",
        json={
            "ok": True,
            "svg": "<svg/>",
            "pngBase64": base64.b64encode(b"\x89PNG\r\n\x1a\n big").decode(),
            "thumbnailBase64": base64.b64encode(THUMB).decode(),
        },
    )
    client.force_login(owner)
    response = slot_image(client, 2)
    assert response.status_code == 200 and b"".join(response.streaming_content) == THUMB
    # Never kept by a shared cache: going private again takes effect at once.
    assert response["Cache-Control"].startswith("private")
    client.logout()
    assert slot_image(client, 2).status_code == 404
    make_public(owner)
    assert slot_image(client, 2).status_code == 200
    assert slot_image(client, 9).status_code == 404


def test_only_the_slots_shown_still_shows_the_skins_tab(client, owner):
    ProfileVisibility.objects.update_or_create(
        user=owner, defaults={"skins": False, "favorites": False, "skin_slots": True}
    )
    html = tab(client)
    assert "Skin slots" in html and "Skins created" not in html


def test_owner_is_told_when_slots_arent_known_yet(client, owner):
    BonkAccountLink.objects.filter(user=owner).update(slot_codes=None)
    client.force_login(owner)
    assert "after you next sign in with bonk.io" in tab(client)


def test_the_settings_switch(client, owner):
    client.force_login(owner)
    page = client.get(reverse("players:profile_settings")).content.decode()
    assert "Skin slots" in page
    client.post(reverse("players:profile_settings"), {"skins": "on", "skin_slots": "on"})
    assert ProfileVisibility.objects.get(user=owner).skin_slots
