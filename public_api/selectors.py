"""Read-only player data for the public API.

Owns: turning replay-site answers into the public v1 shapes, applying each
player's ProfileVisibility (a hidden Level section means no level in the
API either), and caching per player so a partner's sync of a few hundred
names doesn't reach the replay service each time.
Does not own: the replay numbers (the replay service computes them from
its own database), who may call the API (auth.py), or the profile pages
(players/), whose cached profile this reuses for level history.

Only replay data is published here, plus images of the player's worn skin,
which anyone sees in game and on their profile. XP from a player's own
bonk.io login (BonkPlayer.xp) is what they gave Bonkverse, not other sites,
so it stays out of the public API. So does the skin code itself: it is the
skin (anyone holding it can wear or edit an exact copy), and the bulk lookup
would make copying every player's skin easy.
"""

from __future__ import annotations

import hashlib
from datetime import UTC

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache

from core.bonk import fold, same_name
from core.db import folded
from players.models import BonkPlayer

from integrations.replays import LOOKUP_MAX, PlayerError, lookup_players_configured
from players.models import ProfileVisibility
from players.selectors import (
    account_age,
    is_opted_out,
    profile_path,
    replay_profile,
    skin_avatar_url,
    worn_skins,
)

from accounts.services import group_member_ids
from .models import ApiKey

MAX_USERNAME_LENGTH = 100
MAX_LOOKUP_NAMES = 250

FOUND = "found"
NOT_FOUND = "not_found"
PRIVATE = "private"
UNAVAILABLE = "unavailable"

_MISSING = {"missing": True}  # cached marker: the replay site has no such player


def _cache_key(username):
    digest = hashlib.sha256(username.lower().encode("utf-8")).hexdigest()
    return f"public_api:v1:lookup:{digest}"


def valid_username(raw) -> str | None:
    """bonk.io names aren't trimmed (leading/trailing spaces can be real)."""
    if not isinstance(raw, str) or not raw or len(raw) > MAX_USERNAME_LENGTH:
        return None
    return raw


def accounts_named(names) -> dict:
    """{fold(name): BonkUser} for the Bonkverse accounts with these names,
    ignoring capitalization only (core.bonk.fold). Look one up with
    `.get(fold(name))`."""
    wanted = {fold(n) for n in names}
    if not wanted:
        return {}
    users = (
        get_user_model()
        .objects.annotate(fname=folded("username"))
        .filter(fname__in=wanted)
        .order_by("id")
    )
    found = {}
    for user in users:
        found.setdefault(fold(user.username), user)
    return found


def hidden_level_names(accounts: dict) -> set[str]:
    """Folded names (accounts_named's keys) whose owner hid their Level section."""
    hidden_user_ids = set(
        ProfileVisibility.objects.filter(
            user__in=list(accounts.values()), level_history=False
        ).values_list("user_id", flat=True)
    )
    return {name for name, user in accounts.items() if user.id in hidden_user_ids}


def bonk_accounts_named(names) -> dict:
    """{fold(name): BonkPlayer} for bonk.io accounts Bonkverse knows (from
    friend lists and logins), ignoring capitalization only. The newest
    record wins if two share a name."""
    wanted = {fold(n) for n in names}
    if not wanted:
        return {}
    players = (
        BonkPlayer.objects.annotate(fname=folded("username"))
        .filter(fname__in=wanted)
        .order_by("last_seen")
    )
    return {fold(p.username): p for p in players}


def _account(bonk_player) -> dict | None:
    """The bonk.io account: its ID (DBID, shown on public player cards too)
    and the day it was made, estimated from the ID."""
    if bonk_player is None:
        return None
    age = account_age(bonk_player.bonk_id)
    return {
        "dbid": bonk_player.bonk_id,
        "joined": age["day"].isoformat() if age else None,
        "joined_estimated": True,
    }


def _skin(username, worn, build_url) -> dict | None:
    """Images of the skin the player last wore in game (rendered on first
    request; 404 if the render service can't draw it). Never the skin code:
    see the module docstring. The URLs' `v` is a one-way digest of it."""
    if worn is None:
        return None
    return {
        "image_url": build_url(skin_avatar_url(username, worn["skin_code"], "png")),
        "thumbnail_url": build_url(skin_avatar_url(username, worn["skin_code"], "thumbnail")),
        # Same form as level.seen_at: UTC, milliseconds, "Z".
        "seen_at": worn["seen_at"]
        .astimezone(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
    }


def _replay_rows(names) -> dict:
    """{lower name: replay lookup row | _MISSING | None (unavailable)}, from
    cache where possible; misses are fetched in chunks the replay site takes."""
    rows, misses = {}, []
    for name in names:
        cached = cache.get(_cache_key(name))
        if cached is None:
            misses.append(name)
        else:
            rows[name.lower()] = cached

    for start in range(0, len(misses), LOOKUP_MAX):
        chunk = misses[start : start + LOOKUP_MAX]
        result = lookup_players_configured(chunk)
        if result.error:
            for name in chunk:
                rows.setdefault(name.lower(), None)
            continue
        for name in chunk:
            value = result.data.get(name.lower(), _MISSING)
            cache.set(_cache_key(name), value, settings.PLAYER_PROFILE_CACHE_SECONDS)
            rows[name.lower()] = value
    return rows


def _level(row) -> dict:
    return {
        "value": row.get("level"),
        "peak": row.get("peak_level"),
        "seen_at": row.get("seen_at"),
        "seen_day": row.get("seen_day"),
        "estimated": bool(row.get("seen_estimated")),
        "source": "replays",
        "replay": row.get("last"),
    }


def player_entries(names, build_url) -> list[dict]:
    """One public entry per requested name, in the order asked, duplicates
    (ignoring case) dropped. `build_url(path)` makes absolute URLs."""
    seen, unique = set(), []
    for name in names:
        if fold(name) not in seen:
            seen.add(fold(name))
            unique.append(name)
    accounts = accounts_named(unique)
    hidden = hidden_level_names(accounts)
    bonk_players = bonk_accounts_named(unique)
    skins = worn_skins(unique)
    rows = _replay_rows(unique)

    entries = []
    for requested in unique:
        # Accounts, bonk.io accounts and skins are keyed by fold. The replay
        # rows are keyed by the replay site's lower(), which a look-alike
        # spelling can share with the real name, so a row counts only if
        # it's spelled like the request (same_name, below).
        name = fold(requested)
        row = rows.get(requested.lower())
        account = accounts.get(name)
        bonk_player = bonk_players.get(name)
        worn = skins.get(name)
        if is_opted_out(requested) or (
            bonk_player is not None and bonk_player.opted_out_at is not None
        ):
            # Asked not to have a profile (players/opt_out.py): private,
            # with nothing else about them.
            entries.append(
                {
                    "requested": requested,
                    "username": requested,
                    "status": PRIVATE,
                    "level": None,
                    "games": None,
                    "account": None,
                    "bonkverse_account": False,
                    "profile_url": None,
                    "skin": None,
                }
            )
            continue
        entry = {
            "requested": requested,
            "username": requested,
            "status": FOUND,
            "level": None,
            "games": None,
            "account": _account(bonk_player),
            "bonkverse_account": account is not None,
            "profile_url": None,
        }
        if row is None:
            entry["status"] = UNAVAILABLE
        elif (
            row is _MISSING
            or row.get("missing")
            # The replay site's answer for another name than the one asked
            # for (it matches names more loosely than Bonkverse does), or
            # one that doesn't say whose it is.
            or not same_name(row.get("username"), requested)
        ):
            entry["status"] = NOT_FOUND
            known = account or bonk_player
            if known is not None:
                entry["username"] = known.username
                entry["profile_url"] = build_url(profile_path(known.username))
        else:
            entry["username"] = row["username"]
            entry["games"] = row.get("games")
            entry["profile_url"] = build_url(profile_path(entry["username"]))
            if name in hidden:
                entry["status"] = PRIVATE
            else:
                entry["level"] = _level(row)
        entry["skin"] = _skin(entry["username"], worn, build_url)
        entries.append(entry)
    return entries


def level_history(username):
    """(data, error) for one player's level history. Error is NOT_FOUND,
    PRIVATE or UNAVAILABLE."""
    accounts = accounts_named([username])
    if fold(username) in hidden_level_names(accounts) or is_opted_out(username):
        return None, PRIVATE

    profile, error = replay_profile(username)
    if profile is None:
        return None, UNAVAILABLE if error == PlayerError.UNAVAILABLE else NOT_FOUND

    summary = profile.get("summary") or {}
    return {
        "username": profile.get("username") or username,
        "current_level": summary.get("current_level"),
        "peak_level": summary.get("peak_level"),
        # Each new highest level, when it was first seen in a replay. `at` is
        # exact only for live-collected replays; `day` is always set.
        "level_ups": [
            {
                "level": up.get("level"),
                "day": up.get("day"),
                "at": up.get("at"),
                "replay": {"cycle": up.get("cycle"), "id": up.get("id")},
            }
            for up in profile.get("level_ups") or []
        ],
        # Highest level seen on each day the player was in a replay.
        "days": [{"day": d.get("day"), "level": d.get("level")} for d in profile.get("days") or []],
    }, None


def keys_for(user):
    """The person's API keys for the developer portal list: those of every
    bonk.io account in their group (keys are shared across a group, RFC-0003
    phase 5), active first, newest first."""
    return (
        ApiKey.objects.filter(owner_id__in=group_member_ids(user))
        .select_related("owner")
        .order_by("-is_active", "-created_at")
    )


def own_key(user, prefix):
    """One of the person's keys (any account in their group; active or
    revoked) by its prefix, or None."""
    return ApiKey.objects.filter(owner_id__in=group_member_ids(user), prefix=prefix).first()
