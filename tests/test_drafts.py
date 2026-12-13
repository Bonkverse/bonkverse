"""Cloud drafts for the skin editor (skins/drafts.py, skins/views/drafts.py)."""

import json
from datetime import timedelta

import pytest
from django.utils import timezone

from skins import drafts
from skins.models import SkinDraft, SkinDraftVersion
from tests.factories import SKIN_CODE, SkinFactory, UserFactory

pytestmark = pytest.mark.django_db

SHAPE = {
    "id": 13,
    "x": 1.5,
    "y": -2,
    "angle": 0.3,
    "scale": 0.25,
    "color": "#FF0000",
    "flipX": True,
    "flipY": False,
    "locked": False,
    "hidden": True,
}


def data(name="My draft", shapes=None, **extra):
    return json.dumps(
        {
            "v": 1,
            "name": name,
            "baseColor": "#448AFF",
            "shapes": shapes if shapes is not None else [SHAPE],
            **extra,
        }
    )


@pytest.fixture
def maker(client):
    user = UserFactory(username="Maker")
    client.force_login(user)
    return user


def create(client, **fields):
    return client.post("/api/drafts/", {"data": data(), "skin_code": SKIN_CODE, **fields})


def save(client, draft_id, rev, **fields):
    return client.post(
        f"/api/drafts/{draft_id}/", {"data": data(), "skin_code": SKIN_CODE, "rev": rev, **fields}
    )


# ── What a draft may hold ────────────────────────────────────────────────


def test_data_is_rebuilt_field_by_field():
    raw = json.dumps(
        {
            "v": 1,
            "name": "  A   b ",
            "baseColor": "#ABCDEF",
            "extra": "<script>",
            "shapes": [{**SHAPE, "evil": 1, "locked": "yes"}],
        }
    )
    cleaned = drafts.clean_data(raw)
    assert cleaned == {
        "v": 1,
        "name": "A b",
        "baseColor": "#abcdef",
        "shapes": [
            {
                "id": 13,
                "x": 1.5,
                "y": -2,
                "angle": 0.3,
                "scale": 0.25,
                "flipX": True,
                "flipY": False,
                "locked": False,
                "hidden": True,
                "color": "#ff0000",
            }
        ],
    }


@pytest.mark.parametrize(
    "bad",
    [
        "nope",
        "[]",
        json.dumps({"v": 2, "baseColor": "#000000", "shapes": []}),
        data(shapes=[{**SHAPE, "id": 116}]),
        data(shapes=[{**SHAPE, "id": True}]),
        data(shapes=[{**SHAPE, "x": "1"}]),
        data(shapes=[{**SHAPE, "scale": None}]),
        data(shapes=[{**SHAPE, "color": "red"}]),
        data(shapes=[SHAPE] * 129),
        json.dumps({"v": 1, "baseColor": "blue", "shapes": []}),
    ],
)
def test_anything_else_is_refused(bad):
    with pytest.raises(drafts.DraftError):
        drafts.clean_data(bad)


def test_too_big_is_refused():
    with pytest.raises(drafts.DraftError):
        drafts.clean_data(data(name="x" * 70000))


# ── The endpoints ────────────────────────────────────────────────────────


def test_signed_out_gets_the_sign_in_answer(client):
    assert client.get("/api/drafts/").json() == {"ok": False, "auth": "bonkverse"}


def test_create_list_and_read_a_draft(client, maker):
    created = create(client, name="Fire", published="")
    assert created.status_code == 201
    draft_id = created.json()["draft"]["id"]

    listed = client.get("/api/drafts/").json()
    assert listed["max"] == 50
    assert [(d["id"], d["name"], d["shapes"], d["rev"]) for d in listed["drafts"]] == [
        (draft_id, "Fire", 1, 1)
    ]
    assert "data" not in listed["drafts"][0]

    full = client.get(f"/api/drafts/{draft_id}/").json()["draft"]
    assert full["data"]["shapes"][0]["hidden"] is True
    assert full["skin_code"] == SKIN_CODE


def test_bad_code_is_refused(client, maker):
    assert create(client, skin_code="not a code").status_code == 422
    assert not SkinDraft.objects.exists()


def test_the_50th_draft_is_the_last(client, maker, monkeypatch):
    monkeypatch.setattr(drafts, "MAX_DRAFTS", 2)
    assert create(client).status_code == 201
    assert create(client).status_code == 201
    third = create(client)
    assert third.status_code == 409
    assert third.json()["error"] == "draft_limit"


def test_someone_elses_draft_is_not_found(client, maker):
    theirs = SkinDraft.objects.create(user=UserFactory(username="Other"), name="x", data={})
    assert client.get(f"/api/drafts/{theirs.id}/").status_code == 404
    assert save(client, theirs.id, 1).status_code == 404
    assert client.post(f"/api/drafts/{theirs.id}/delete/").status_code == 404
    assert client.get(f"/api/drafts/{theirs.id}/versions/").status_code == 404
    assert SkinDraft.objects.filter(id=theirs.id).exists()


def test_saves_count_revs_and_keep_a_version_at_first_then_every_ten_minutes(client, maker):
    draft_id = create(client).json()["draft"]["id"]

    first = save(client, draft_id, 1, name="v2").json()
    assert first["draft"]["rev"] == 2
    assert first["version"] == {"number": 1, "reason": "auto"}

    second = save(client, draft_id, 2).json()
    assert second["version"] is None  # under ten minutes since the last

    long_ago = timezone.now() - timedelta(minutes=11)
    SkinDraft.objects.filter(id=draft_id).update(last_version_at=long_ago)
    SkinDraftVersion.objects.filter(draft__id=draft_id).update(created_at=long_ago)
    assert save(client, draft_id, 3).json()["version"]["number"] == 2


def test_save_and_publish_always_keep_a_version(client, maker):
    draft_id = create(client).json()["draft"]["id"]
    save(client, draft_id, 1)
    assert save(client, draft_id, 2, reason="save").json()["version"] == {
        "number": 2,
        "reason": "save",
    }
    assert save(client, draft_id, 3, reason="publish").json()["version"]["reason"] == "publish"
    assert save(client, draft_id, 4, reason="restore").json()["version"]["reason"] == "restore"
    assert save(client, draft_id, 5, reason="other").status_code == 422


def test_only_the_newest_versions_are_kept(client, maker, monkeypatch):
    monkeypatch.setattr(drafts, "KEEP_VERSIONS", 2)
    draft_id = create(client).json()["draft"]["id"]
    for rev in range(1, 5):
        save(client, draft_id, rev, reason="save", name=f"n{rev}")
    versions = client.get(f"/api/drafts/{draft_id}/versions/").json()["versions"]
    assert [(v["number"], v["name"]) for v in versions] == [(4, "n4"), (3, "n3")]
    one = client.get(f"/api/drafts/{draft_id}/versions/3/").json()["version"]
    assert one["data"]["name"] == "n3"
    assert client.get(f"/api/drafts/{draft_id}/versions/1/").status_code == 404


def test_a_save_from_an_old_copy_is_a_conflict_unless_forced(client, maker):
    draft_id = create(client).json()["draft"]["id"]
    save(client, draft_id, 1, name="From the laptop")

    stale = save(client, draft_id, 1, name="From the phone")
    assert stale.status_code == 409
    body = stale.json()
    assert body["error"] == "conflict"
    assert body["draft"]["name"] == "From the laptop" and body["draft"]["rev"] == 2

    forced = save(client, draft_id, 1, name="From the phone", force="1")
    assert forced.status_code == 200
    assert SkinDraft.objects.get(id=draft_id).name == "From the phone"


def test_link_to_a_published_skin_only_if_its_yours(client, maker):
    mine = SkinFactory(creator="Maker", name="Mine")
    theirs = SkinFactory(creator="Other")
    draft_id = create(client, published=mine.id).json()["draft"]["id"]
    assert client.get(f"/api/drafts/{draft_id}/").json()["draft"]["published"] == {
        "id": mine.id,
        "name": "Mine",
    }
    save(client, draft_id, 1, published=theirs.id)
    assert SkinDraft.objects.get(id=draft_id).published_skin is None


def test_delete_takes_the_versions_too(client, maker):
    draft_id = create(client).json()["draft"]["id"]
    save(client, draft_id, 1, reason="save")
    assert client.post(f"/api/drafts/{draft_id}/delete/").json() == {"ok": True}
    assert not SkinDraftVersion.objects.exists()
    assert client.get(f"/api/drafts/{draft_id}/delete/").status_code == 405


def test_list_is_newest_first(client, maker):
    a = create(client, name="A").json()["draft"]["id"]
    b = create(client, name="B").json()["draft"]["id"]
    save(client, a, 1)
    assert [d["id"] for d in client.get("/api/drafts/").json()["drafts"]] == [a, b]


# ── Versions like a document history (owner, 2026-12-12) ────────────────


def test_a_burst_of_edits_is_one_auto_version(client, maker):
    draft_id = create(client).json()["draft"]["id"]
    first = save(client, draft_id, 1, reason="auto", name="a").json()["version"]
    again = save(client, draft_id, 2, reason="auto", name="b").json()["version"]
    assert first["number"] == again["number"] == 1  # refreshed, not a new one
    assert SkinDraftVersion.objects.get().name == "b"

    SkinDraftVersion.objects.update(created_at=timezone.now() - timedelta(minutes=3))
    assert save(client, draft_id, 3, reason="auto").json()["version"]["number"] == 2


def test_a_named_auto_version_is_not_refreshed(client, maker):
    draft_id = create(client).json()["draft"]["id"]
    save(client, draft_id, 1, reason="auto")
    named = client.post(f"/api/drafts/{draft_id}/versions/1/", {"label": "  Before   eyes "})
    assert named.json() == {"ok": True, "version": {"number": 1, "label": "Before eyes"}}
    assert save(client, draft_id, 2, reason="auto").json()["version"]["number"] == 2
    listed = client.get(f"/api/drafts/{draft_id}/versions/").json()["versions"]
    assert [(v["number"], v["label"]) for v in listed] == [(2, ""), (1, "Before eyes")]
    assert (
        client.get(f"/api/drafts/{draft_id}/versions/1/").json()["version"]["label"]
        == "Before eyes"
    )


def test_naming_someone_elses_version_is_not_found(client, maker):
    theirs = SkinDraft.objects.create(user=UserFactory(username="Other"), name="x", data={})
    SkinDraftVersion.objects.create(draft=theirs, number=1, reason="auto", name="x", data={})
    response = client.post(f"/api/drafts/{theirs.id}/versions/1/", {"label": "mine now"})
    assert response.status_code == 404
    assert SkinDraftVersion.objects.get().label == ""


NOW = timezone.now()


def _v(n, hours_ago, label="", reason="auto"):
    created = NOW - timedelta(hours=hours_ago)
    return {"id": n, "number": n, "created_at": created, "label": label, "reason": reason}


def test_thinning_keeps_the_last_day_then_hourly_then_daily():
    versions = [
        _v(1, 24 * 20 + 0.05),  # three weeks ago, same day as 2 (older)
        _v(2, 24 * 20),
        _v(3, 50.05),  # two days ago, same hour as 4 (older)
        _v(4, 50),
        _v(5, 2),  # today: all kept
        _v(6, 1.9),
        _v(7, 0),
    ]
    assert sorted(drafts.versions_to_drop(versions, NOW)) == [1, 3]


def test_past_the_cap_the_oldest_ordinary_versions_go(monkeypatch):
    monkeypatch.setattr(drafts, "KEEP_VERSIONS", 3)
    versions = [
        _v(1, 24 * 30, label="First"),
        _v(2, 24 * 29, reason="publish"),
        _v(3, 1),
        _v(4, 0.5),
        _v(5, 0),
    ]
    # Five kept by age, two over the cap: 3 and 4 go; named, published and newest stay.
    assert sorted(drafts.versions_to_drop(versions, NOW)) == [3, 4]


def test_my_skins_lists_your_published_skins_newest_first(client, maker):
    old = SkinFactory(creator="maker", name="Old")
    new = SkinFactory(creator="Maker", name="New")
    SkinFactory(creator="Someone", name="Theirs")
    skins = client.get("/api/my-skins/").json()["skins"]
    assert [s["name"] for s in skins] == ["New", "Old"]
    assert skins[0]["page_url"].endswith(f"/skins/detail/{new.id}")
    assert skins[1]["id"] == old.id


def test_my_skins_needs_sign_in(client):
    assert client.get("/api/my-skins/").status_code == 401


# ── A published draft leaves Drafts until it changes (owner, 2026-12-13) ──


def test_a_draft_matching_its_published_skin_has_no_unpublished_changes(client, maker):
    skin = SkinFactory(creator="Maker", name="Best Skin", skin_code=SKIN_CODE)
    draft_id = create(client, published=skin.id, name="Best Skin").json()["draft"]["id"]
    listed = client.get("/api/drafts/").json()["drafts"][0]
    assert listed["published"] == {"id": skin.id, "name": "Best Skin"}
    assert listed["unpublished_changes"] is False

    # The same code URL-encoded is still the same skin.
    encoded = SKIN_CODE.replace("+", "%2B").replace("=", "%3D")
    save(client, draft_id, 1, published=skin.id, name="Best Skin", skin_code=encoded)
    assert client.get("/api/drafts/").json()["drafts"][0]["unpublished_changes"] is False


def test_editing_or_renaming_a_published_draft_shows_unpublished_changes(client, maker):
    skin = SkinFactory(creator="Maker", name="Best Skin", skin_code=SKIN_CODE)
    draft_id = create(client, published=skin.id, name="Best Skin").json()["draft"]["id"]
    save(client, draft_id, 1, published=skin.id, name="Best Skin v2")
    assert client.get("/api/drafts/").json()["drafts"][0]["unpublished_changes"] is True

    unpublished = create(client).json()["draft"]
    assert unpublished["published"] is None and unpublished["unpublished_changes"] is False


def test_my_skins_names_each_skins_draft(client, maker):
    with_draft = SkinFactory(creator="Maker", name="Edited", skin_code=SKIN_CODE)
    SkinFactory(creator="Maker", name="Plain")
    older = create(client, published=with_draft.id, name="Edited").json()["draft"]["id"]
    newer = create(client, published=with_draft.id, name="Edited, changed").json()["draft"]["id"]
    skins = {s["name"]: s for s in client.get("/api/my-skins/").json()["skins"]}
    assert skins["Edited"]["draft_id"] == newer != older  # the newest
    assert skins["Edited"]["unpublished_changes"] is True
    assert skins["Plain"]["draft_id"] is None and skins["Plain"]["unpublished_changes"] is False


def test_a_layer_can_have_a_label_kept_with_the_draft():
    labelled = drafts.clean_data(data(shapes=[{**SHAPE, "label": "  left   eye "}, SHAPE]))
    assert labelled["shapes"][0]["label"] == "left eye"
    assert "label" not in labelled["shapes"][1]
    long = drafts.clean_data(data(shapes=[{**SHAPE, "label": "x" * 80}]))
    assert len(long["shapes"][0]["label"]) == 40
    blank = drafts.clean_data(data(shapes=[{**SHAPE, "label": 5}]))
    assert blank["shapes"][0]["label"] == "5"
