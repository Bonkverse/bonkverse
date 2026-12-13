"""Can a skin be worn in bonk.io? (RFC-0005 2D)

Skin.wear_status and Skin.layer_count come from the code (Skin.save, and the
set_wear_status command for older skins); the skin page, skin cards, search
and BonxBot's API show them.
"""

from io import StringIO

import pytest
from django.core.management import call_command

from core.bonk import SkinCode, WearStatus
from skins.models import Skin
from tests.factories import SkinFactory, wear_code

pytestmark = pytest.mark.django_db

TOKEN = "test-bot-token"


def _check(code):
    return SkinCode(code).parse().wear_check()


# --- working it out --------------------------------------------------------------


def test_a_plain_skin_is_wearable():
    check = _check(wear_code(layers=3))
    assert check.status == WearStatus.WEARABLE
    assert check.layers == 3 and check.adjusted == () and check.broken == ()


def test_the_limits_themselves_are_wearable():
    check = _check(wear_code(layers=16, scale=10, angle=-9999, x=99999, y=-99999))
    assert check.status == WearStatus.WEARABLE


@pytest.mark.parametrize("values", [{"scale": 11}, {"angle": 10000}, {"x": 100000}, {"y": -100000}])
def test_a_value_past_a_limit_is_adjusted(values):
    check = _check(wear_code(layers=2, **values))
    assert check.status == WearStatus.ADJUSTED
    assert check.adjusted == (1,)


@pytest.mark.parametrize("values", [{"angle": float("nan")}, {"x": float("inf")}])
def test_a_value_that_isnt_a_number_is_broken(values):
    check = _check(wear_code(**values))
    assert check.status == WearStatus.BROKEN
    assert check.broken == (1,)


def test_over_16_shapes_wins_over_everything_else():
    check = _check(wear_code(layers=17, angle=float("nan")))
    assert check.status == WearStatus.TOO_MANY
    assert check.layers == 17


# --- stored on the skin ----------------------------------------------------------


def test_saving_a_skin_stores_its_status_and_shape_count():
    skin = SkinFactory(skin_code=wear_code(layers=17))
    skin.refresh_from_db()
    assert (skin.wear_status, skin.layer_count) == (WearStatus.TOO_MANY, 17)


def test_changing_the_code_updates_them_even_with_update_fields():
    skin = SkinFactory(skin_code=wear_code(layers=2))
    skin.skin_code = wear_code(layers=2, scale=50)
    skin.save(update_fields=["skin_code"])
    skin.refresh_from_db()
    assert skin.wear_status == WearStatus.ADJUSTED


def test_a_skin_without_a_code_has_no_status():
    skin = SkinFactory(skin_code="")
    skin.refresh_from_db()
    assert skin.wear_status is None and skin.layer_count is None


def test_set_wear_status_fills_in_older_skins():
    skin = SkinFactory(skin_code=wear_code(layers=17))
    Skin.objects.filter(pk=skin.pk).update(wear_status=None, layer_count=None)

    out = StringIO()
    call_command("set_wear_status", "--dry-run", stdout=out)
    skin.refresh_from_db()
    assert skin.wear_status is None and "too_many: 1" in out.getvalue()

    call_command("set_wear_status", stdout=StringIO())
    skin.refresh_from_db()
    assert (skin.wear_status, skin.layer_count) == (WearStatus.TOO_MANY, 17)


# --- shown on the site -----------------------------------------------------------


def _page(client, skin):
    return client.get(f"/skins/detail/{skin.id}").content.decode()


def test_skin_page_says_a_skin_over_16_shapes_cant_be_worn(client):
    skin = SkinFactory(skin_code=wear_code(layers=17))
    page = _page(client, skin)
    assert "bv-wear-note--no" in page
    assert "over 16 shapes: it has 17" in page


def test_skin_page_warns_about_a_skin_bonk_adjusts(client):
    skin = SkinFactory(skin_code=wear_code(scale=40))
    page = _page(client, skin)
    assert "bv-wear-note--adjusted" in page
    assert "Can be worn, but bonk.io adjusts shape 1" in page


def test_skin_page_says_nothing_for_a_wearable_skin(client):
    assert "bv-wear-note" not in _page(client, SkinFactory(skin_code=wear_code()))


def test_search_cards_badge_unwearable_skins_and_the_filter_hides_them(client):
    SkinFactory(name="Crowd Big", skin_code=wear_code(layers=17))
    SkinFactory(name="Crowd Odd", skin_code=wear_code(angle=float("nan")))
    SkinFactory(name="Crowd Fine", skin_code=wear_code(layers=2))
    SkinFactory(name="Crowd Huge", skin_code=wear_code(scale=40))

    everything = client.get("/search/?q=Crowd").content.decode()
    assert everything.count("Over 16 shapes") == 1
    assert everything.count("Can&#x27;t be worn") + everything.count("Can't be worn") == 1
    assert "Crowd Big" in everything  # shown by default

    wearable = client.get("/search/?q=Crowd&wearable=1").content.decode()
    assert "Crowd Fine" in wearable and "Crowd Huge" in wearable
    assert "Crowd Big" not in wearable and "Crowd Odd" not in wearable


# --- BonxBot's API ---------------------------------------------------------------


def test_bot_api_gives_shapes_and_wear_status(client, settings):
    settings.BONXBOT_API_TOKEN = TOKEN
    skin = SkinFactory(skin_code=wear_code(layers=17))

    data = client.get(f"/api/bot/skins/{skin.id}/", HTTP_AUTHORIZATION=f"Bearer {TOKEN}").json()[
        "data"
    ]["skin"]

    assert data["shapes"] == 17
    assert data["wear_status"] == "too_many"
    assert data["wearable"] is False


# --- codes that can't be read (WearStatus.DAMAGED) --------------------------------

DAMAGED = "CgcDYQACCSEBCgcFYWwAAQV8"  # cut short, and shape 1404 doesn't exist


def test_a_code_that_cant_be_read_is_damaged():
    skin = SkinFactory(skin_code=DAMAGED)
    skin.refresh_from_db()
    assert (skin.wear_status, skin.layer_count) == (WearStatus.DAMAGED, None)
    assert skin.cant_wear


def test_skin_page_says_a_damaged_skin_cant_be_worn_and_greys_out_wear(client):
    skin = SkinFactory(skin_code=DAMAGED)
    page = _page(client, skin)
    assert "Can&#x27;t be worn in bonk.io (its code is damaged)." in page
    assert '<button class="bv-btn bv-btn--primary bv-wear" type="button" disabled' in page
    assert "Log in to wear" not in page  # no point signing in


def test_wear_stays_for_skins_that_can_be_worn(client):
    page = _page(client, SkinFactory(skin_code=wear_code(scale=40)))
    assert "Log in to wear" in page and 'bv-wear" type="button" disabled' not in page


def test_cards_badge_damaged_skins_and_grey_out_wear(client):
    SkinFactory(name="Crowd Damaged", skin_code=DAMAGED)
    html = client.get("/search/?q=Crowd").content.decode()
    assert "Its code is damaged, so this can't be worn." in html
    assert 'disabled title="This skin can\'t be worn in bonk.io"' in html


def test_skin_source_still_names_a_damaged_bonkverse_skin(client):
    skin = SkinFactory(name="Glitchy", creator="ninga 15", skin_code=DAMAGED.replace("=", "%3D"))
    reply = client.get(
        "/api/skin-source/", {"q": f"https://bonkverse.io/skins/detail/{skin.id}"}
    ).json()
    assert reply["ok"] and reply["damaged"] is True
    assert reply["skin"]["name"] == "Glitchy" and reply["skin"]["creator"] == "ninga 15"
    assert reply["skin_code"] == DAMAGED


def test_a_pasted_damaged_code_is_still_refused(client):
    reply = client.get("/api/skin-source/", {"q": DAMAGED}).json()
    assert reply["ok"] is False
