"""/robots.txt: crawlers skip player subpages and private pages, while
profiles, skins and link previews stay open (site_pages.views.pages)."""

import re

import pytest

from site_pages.views.pages import ROBOTS_TXT


def _groups():
    """{user agent: [(rule, path pattern)]} from ROBOTS_TXT."""
    groups, agents, in_rules = {}, [], False
    for line in ROBOTS_TXT.splitlines():
        if not line.strip():
            continue
        field, value = (part.strip() for part in line.split(":", 1))
        if field == "User-agent":
            if in_rules:
                agents, in_rules = [], False
            agents.append(value)
            groups.setdefault(value, [])
        elif field in ("Allow", "Disallow"):
            in_rules = True
            for agent in agents:
                groups[agent].append((field, value))
    return groups


def _allowed(agent, path):
    """Google's rule: the longest matching pattern wins; Allow wins a tie."""
    best = ("Allow", "")
    for rule, pattern in _groups()[agent]:
        regex = "^" + ".*".join(map(re.escape, pattern.split("*")))
        if re.match(regex, path) and (
            len(pattern) > len(best[1]) or (len(pattern) == len(best[1]) and rule == "Allow")
        ):
            best = (rule, pattern)
    return best[0] == "Allow"


def test_served_as_cacheable_plain_text(client):
    response = client.get("/robots.txt")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/plain")
    assert "max-age" in response["Cache-Control"]
    assert response.content.decode() == ROBOTS_TXT


@pytest.mark.parametrize(
    "path",
    [
        "/player/Someone/maps/",
        "/player/Someone/maps",
        "/player/Some One/friends/",
        "/player/Someone/activity/",
        "/player/Someone/level/",
        "/player/Someone/people/",
        "/player/Someone/skins/",
        "/player/Someone/skin-thumb.png",
        "/player/Someone/skin.png",
        "/player/Someone/slot/1.png",
        "/search/?q=sword",
        "/tools/xp/player.json?name=x",
        "/login/room/",
        "/api/bot/skins/latest/",
        "/settings/profile/",
    ],
)
def test_crawlers_skip_player_subpages_and_private_pages(path):
    assert not _allowed("*", path)


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/player/Someone/",
        "/players/",
        "/skins/detail/123",
        "/category/anime/",
        "/new/",
        "/tools/xp/",
        "/media/skins/1.png",
        "/static/site_pages/css/home.css",
        "/serverlist/",
        "/developers/",
    ],
)
def test_crawlers_can_still_find_profiles_skins_and_pages(path):
    assert _allowed("*", path)


@pytest.mark.parametrize("agent", ["Discordbot", "Twitterbot", "facebookexternalhit"])
def test_link_previews_unfurl_any_page(agent):
    assert _allowed(agent, "/player/Someone/maps/")
    assert _allowed(agent, "/skins/share/1/0b8c/")
