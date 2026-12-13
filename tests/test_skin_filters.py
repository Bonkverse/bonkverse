"""Skin filters (skins/filters.py): Search, New, Top skins and category pages."""

from datetime import timedelta

import pytest
from django.test import RequestFactory
from django.utils import timezone

from skins.filters import SkinFilters
from skins.models import Skin
from tests.factories import SkinFactory, wear_code

pytestmark = pytest.mark.django_db


def _filters(query, **kwargs):
    return SkinFilters.from_request(RequestFactory().get("/x/" + query), **kwargs)


def _skin(name, colours=(), style="", upvotes=0, days_old=0, code=None):
    skin = SkinFactory(
        name=name,
        skin_code=code or wear_code(),
        labels={"style": style, "themes": [], "objects": [], "colors": list(colours)},
        upvotes=upvotes,
    )
    if days_old:
        Skin.objects.filter(pk=skin.pk).update(created_at=timezone.now() - timedelta(days=days_old))
    return skin


# --- reading and applying --------------------------------------------------------


def test_reads_known_values_only_and_counts_them():
    f = _filters("?wearable=1&colour=red&colour=nope&colour=red&style=space&uploaded=week")
    assert (f.wearable, f.colours, f.styles, f.uploaded) == (True, ["red"], ["space"], "week")
    assert f.count == 4
    assert not _filters("?colour=nope&uploaded=forever")


def test_a_page_only_reads_the_groups_it_offers():
    f = _filters("?uploaded=week&style=space", groups=("wearable", "colour", "style"))
    assert f.uploaded == "" and f.styles == ["space"]
    assert [g["key"] for g in f.panel()] == ["wearable", "colour", "style"]


def test_colours_match_shades_and_any_colour_in_the_group_counts():
    _skin("A", colours=["dark red"])
    _skin("B", colours=["navy"])
    _skin("C", colours=["green", "multicolored"])
    _skin("D", colours=["reddish brown"])

    def names(q):
        return sorted(_filters(q).apply(Skin.objects.all()).values_list("name", flat=True))

    assert names("?colour=red") == ["A", "D"]
    assert names("?colour=red&colour=blue") == ["A", "B", "D"]


def test_groups_all_apply():
    _skin("Space red", colours=["red"], style="cosmic galaxy")
    _skin("Space blue", colours=["blue"], style="space")
    _skin("Red cat", colours=["red"], style="cartoon")
    _skin("Big red", colours=["red"], style="space", code=wear_code(layers=17))
    found = _filters("?colour=red&style=space&wearable=1").apply(Skin.objects.all())
    assert list(found.values_list("name", flat=True)) == ["Space red"]


def test_uploaded():
    _skin("Today")
    _skin("Last month", days_old=40)
    found = _filters("?uploaded=month").apply(Skin.objects.all())
    assert list(found.values_list("name", flat=True)) == ["Today"]


def test_chips_remove_one_filter_and_keep_the_rest():
    f = _filters("?colour=red&style=space")
    chips = f.chips([("q", "cat")])
    assert [c["label"] for c in chips] == ["Red", "Space & Cosmic"]
    assert chips[0]["url"] == "?q=cat&style=space"
    assert f.clear_url([("q", "cat")]) == "?q=cat"


# --- pages -----------------------------------------------------------------------


def test_search_page_has_the_filters_button_and_no_wearable_checkbox(client):
    html = client.get("/search/").content.decode()
    assert 'aria-controls="skin-filters"' in html and "Filters" in html
    assert "Wearable only" not in html


def test_search_with_filters_and_no_query_lists_every_match(client):
    _skin("Ruby", colours=["red"])
    _skin("Sky", colours=["blue"])
    html = client.get("/search/?colour=red").content.decode()
    assert "Ruby" in html and "Sky" not in html
    assert 'aria-label="Remove filter: Red"' in html


def test_search_keeps_filters_with_a_query(client):
    _skin("Cat red", colours=["red"])
    _skin("Cat blue", colours=["blue"])
    html = client.get("/search/?q=Cat&colour=blue").content.decode()
    assert "Cat blue" in html and "Cat red" not in html
    assert 'value="blue" checked' in html


def test_new_page_filters_but_has_no_uploaded_group(client):
    _skin("New red", colours=["red"])
    _skin("New blue", colours=["blue"])
    html = client.get("/new/?colour=red").content.decode()
    assert "New red" in html and "New blue" not in html
    assert 'name="uploaded"' not in html
    assert 'href="?period=week&amp;colour=red"' in html  # period chips keep filters


def test_category_page_filters_but_has_no_style_group(client):
    _skin("Moon red", colours=["red"], style="space")
    _skin("Moon blue", colours=["blue"], style="space")
    html = client.get("/category/space/?colour=blue").content.decode()
    assert "Moon blue" in html and "Moon red" not in html
    assert 'name="style"' not in html
    assert '<input type="hidden" name="sort" value="favorites">' in html


def test_top_skins_filters(client):
    _skin("Top red", colours=["red"], upvotes=5)
    _skin("Top blue", colours=["blue"], upvotes=9)
    html = client.get("/leaderboards/upvoted/?colour=red").content.decode()
    assert "Top red" in html and "Top blue" not in html
    assert 'name="uploaded"' not in html
    assert "?period=week&amp;colour=red" in html


def test_an_empty_filtered_page_says_to_remove_a_filter(client):
    _skin("Only blue", colours=["blue"])
    html = client.get("/new/?colour=pink").content.decode()
    assert "No skins match these filters" in html
