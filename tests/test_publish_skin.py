"""Tests for publishing a skin from the editor (skins/views/publish.py)."""

import pytest

from skins import editing
from skins.models import Skin, SkinVersion
from tests.factories import SKIN_CODE, SkinFactory, UserFactory, wear_code

pytestmark = pytest.mark.django_db

URL = "/api/publish-skin/"
SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
    '<rect width="10" height="10" fill="red"/></svg>'
)


@pytest.fixture(autouse=True)
def _media_in_tmp(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


def _publish(client, **extra):
    return client.post(URL, {"skin_name": "My Skin", "skin_code": SKIN_CODE, "svg": SVG, **extra})


def test_creator_name_is_never_trimmed(client):
    """Regression: the creator name was .strip()ped, so a bonk.io name with
    leading or trailing spaces (real names have them) was saved without."""
    client.force_login(UserFactory(username=" Spaced  Name "))

    response = _publish(client)

    assert response.status_code == 201
    assert Skin.objects.get().creator == " Spaced  Name "


def test_creator_field_in_form_is_ignored(client):
    client.force_login(UserFactory(username="RealCreator"))

    _publish(client, creator="Someone Else")

    assert Skin.objects.get().creator == "RealCreator"


def test_records_the_editor_user_as_submitter(client):
    user = UserFactory(username="RealCreator")
    client.force_login(user)

    _publish(client)

    skin = Skin.objects.get()
    assert skin.submitted_by == user
    assert (skin.submission_source, skin.creator_source) == ("editor", "submitter")


def test_anonymous_cannot_publish(client):
    response = _publish(client)

    assert response.status_code == 401
    assert not Skin.objects.exists()


def test_oversized_svg_gets_a_size_message_not_unsafe(client):
    """A skin over the size limit is too detailed, not unsafe: say so."""
    client.force_login(UserFactory(username="BigSkinMaker"))
    padding = "<!--" + "x" * 2_000_000 + "-->"
    big_svg = SVG.replace("</svg>", padding + "</svg>")

    response = _publish(client, svg=big_svg)

    assert response.status_code == 422
    assert "too detailed" in response.json()["error"]
    assert "Unsafe" not in response.json()["error"]
    assert not Skin.objects.exists()


@pytest.mark.parametrize("code", ["POC-FINAL-002", "POCFINAL002", "CgcDYQACCQ"])
def test_fake_skin_code_is_refused(client, code):
    """Regression: the API stored any text as the code (two pentest skins had
    "POC-FINAL-002" and "JOKE-PRES-002")."""
    client.force_login(UserFactory(username="Publisher"))

    response = _publish(client, skin_code=code)

    assert response.status_code == 422
    assert (
        response.json()["error"] == "That isn't a bonk.io skin code. Publish from the skin editor."
    )
    assert not Skin.objects.exists()


def test_editor_code_is_accepted_url_encoded(client):
    """The editor sends its code URL-encoded (encodeURIComponent)."""
    client.force_login(UserFactory(username="Publisher"))

    response = _publish(client, skin_code=SKIN_CODE.replace("+", "%2B").replace("=", "%3D"))

    assert response.status_code == 201


# ── Tags and updating your own skin (RFC-0005 phase 2) ──────────────────────


def _purges(monkeypatch):
    calls = []
    monkeypatch.setattr("skins.views.publish.purge_media_paths", lambda paths: calls.append(paths))
    return calls


def test_tags_from_the_form_are_saved_and_the_reply_has_the_page(client):
    client.force_login(UserFactory(username="Maker"))

    response = _publish(client, tags='["Fire", " skull ", "fire"]')

    assert response.status_code == 201
    skin = Skin.objects.get()
    assert editing.tags_of(skin) == ["Fire", "skull"]
    body = response.json()
    assert body["updated"] is False
    assert body["skin"]["page_url"].endswith(f"/skins/detail/{skin.id}")


@pytest.mark.parametrize("tags", ['"fire"', "not json", '["' + "x" * 41 + '"]'])
def test_bad_tags_are_refused_and_nothing_is_made(client, tags):
    client.force_login(UserFactory(username="Maker"))

    response = _publish(client, tags=tags)

    assert response.status_code == 422
    assert not Skin.objects.exists()


def test_no_tags_field_leaves_labels_alone(client):
    """The current editor sends no tags: nothing changes for it."""
    client.force_login(UserFactory(username="Maker"))

    _publish(client)

    assert Skin.objects.get().labels is None


def test_owner_updates_their_skin_and_the_old_version_is_kept(client, monkeypatch):
    purged = _purges(monkeypatch)
    user = UserFactory(username="Maker")
    skin = SkinFactory(
        creator="maker", name="Old name", labels={"themes": ["old"], "colors": ["red"]}
    )
    skin.upvotes = 7
    skin.save()
    client.force_login(user)

    response = client.post(
        URL,
        {
            "skin_name": "New name",
            "skin_code": wear_code(layers=2),
            "svg": SVG,
            "update": skin.id,
            "tags": '["new"]',
        },
    )

    assert response.status_code == 200
    assert response.json()["updated"] is True
    assert Skin.objects.count() == 1
    skin.refresh_from_db()
    assert (skin.name, skin.skin_code, skin.upvotes) == ("New name", wear_code(layers=2), 7)
    assert skin.labels == {"themes": ["new"], "objects": [], "references": [], "colors": ["red"]}
    assert skin.updated_at is not None
    assert skin.image_url.endswith(f"{skin.id}.svg")
    version = skin.versions.get()
    assert (version.number, version.name, version.skin_code) == (1, "Old name", SKIN_CODE)
    assert version.created_at == skin.created_at
    assert len(purged) == 1 and len(purged[0]) == 3


def test_versions_count_up_and_only_the_newest_are_kept(client, monkeypatch, settings):
    _purges(monkeypatch)
    monkeypatch.setattr(SkinVersion, "KEEP", 2)
    skin = SkinFactory(creator="Maker")
    client.force_login(UserFactory(username="Maker"))

    for n in range(3):
        response = client.post(
            URL, {"skin_name": f"v{n + 2}", "skin_code": SKIN_CODE, "svg": SVG, "update": skin.id}
        )
        assert response.status_code == 200

    assert list(skin.versions.values_list("number", "name")) == [(3, "v3"), (2, "v2")]


def test_cannot_update_someone_elses_skin(client, monkeypatch):
    _purges(monkeypatch)
    skin = SkinFactory(creator="Someone", name="Theirs")
    client.force_login(UserFactory(username="Maker"))

    response = _publish(client, update=skin.id)

    assert response.status_code == 403
    skin.refresh_from_db()
    assert skin.name == "Theirs"
    assert not skin.versions.exists()
    assert Skin.objects.count() == 1


@pytest.mark.parametrize("update", ["999999", "abc"])
def test_updating_a_missing_skin_says_so(client, update):
    client.force_login(UserFactory(username="Maker"))

    response = _publish(client, update=update)

    assert response.status_code == 404
    assert not Skin.objects.exists()


def test_a_failed_file_write_keeps_the_old_skin(client, monkeypatch):
    _purges(monkeypatch)
    skin = SkinFactory(creator="Maker", name="Kept")
    client.force_login(UserFactory(username="Maker"))

    def fail(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr("skins.views.publish.save_render", fail)
    response = _publish(client, update=skin.id, skin_name="Lost")

    assert response.status_code == 500
    skin.refresh_from_db()
    assert skin.name == "Kept"
    assert not skin.versions.exists()
