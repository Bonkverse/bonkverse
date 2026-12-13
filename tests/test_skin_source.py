"""Opening a skin in the editor and remix credit (RFC-0005 2C):
skins/skin_source.py, /api/skin-source/, draft origins, publishing a remix
and the skin page's remix parts."""

import json
from urllib.parse import quote

import pytest

from django.core.cache import cache

from integrations.bl_skin_fetcher import FetchedSkin, FetchResult
from skins.models import Skin, SkinDraft
from tests.factories import SKIN_CODE, SkinFactory, UserFactory, wear_code

pytestmark = pytest.mark.django_db

URL = "/api/skin-source/"
SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
    '<rect width="10" height="10" fill="red"/></svg>'
)
OTHER_CODE = wear_code(layers=2)
DRAFT_DATA = json.dumps({"v": 1, "name": "Mine", "baseColor": "#448AFF", "shapes": []})


@pytest.fixture(autouse=True)
def _media_in_tmp(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


FETCHER = "https://fetcher.test/api/getSkin"


@pytest.fixture
def fetcher(mocked_http, settings):
    """The BL-skin-fetcher service, answering the way it does (shapes taken
    from its production logs, 2026-12-12): the skin code from the page's
    og:image (already decoded), and the name and author from its title."""
    settings.BLSKIN_FETCHER_URL = FETCHER
    cache.clear()
    mocked_http.get(
        FETCHER,
        json={
            "name": "Green Guy",
            "author": "Some Body",
            "skinCode": OTHER_CODE,
            "finalUrl": "https://bonkleagues.io/s/Zzz9999",
        },
    )
    return mocked_http


def ask(client, q):
    return client.get(URL, {"q": q})


# ── What a pasted text is ────────────────────────────────────────────────


def test_a_raw_code_matching_a_published_skin_is_that_skin(client):
    original = SkinFactory(name="First", creator="Orig", skin_code=quote(SKIN_CODE, safe=""))
    SkinFactory(name="Later copy", skin_code=SKIN_CODE)  # newer, same code
    reply = ask(client, SKIN_CODE).json()
    assert reply["ok"] and reply["kind"] == "code"
    assert reply["skin_code"] == SKIN_CODE
    assert reply["skin"]["id"] == original.id and reply["skin"]["creator"] == "Orig"
    assert reply["skin"]["mine"] is False


def test_an_unknown_code_opens_without_a_skin(client):
    reply = ask(client, OTHER_CODE).json()
    assert reply["ok"] and reply["skin"] is None and reply["skin_code"] == OTHER_CODE


def test_editor_links_from_either_editor(client):
    skin = SkinFactory(skin_code=SKIN_CODE)
    for link in (
        f"https://editor.bonkverse.io/?skin={quote(SKIN_CODE, safe='')}",
        f"https://beta.editor.bonkverse.io/?skin={SKIN_CODE}&from=3",
    ):
        reply = ask(client, link).json()
        assert reply["kind"] == "editor_link" and reply["skin"]["id"] == skin.id


def test_bonkverse_skin_pages_and_share_links(client):
    skin = SkinFactory(skin_code=SKIN_CODE)
    for link in (
        f"https://bonkverse.io/skins/detail/{skin.id}",
        f"https://www.bonkverse.io/skins/share/{skin.id}/{skin.uuid}/",
    ):
        reply = ask(client, link).json()
        assert reply["kind"] == "bonkverse" and reply["skin"]["id"] == skin.id
        assert reply["skin"]["page_url"].endswith(f"/skins/detail/{skin.id}")


def test_a_deleted_skin_page_says_so(client):
    reply = ask(client, "https://bonkverse.io/skins/detail/999999")
    assert reply.status_code == 404 and "isn't on Bonkverse" in reply.json()["message"]


def fetcher_calls(mocked_http):
    return [c.request for c in mocked_http.calls if c.request.url.startswith(FETCHER)]


def test_bonkleagues_link_already_on_bonkverse_is_not_fetched(client, fetcher):
    skin = SkinFactory(link="https://bonkleagues.io/s/AbC1234", skin_code=SKIN_CODE)
    reply = ask(client, "http://www.bonkleagues.io/s/AbC1234/?ref=x").json()
    assert reply["kind"] == "bonkleagues" and reply["skin"]["id"] == skin.id
    assert reply["bonkleagues"] is None
    assert fetcher_calls(fetcher) == []


def test_bonkleagues_link_not_on_bonkverse_is_fetched_and_not_added(client, fetcher):
    reply = ask(client, "https://bonkleagues.io/s/Zzz9999").json()
    calls = fetcher_calls(fetcher)
    assert len(calls) == 1
    # Only the code, name and author: the service isn't asked to render it.
    assert "link=https%3A%2F%2Fbonkleagues.io%2Fs%2FZzz9999" in calls[0].url
    assert "media" not in calls[0].url
    assert reply["skin_code"] == OTHER_CODE and reply["skin"] is None
    assert reply["bonkleagues"] == {
        "link": "https://bonkleagues.io/s/Zzz9999",
        "name": "Green Guy",
        "creator": "Some Body",
    }
    assert not Skin.objects.filter(link__contains="Zzz9999").exists()


def test_a_second_lookup_uses_the_cache(client, fetcher):
    ask(client, "https://bonkleagues.io/s/Zzz9999")
    ask(client, "https://bonkleagues.io/s/Zzz9999/")
    assert len(fetcher_calls(fetcher)) == 1


def test_an_uploads_full_fetch_is_reused(client, mocked_http, settings):
    settings.BLSKIN_FETCHER_URL = FETCHER
    cache.clear()
    full = FetchedSkin(
        skin_code=OTHER_CODE, svg=SVG, png=b"p", thumbnail=b"p", name="Up", author="Loader"
    )
    cache.set("bl-fetch:https://bonkleagues.io/s/Zzz9999", FetchResult(skin=full), 60)
    reply = ask(client, "https://bonkleagues.io/s/Zzz9999").json()
    assert reply["bonkleagues"]["name"] == "Up" and fetcher_calls(mocked_http) == []


def test_bonkleagues_placeholder_author_is_no_credit(client, mocked_http, settings):
    """BonkLeagues lists skins saved without an author as by "Bonk Leagues
    Skin Editor" (fetcher logs, 2026-12-12)."""
    settings.BLSKIN_FETCHER_URL = FETCHER
    cache.clear()
    mocked_http.get(
        FETCHER,
        json={
            "name": "Connecting Dots X",
            "author": "Bonk Leagues Skin Editor",
            "skinCode": OTHER_CODE,
        },
    )
    reply = ask(client, "https://bonkleagues.io/s/77ODtjA").json()
    assert (
        reply["bonkleagues"]["creator"] == ""
        and reply["bonkleagues"]["name"] == "Connecting Dots X"
    )


@pytest.mark.parametrize("status", [404, 500])
def test_bonkleagues_fetch_failure_says_what_to_do(client, mocked_http, settings, status):
    """The service answers 500 for a dead link ("Invalid skin ID!" on
    BonkLeagues) and other failures alike."""
    settings.BLSKIN_FETCHER_URL = FETCHER
    cache.clear()
    mocked_http.get(
        FETCHER,
        status=status,
        json={"error": "Failed to extract skin", "hint": "Could not find skin code"},
    )
    reply = ask(client, "https://bonkleagues.io/s/x123456")
    assert (
        reply.status_code == 502
        and "Check the link opens on BonkLeagues" in reply.json()["message"]
    )


@pytest.mark.parametrize(
    "text",
    ["", "hello", "https://example.com/", "https://bonkverse.io/players/x", "x" * 20000, "AAAA"],
)
def test_other_text_is_not_a_skin(client, text):
    reply = ask(client, text)
    assert reply.status_code == 422 and reply.json()["error"] == "not_a_skin"


def test_mine_is_true_for_the_signed_in_owner(client):
    client.force_login(UserFactory(username="Maker"))
    skin = SkinFactory(creator="maker", skin_code=SKIN_CODE)
    assert ask(client, f"https://bonkverse.io/skins/detail/{skin.id}").json()["skin"]["mine"]


# ── Draft origins ────────────────────────────────────────────────────────


def make_draft(client, origin):
    return client.post(
        "/api/drafts/",
        {"data": DRAFT_DATA, "skin_code": SKIN_CODE, "origin": json.dumps(origin)},
    )


def test_a_draft_from_someone_elses_skin_keeps_its_origin_from_the_skin(client):
    client.force_login(UserFactory(username="Maker"))
    original = SkinFactory(name="Real Name", creator="Orig")
    reply = make_draft(client, {"skin": original.id, "name": "Fake", "creator": "Liar"})
    assert reply.status_code == 201
    origin = reply.json()["draft"]["origin"]
    assert origin == {"skin": original.id, "name": "Real Name", "creator": "Orig"}


def test_your_own_skin_is_not_a_remix(client):
    client.force_login(UserFactory(username="Maker"))
    own = SkinFactory(creator="MAKER")
    assert make_draft(client, {"skin": own.id}).json()["draft"]["origin"] is None


def test_a_bonkleagues_origin_needs_a_bonkleagues_link(client):
    client.force_login(UserFactory(username="Maker"))
    ok = make_draft(client, {"link": "bonkleagues.io/s/Zzz9999", "name": " Green ", "creator": "B"})
    assert ok.status_code == 422  # not a full link
    ok = make_draft(
        client, {"link": "https://bonkleagues.io/s/Zzz9999", "name": " Green ", "creator": "B"}
    )
    assert ok.json()["draft"]["origin"] == {
        "link": "https://bonkleagues.io/s/Zzz9999",
        "name": "Green",
        "creator": "B",
    }
    assert make_draft(client, {"link": "https://example.com/x"}).status_code == 422


# ── Publishing a remix ───────────────────────────────────────────────────


def publish(client, **extra):
    return client.post(
        "/api/publish-skin/", {"skin_name": "My Remix", "skin_code": SKIN_CODE, "svg": SVG, **extra}
    )


def test_publishing_a_remix_draft_credits_the_original(client):
    user = UserFactory(username="Maker")
    client.force_login(user)
    original = SkinFactory(name="Real Name", creator="Orig")
    draft = SkinDraft.objects.create(
        user=user, name="d", data={}, origin={"skin": original.id, "name": "x", "creator": "y"}
    )
    reply = publish(client, draft=draft.id)
    assert reply.status_code == 201
    skin = Skin.objects.get(id=reply.json()["skin"]["id"])
    assert skin.remix_of == original
    assert (skin.remix_of_name, skin.remix_of_creator) == ("Real Name", "Orig")
    assert reply.json()["skin"]["remix_of"] == {"name": "Real Name", "creator": "Orig"}
    assert list(original.remixes.all()) == [skin]


def test_a_bonkleagues_remix_is_credited_as_text(client):
    user = UserFactory(username="Maker")
    client.force_login(user)
    draft = SkinDraft.objects.create(
        user=user,
        name="d",
        data={},
        origin={"link": "https://bonkleagues.io/s/Zzz9999", "name": "Green", "creator": "B"},
    )
    skin = Skin.objects.get(id=publish(client, draft=draft.id).json()["skin"]["id"])
    assert skin.remix_of is None
    assert (skin.remix_of_name, skin.remix_of_creator, skin.remix_of_link) == (
        "Green",
        "B",
        "https://bonkleagues.io/s/Zzz9999",
    )


def test_someone_elses_draft_or_no_draft_gives_no_credit(client):
    client.force_login(UserFactory(username="Maker"))
    other = SkinDraft.objects.create(
        user=UserFactory(username="Other"), name="d", data={}, origin={"skin": SkinFactory().id}
    )
    for extra in ({"draft": other.id}, {}, {"draft": "nope"}):
        skin = Skin.objects.get(id=publish(client, **extra).json()["skin"]["id"])
        assert skin.remix_of is None and skin.remix_of_name == ""


def test_the_credit_stays_when_the_original_is_deleted(client):
    user = UserFactory(username="Maker")
    client.force_login(user)
    original = SkinFactory(name="Gone Soon", creator="Orig")
    draft = SkinDraft.objects.create(user=user, name="d", data={}, origin={"skin": original.id})
    skin = Skin.objects.get(id=publish(client, draft=draft.id).json()["skin"]["id"])
    original.delete()
    skin.refresh_from_db()
    assert skin.remix_of is None and skin.remix_of_name == "Gone Soon"


# ── The skin page ────────────────────────────────────────────────────────


def test_skin_page_has_edit_in_beta_the_credit_and_remixes(client, settings):
    settings.BONKVERSE_BETA_EDITOR_URL = "https://beta.editor.bonkverse.io"
    original = SkinFactory(name="Original", creator="Orig", skin_code=SKIN_CODE)
    remix = SkinFactory(
        name="The Remix", remix_of=original, remix_of_name="Original", remix_of_creator="Orig"
    )
    page = client.get(f"/skins/detail/{original.id}").content.decode()
    assert (
        f"https://beta.editor.bonkverse.io/?skin={quote(SKIN_CODE, safe='%')}&amp;from={original.id}"
        in page
    )
    assert "Edit in beta" in page and "Remixes" in page and "The Remix" in page
    remix_page = client.get(f"/skins/detail/{remix.id}").content.decode()
    assert "Remix of" in remix_page and f"/skins/detail/{original.id}" in remix_page


def test_a_bonkleagues_credit_links_to_bonkleagues(client):
    skin = SkinFactory(
        remix_of_name="Green",
        remix_of_creator="B",
        remix_of_link="https://bonkleagues.io/s/Zzz9999",
    )
    page = client.get(f"/skins/detail/{skin.id}").content.decode()
    assert 'href="https://bonkleagues.io/s/Zzz9999"' in page and "on BonkLeagues" in page
