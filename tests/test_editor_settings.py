"""The skin editor's account settings: recent colours (skins/editor_settings.py)."""

import json

import pytest

from skins import editor_settings
from skins.models import EditorSettings
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

URL = "/api/editor-settings/"


def test_clean_lowercases_drops_repeats_and_keeps_ten():
    raw = json.dumps(["#FF0000", "#ff0000", "#00ff00"] + [f"#0000{i:02x}" for i in range(12)])
    cleaned = editor_settings.clean_recent_colours(raw)
    assert cleaned[:2] == ["#ff0000", "#00ff00"]
    assert len(cleaned) == editor_settings.MAX_RECENT


@pytest.mark.parametrize(
    "raw", ["", "nope", '{"a": 1}', '["red"]', '["#fff"]', "[1]", '["#12345g"]']
)
def test_clean_refuses_anything_else(raw):
    with pytest.raises(editor_settings.SettingsError):
        editor_settings.clean_recent_colours(raw)


def test_signed_out_is_refused(client):
    assert client.get(URL).status_code == 401
    assert client.post(URL, {"recent_colours": "[]"}).status_code == 401


def test_new_account_has_none(client):
    client.force_login(UserFactory())
    assert client.get(URL).json() == {"ok": True, "recent_colours": []}
    assert not EditorSettings.objects.exists()


def test_save_then_read_back(client):
    user = UserFactory()
    client.force_login(user)
    res = client.post(URL, {"recent_colours": json.dumps(["#AABBCC", "#112233"])})
    assert res.status_code == 200
    assert res.json()["recent_colours"] == ["#aabbcc", "#112233"]
    client.post(URL, {"recent_colours": json.dumps(["#000000"])})
    assert client.get(URL).json()["recent_colours"] == ["#000000"]
    assert EditorSettings.objects.get(user=user).recent_colours == ["#000000"]


def test_bad_or_missing_list_is_422(client):
    client.force_login(UserFactory())
    assert client.post(URL, {"recent_colours": '["blue"]'}).json()["error"] == "bad_colours"
    assert client.post(URL, {}).json()["error"] == "nothing_to_save"


def test_each_account_has_its_own(client):
    a, b = UserFactory(), UserFactory()
    client.force_login(a)
    client.post(URL, {"recent_colours": json.dumps(["#111111"])})
    client.force_login(b)
    assert client.get(URL).json()["recent_colours"] == []
