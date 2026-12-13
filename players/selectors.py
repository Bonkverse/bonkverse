"""Read-only queries for player profile pages.

A profile exists for anyone with registered replays, a Bonkverse account,
or a bonk.io account Bonkverse knows from friend lists. It is split into
tabs (Overview, Activity, Level, Maps & modes, People, Friends, Skins). A
Bonkverse account adds the Skins tab, Flash friends and the visibility
switches (ProfileVisibility): a hidden section's tab and Overview card
disappear for visitors; the owner always sees everything.

A player's worn skin (players/worn_skins.py) is their avatar wherever their
initials would show: the profile header, player cards, people lists, the
Friends tab and the XP calculator; and, for the signed-in visitor, the site
header and My Profile (user_skin_avatars, through context_processors.py).
"""

from __future__ import annotations

import hashlib
from urllib.parse import quote, urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db.models import Case, Count, Exists, F, IntegerField, OuterRef, Q, Value, When
from django.db.models.functions import Lower, RTrim
from django.utils import timezone

from core.bonk import fold, same_name
from core.bonk.skin_codes import DEFAULT_SKIN_CODE
from core.db import folded
from integrations.replays import (
    PlayerError,
    get_player_configured,
    get_player_map_configured,
    level_distribution_configured,
    lookup_players_configured,
    search_players_configured,
)
from core.pagination import elided_page_range
from skins.selectors import (
    SKIN_SORTS,
    account_links_for,
    bonk_players_named,
    creator_stats,
    flash_friend_counts,
    decorate_skins_for_user,
    favorites_of,
    skins_created_by,
    with_edit_tags,
)

from accounts.models import BonkAccountLink
from accounts.services import shown_alongside
from skins.services import code_digest
from .models import BonkPlayer, FlashFriend, FlashFriendship, Friendship

from . import calculator, charts, opt_out, search
from .roles import role_for
from .models import ProfileVisibility

# Avatar image routes (players/urls.py), by image kind.
SKIN_AVATAR_FILES = {"png": "skin.png", "thumbnail": "skin-thumb.png"}

FEATURED_SKINS = 6  # one row of six on the Overview (design review)
TOP_FRIENDS = 5
SKINS_PER_PAGE = 24

# (slug, label, the ProfileVisibility section that hides it, needs replays)
TABS = [
    ("", "Overview", None, False),
    ("activity", "Activity", "activity", True),
    ("level", "Level", "level_history", True),
    ("maps", "Maps & modes", "maps_and_modes", True),
    ("people", "People", "play_partners", True),
    ("friends", "Friends", "friends", False),
    ("skins", "Skins", None, False),
]

# For other apps (public_api): a bonk.io account's age from its ID, and the
# path of a player's profile page.
account_age = calculator.account_age
profile_path = charts.profile_path
# Whether a player asked not to have a profile (players/opt_out.py).
is_opted_out = opt_out.is_opted_out


def _cache_key(*parts):
    # Hashed only to keep any username (spaces, symbols) a safe cache key.
    # fold, not lower(): a look-alike spelling gets its own entry instead of
    # sharing (and being able to overwrite) the real name's.
    raw = "\x1f".join(fold(str(p)) for p in parts)
    return "players:v2:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cached(key, fetch):
    """(data, error) from cache or `fetch()`. "Not found" is cached too, so a
    missing name can't make every request reach the replay service; outages
    are not."""
    found = cache.get(key)
    if found is not None:
        return found
    result = fetch()
    value = (result.data, result.error)
    if result.error not in (PlayerError.UNAVAILABLE, PlayerError.NOT_CONFIGURED):
        cache.set(key, value, settings.PLAYER_PROFILE_CACHE_SECONDS)
    return value


def replay_profile(username):
    """(profile, error) for the replay player named `username`.

    The replay site matches names with its database's lower(), which also
    turns some non-English letters into English ones ("İ" into "i"). A
    profile under another name than the one asked for is someone else's:
    answering with it would show their replays where their own privacy
    switches aren't looked up (they're found by name too). So it counts as
    not found (core.bonk.usernames.fold).
    """
    profile, error = _cached(
        _cache_key("profile", username), lambda: get_player_configured(username)
    )
    # The replay site always says whose profile it is (`username`). One that
    # doesn't is refused too, so this check can't be switched off by an
    # answer that leaves the name out.
    if profile is not None and not same_name(profile.get("username"), username):
        return None, PlayerError.NOT_FOUND
    return profile, error


def replay_map(username, mapid):
    return _cached(
        _cache_key("map", username, mapid), lambda: get_player_map_configured(username, mapid)
    )


def site_account(username):
    """The Bonkverse account for a bonk.io username, if there is one.
    Site accounts are named after their bonk.io username.

    `__iexact` narrows it down in the database; `same_name` decides, so the
    account found is the one a profile's privacy switches belong to and
    never a look-alike's (core.bonk.usernames.fold)."""
    matches = get_user_model().objects.filter(username__iexact=username).order_by("id")
    return next((user for user in matches if same_name(user.username, username)), None)


def worn_skins(names):
    """{fold(name): {"skin_code", "seen_at"}} for the names whose player has
    a worn skin. Look one up with `.get(fold(name))`.

    Several BonkPlayers can share a name (copies from replays); the newest
    sighting wins. A player spelled with a look-alike letter has its own key
    (core.bonk.fold), so it can't take the real name's place.
    """
    wanted = {fold(n) for n in names if n}
    if not wanted:
        return {}
    query = Q()
    for name in wanted:
        query |= Q(username__iexact=name)
    found = {}
    rows = (
        BonkPlayer.objects.filter(query, worn_skin_code__isnull=False, opted_out_at__isnull=True)
        .order_by("-worn_skin_seen_at")
        .values_list("username", "worn_skin_code", "worn_skin_seen_at")
    )
    for username, skin_code, seen_at in rows:
        found.setdefault(fold(username), {"skin_code": skin_code, "seen_at": seen_at})
    return found


def worn_skin_codes(names):
    """{fold(name): worn skin code} for the names whose player has one."""
    return {name: skin["skin_code"] for name, skin in worn_skins(names).items()}


def skin_version(skin_code):
    """The `v` in a skin avatar URL: changes when the skin does."""
    return code_digest(skin_code)[:12]


def skin_avatar_url(username, skin_code, kind="thumbnail"):
    """URL of a player's skin avatar. The code's digest is in the query, so
    the URL (and every cached copy) changes when they change skin."""
    path = charts.profile_path(username) + SKIN_AVATAR_FILES[kind]
    return f"{path}?v={skin_version(skin_code)}"


USER_SKIN_CACHE_SECONDS = 300


def _user_skin_cache_key(user_id):
    return f"players:user_skin:{user_id}"


def user_skin_avatars(user):
    """{"png": url, "thumbnail": url} for a signed-in user's worn skin, or {}.

    Found through their linked bonk.io account: one indexed query, since it
    runs for the site header on every page. (Worn skins are only recorded on
    players with a bonk_id, which signing in links.) Cached per user
    for USER_SKIN_CACHE_SECONDS; players.services.forget_user_skin clears it
    when they sign in or wear a skin.
    """
    if not getattr(user, "is_authenticated", False):
        return {}
    key = _user_skin_cache_key(user.pk)
    found = cache.get(key)
    if found is None:
        found = _user_skin(user) or ()
        cache.set(key, found, USER_SKIN_CACHE_SECONDS)
    if not found:
        return {}
    username, skin_code = found
    return {kind: skin_avatar_url(username, skin_code, kind) for kind in SKIN_AVATAR_FILES}


def _user_skin(user):
    """(player username, worn skin code) for a user, or None."""
    link = (
        BonkAccountLink.objects.filter(
            user=user, active=True, bonk_player__worn_skin_code__isnull=False
        )
        .order_by("-bonk_player__worn_skin_seen_at")
        .values_list("bonk_player__username", "bonk_player__worn_skin_code")
        .first()
    )
    return tuple(link) if link else None


def with_skin_avatars(rows, key="username"):
    """`rows` (dicts) with "skin" set to each player's avatar URL, or None."""
    codes = worn_skin_codes([row[key] for row in rows])
    for row in rows:
        skin_code = codes.get(fold(row[key]))
        row["skin"] = skin_avatar_url(row[key], skin_code) if skin_code else None
    return rows


def visibility_for(user):
    """The user's switches, or the all-public defaults if they never saved any."""
    return ProfileVisibility.objects.filter(user=user).first() or ProfileVisibility(user=user)


def profile_base(username, viewer, active=""):
    """What every tab shares: who this is, what the viewer may see, the
    replay profile and the tab bar. None when there's no such player."""
    # All three are found by name, and all three must be the same name
    # (same_name: only A-Z fold). A profile or player found under a
    # look-alike spelling of the URL's name, with no account found for it,
    # would be shown with every section public.
    profile, error = replay_profile(username)
    account = site_account(username)
    lookup_name = (profile or {}).get("username") or (account.username if account else username)
    bonk_player = bonk_players_named([lookup_name]).get(fold(lookup_name))
    if (
        profile is None
        and account is None
        and bonk_player is None
        and error == PlayerError.NOT_FOUND
    ):
        return None

    is_owner = bool(
        account and viewer.is_authenticated and same_name(viewer.username, account.username)
    )
    # Opted out (players/opt_out.py): nothing but an "unavailable" page, for
    # every tab and the calculator, unless it's the owner looking.
    if not is_owner and (
        (bonk_player is not None and bonk_player.opted_out_at is not None)
        or opt_out.is_opted_out(lookup_name)
        or opt_out.is_opted_out(username)
    ):
        return {"opted_out": True, "username": lookup_name}
    visibility = visibility_for(account) if account else None
    saved = (
        visibility.as_dict()
        if visibility
        else {
            f: f not in ProfileVisibility.PRIVATE_BY_DEFAULT
            for f, _, _ in ProfileVisibility.SECTIONS
        }
    )
    shown = {f: True for f in saved} if is_owner else saved
    name = (profile or {}).get("username") or (
        account.username if account else bonk_player.username if bonk_player else username
    )

    tabs = []
    for slug, label, section, needs_replays in TABS:
        if section and not shown[section]:
            continue
        if needs_replays and profile is None:
            continue
        if slug == "skins" and not (
            account and (shown["skins"] or shown["favorites"] or shown["skin_slots"])
        ):
            continue
        if slug == "friends" and not (bonk_player or account):
            continue
        tabs.append(
            {
                "slug": slug,
                "label": label,
                "url": charts.profile_path(name, slug),
                "active": slug == active,
                "private": bool(section and not saved[section]),
            }
        )

    links = charts.ReplayLinks(settings.BONKVERSE_REPLAYS_URL)
    skin_code = worn_skin_codes([name]).get(fold(name))
    return {
        "skin_avatar": skin_avatar_url(name, skin_code, "png") if skin_code else None,
        "bonk_player": bonk_player,
        "account_age": calculator.account_age(bonk_player.bonk_id) if bonk_player else None,
        "username": name,
        # A label like "Bot" and what it means, for a few known names (roles.py).
        "role": role_for(name),
        "account": account,
        # "Also plays as…": the account's other bonk.io accounts, when its
        # group chose to show them (RFC-0003 phase 5); else [].
        "also_plays_as": shown_alongside(account) if account else [],
        "is_owner": is_owner,
        "shown": shown,
        # Whether the owner made their skin slots public (skin_slots).
        "saved_skin_slots": saved["skin_slots"],
        "hidden_labels": [
            label
            for f, label, _ in ProfileVisibility.SECTIONS
            if not saved[f] and f not in ProfileVisibility.PRIVATE_BY_DEFAULT
        ],
        "profile": profile,
        "replays_error": error,
        "summary": charts.summary(profile) if profile else None,
        "links": links,
        "all_replays_url": links.player_replays(name),
        "tabs": tabs,
        "active_tab": active,
        "tab_allowed": any(t["slug"] == active for t in tabs),
    }


def overview(base, viewer):
    profile, shown, links = base["profile"], base["shown"], base["links"]
    ctx = {}
    if shown["friends"] and any(t["slug"] == "friends" for t in base["tabs"]):
        ctx["friend_counts"] = friend_counts(base, viewer)
    if profile:
        today = timezone.now().date()
        maps = profile.get("maps") or []
        ctx.update(
            sparkline=charts.sparkline(profile.get("days", [])) if shown["level_history"] else None,
            main_mode=charts.main_mode(profile.get("modes", []))
            if shown["maps_and_modes"]
            else None,
            home_map=(charts.map_rows(maps[:1], links) or [None])[0]
            if shown["maps_and_modes"]
            else None,
            heatmap=charts.heatmap(profile.get("days", []), today) if shown["activity"] else None,
            level_card=calculator.level_card(
                profile["summary"].get("current_level"),
                xp=base["bonk_player"].xp if base["bonk_player"] else None,
            )
            if shown["level_history"]
            else None,
            streaks=charts.streaks(profile.get("days", []), today) if shown["activity"] else None,
            partners=with_skin_avatars(
                charts.people_rows((profile.get("played_with") or [])[:4], links, base["username"])
            )
            if shown["play_partners"]
            else None,
            milestones=charts.milestones(
                profile,
                links,
                show_level=shown["level_history"],
                show_activity=shown["activity"],
            )[:5],
        )
        # The level card shows the level, so the header leaves it out
        # ("Level 206" twice in view, design review).
        ctx["level_in_body"] = bool(ctx["sparkline"])
    account = base["account"]
    if account and shown["skins"]:
        ctx["featured"] = list(skins_created_by(account.username, "top")[:FEATURED_SKINS])
        ctx["skins_total"] = skins_created_by(account.username).count()
    return ctx


def activity(base):
    profile = base["profile"]
    today = timezone.now().date()
    sessions = profile.get("sessions") or {}
    return {
        "heatmap": charts.heatmap(profile.get("days", []), today),
        "streaks": charts.streaks(profile.get("days", []), today),
        "sessions": {
            "count": sessions.get("count") or 0,
            "typical": charts.minutes_label(sessions.get("median_minutes")),
            "longest": charts.minutes_label(sessions.get("longest_minutes")),
        },
        "script_data": charts.activity_script_data(profile),
    }


def level(base):
    profile = base["profile"]
    return {
        "sparkline": charts.sparkline(profile.get("days", []), width=1000, height=280),
        "level_ups": charts.level_ups(profile, base["links"], limit=10),
        "script_data": charts.level_script_data(profile),
    }


def maps(base, mapid=None):
    profile, links = base["profile"], base["links"]
    rows = charts.map_rows(profile.get("maps") or [], links)
    selected = next((m for m in rows if m["mapid"] == mapid), rows[0] if rows else None)
    detail, detail_error = None, None
    if selected:
        data, detail_error = replay_map(base["username"], selected["mapid"])
        if data:
            detail = charts.map_detail(
                data, links, base["username"], int(profile["summary"]["games"])
            )
            with_skin_avatars(detail["people"])
    return {
        "modes": charts.mode_bars(profile.get("modes") or []),
        "rooms": charts.room_split(profile.get("rooms")),
        "maps": rows,
        "selected": selected,
        "detail": detail,
        "detail_error": detail_error,
    }


PEOPLE_LISTS = [
    # (key, switch label, profile field, what a count is, empty text)
    ("with", "Plays with", "played_with", "replays", "No registered players seen together yet."),
    ("team", "Teams with", "teammates", "team games", "No team games with registered players yet."),
    (
        "against",
        "Plays against",
        "rivals",
        "games against",
        "No team games or 1v1s against registered players yet.",
    ),
]


def people(base, which=None):
    """The People tab: one ranked list at a time, with a switch between
    plays with / teams with / plays against (design review)."""
    profile, links, name = base["profile"], base["links"], base["username"]
    keys = [key for key, *_ in PEOPLE_LISTS]
    which = which if which in keys else keys[0]
    key, title, field, unit, empty = next(row for row in PEOPLE_LISTS if row[0] == which)
    return {
        "lists": [{"key": k, "title": t} for k, t, *_ in PEOPLE_LISTS],
        "list": {
            "key": key,
            "title": title,
            "unit": unit,
            "empty": empty,
            "rows": with_skin_avatars(charts.people_rows(profile.get(field) or [], links, name)),
        },
    }


# ── Friends tab ──────────────────────────────────────────────────

FRIENDS_CAP = 5000  # per list sent to the page; bigger lists are cut


def _hidden_friend_lists(viewer):
    """BonkPlayer ids and lower usernames of members who hid their friend
    list (ProfileVisibility.friends), except the viewer: they're left out of
    other players' lists too, so their list can't be pieced back together."""
    hidden = ProfileVisibility.objects.filter(friends=False)
    if viewer.is_authenticated:
        hidden = hidden.exclude(user=viewer)
    users = list(hidden.values_list("user_id", "user__username"))
    ids = set(
        BonkAccountLink.objects.filter(user_id__in=[u for u, _ in users], active=True).values_list(
            "bonk_player_id", flat=True
        )
    )
    # Opted-out players (players/opt_out.py) are left out of everyone's list.
    ids |= opt_out.opted_out_ids()
    names = {name.lower() for _, name in users}
    names |= set(opt_out.opted_out_names())
    return ids, names


def friend_ids(player):
    """Ids of the BonkPlayers on `player`'s bonk.io friend list."""
    if player is None:
        return set()
    low = Friendship.objects.filter(player_low=player).values_list("player_high_id", flat=True)
    high = Friendship.objects.filter(player_high=player).values_list("player_low_id", flat=True)
    return set(low) | set(high)


def flash_names(user):
    """{lower name: (name, BonkPlayer or None)} of `user`'s imported Flash
    friends."""
    if user is None:
        return {}
    rows = FlashFriendship.objects.filter(user=user).select_related("flash_friend__bonk_player")
    return {
        r.flash_friend.name.lower(): (r.flash_friend.name, r.flash_friend.bonk_player) for r in rows
    }


def viewer_player(viewer):
    """The viewer's own bonk.io account, if they're signed in."""
    if not viewer.is_authenticated:
        return None
    link = (
        BonkAccountLink.objects.filter(user=viewer, active=True)
        .select_related("bonk_player")
        .order_by("-connected_at")
        .first()
    )
    if link:
        return link.bonk_player
    return bonk_players_named([viewer.username]).get(fold(viewer.username))


def _joined(bonk_id):
    age = calculator.account_age(bonk_id)
    return age["day"].strftime("%b %Y") if age else None


def friend_counts(base, viewer):
    """The Overview's Friends card: how many friends, Flash friends and
    mutual friends, and up to TOP_FRIENDS of them to show: the ones they play
    with most first, then the friends with the most friends."""
    player, account = base["bonk_player"], base["account"]
    hidden_ids, hidden_names = _hidden_friend_lists(viewer)
    ids = friend_ids(player) - hidden_ids
    if hidden_names and ids:
        ids -= set(
            BonkPlayer.objects.annotate(lname=Lower("username"))
            .filter(id__in=ids, lname__in=hidden_names)
            .values_list("id", flat=True)
        )
    mine = viewer_player(viewer)
    is_self = mine is not None and player is not None and mine.pk == player.pk
    mutual = len(ids & friend_ids(mine)) if mine and not is_self else None
    flash = FlashFriendship.objects.filter(user=account).count() if account else 0
    return {"friends": len(ids), "flash": flash, "mutual": mutual, "top": _top_friends(base, ids)}


def _top_friends(base, ids):
    if not ids:
        return []
    partners = [p["username"].lower() for p in ((base["profile"] or {}).get("played_with") or [])]
    rank = {name: i for i, name in enumerate(partners)}
    together = list(
        BonkPlayer.objects.annotate(lname=Lower("username")).filter(id__in=ids, lname__in=partners)
    )
    together.sort(key=lambda p: rank[p.username.lower()])
    picked = together[:TOP_FRIENDS]
    if len(picked) < TOP_FRIENDS:
        picked += (
            BonkPlayer.objects.filter(id__in=ids)
            .exclude(id__in=[p.id for p in picked])
            .order_by(F("last_friend_count").desc(nulls_last=True), Lower("username"))[
                : TOP_FRIENDS - len(picked)
            ]
        )
    return [
        {
            "username": p.username,
            "shown": shown_name(p.username),
            "initials": initials(p.username),
            "skin": _versioned_thumb(p.username, skin_version(p.worn_skin_code))
            if p.worn_skin_code
            else None,
            "url": charts.profile_path(p.username),
        }
        for p in picked
    ]


def friends(base, viewer):
    """The Friends tab: bonk.io friends, Flash friends, and the ones the
    viewer has too. Names, join dates and counts go to the page as JSON for
    instant search; the first rows are also in the HTML."""
    player, account = base["bonk_player"], base["account"]
    mine = viewer_player(viewer)
    is_self = base["is_owner"] or (mine is not None and player is not None and mine.pk == player.pk)

    hidden_ids, hidden_names = _hidden_friend_lists(viewer)
    ids = friend_ids(player) - hidden_ids
    mine_ids = friend_ids(mine) if mine and not is_self else set()
    rows = (
        BonkPlayer.objects.filter(id__in=ids)
        .annotate(
            linked=Exists(BonkAccountLink.objects.filter(bonk_player=OuterRef("pk"), active=True))
        )
        .order_by(Lower("username"), "pk")
    )
    bonk_rows = []
    for p in rows[:FRIENDS_CAP]:
        if p.username.lower() in hidden_names:
            continue
        bonk_rows.append(
            {
                "n": p.username,
                "j": _joined(p.bonk_id),
                "id": p.bonk_id,
                "f": p.last_friend_count or 0,
                "m": bool(p.linked),
                "mu": p.id in mine_ids,
                "you": mine is not None and p.id == mine.id,
                # The page script builds the avatar URL from the name and this.
                "s": skin_version(p.worn_skin_code) if p.worn_skin_code else None,
            }
        )

    theirs = flash_names(account)
    mine_flash = flash_names(viewer if viewer.is_authenticated else None) if not is_self else {}
    flash_rows = [
        {
            "n": name,
            "now": bp.username if bp and bp.username.lower() != name.lower() else None,
            "p": bool(bp),
            "mu": key in mine_flash,
            "s": skin_version(bp.worn_skin_code) if bp and bp.worn_skin_code else None,
        }
        for key, (name, bp) in sorted(theirs.items())[:FRIENDS_CAP]
        if not (bp and bp.id in hidden_ids) and not opt_out.is_opted_out(name)
    ]

    you_are_friends = mine is not None and not is_self and mine.id in ids
    return {
        "friend_data": {
            "bonk": bonk_rows,
            "flash": flash_rows,
            "viewer": mine.username if mine and not is_self else None,
        },
        "bonk_total": len(bonk_rows),
        "flash_total": len(flash_rows),
        "mutual_total": sum(r["mu"] for r in bonk_rows),
        "flash_mutual_total": sum(r["mu"] for r in flash_rows),
        "bonk_preview": [
            dict(
                r,
                url=charts.profile_path(r["n"]),
                shown=shown_name(r["n"]),
                initials=initials(r["n"]),
                skin=_versioned_thumb(r["n"], r["s"]),
            )
            for r in bonk_rows[:60]
        ],
        "flash_preview": [
            dict(
                r,
                shown=shown_name(r["n"]),
                initials=initials(r["n"]),
                skin=_versioned_thumb(r["now"] or r["n"], r["s"]),
            )
            for r in flash_rows[:60]
        ],
        "has_flash": account is not None,
        "can_compare": mine is not None and not is_self,
        "you_are_friends": you_are_friends,
        "is_self": is_self,
        "synced": player is not None and (player.last_friend_count or bool(ids)),
    }


def initials(name):
    return name.strip()[:2].upper() or "?"


def _versioned_thumb(username, version):
    """A thumbnail avatar URL from a name and a skin_version, or None."""
    if not version:
        return None
    path = charts.profile_path(username) + SKIN_AVATAR_FILES["thumbnail"]
    return f"{path}?v={version}"


def slot_link(account, bonk_player):
    """The account link whose slots a profile shows: this bonk.io account's
    link to this Bonkverse account, or None."""
    if account is None or bonk_player is None:
        return None
    return BonkAccountLink.objects.filter(user=account, bonk_player=bonk_player).first()


def slot_codes(link):
    """The link's 5 slot codes, or None if they aren't known yet."""
    codes = getattr(link, "slot_codes", None)
    return codes if isinstance(codes, list) and len(codes) == 5 else None


def skin_slots(base):
    """The Skins tab's "Skin slots" (owner, 2026-12-13): what's in each of
    the bonk.io account's avatar slots, the active one marked. Only the
    owner sees it unless they made it public. None when it isn't shown;
    {"slots": None} for the owner when they aren't known yet."""
    if not base["shown"].get("skin_slots"):
        return None
    link = slot_link(base["account"], base["bonk_player"])
    codes = slot_codes(link)
    if codes is None:
        return {"slots": None} if base["is_owner"] else None
    name = base["username"]
    beta = settings.BONKVERSE_BETA_EDITOR_URL
    beta = beta if beta.endswith(".html") else beta + "/"
    return {
        "slots": [
            {
                "number": n,
                "active": n == link.active_slot,
                "default": code == DEFAULT_SKIN_CODE,
                "image_url": (
                    f"{charts.profile_path(name)}slot/{n}.png?v={skin_version(code)}"
                    if isinstance(code, str)
                    else None
                ),
                "beta_url": (
                    f"{beta}?skin={quote(code, safe='')}"
                    if isinstance(code, str) and base["is_owner"]
                    else None
                ),
            }
            for n, code in enumerate(codes, start=1)
        ],
        "seen_at": link.slots_seen_at,
        "public": not base["is_owner"] or base["saved_skin_slots"],
    }


def skins(base, viewer, view, sort, page):
    account, shown = base["account"], base["shown"]
    views = [v for v, ok in (("created", shown["skins"]), ("favorites", shown["favorites"])) if ok]
    if not views:
        # Only the skin slots are shown.
        return {"views": [], "view": None, "slots": skin_slots(base)}
    view = view if view in views else views[0]
    sort = sort if sort in SKIN_SORTS else ("top" if view == "created" else "new")
    qs = (
        skins_created_by(account.username, sort)
        if view == "created"
        else favorites_of(account, sort)
    )
    page_obj = Paginator(qs, SKINS_PER_PAGE).get_page(page)
    decorate_skins_for_user(page_obj, viewer)
    # The owner manages their own skins here: Edit, Delete, Select
    # (skins/js/skin_owner.js); everyone else gets the visitor card.
    owner_tools = base["is_owner"] and view == "created"
    if owner_tools:
        with_edit_tags(page_obj)
    return {
        "owner_tools": owner_tools,
        "card_mode": "mine" if owner_tools else "search",
        "creator": creator_stats(account.username),
        "favorites_total": account.favorite_skins.count() if shown["favorites"] else None,
        "views": views,
        "view": view,
        "sort": sort,
        "sorts": [("top", "Most upvoted"), ("new", "Newest"), ("az", "A–Z")],
        "page_obj": page_obj,
        "elided_range": elided_page_range(page_obj),
        "base_qs": f"view={view}&sort={sort}",
        "slots": skin_slots(base),
    }


# ── Player directory (the "Players" page) ────────────────────────

DIRECTORY_PAGE_SIZE = 24
DIRECTORY_VIEWS = [
    ("all", "All players"),
    ("replays", "Most active"),
    ("flash", "Flash friends"),
]


def replay_lookup(names):
    """{lower name: {username, games, level}} for names with replays, cached
    per name set; {} (and error) when the replay site can't be reached."""
    names = sorted({n for n in names if n}, key=str.lower)
    return _cached(_cache_key("lookup", *names), lambda: lookup_players_configured(names))


def _accounts_named(names):
    """The folded names (core.bonk.fold) among `names` that have a Bonkverse
    account: test with `fold(name) in ...`."""
    wanted = {fold(n) for n in names}
    if not wanted:
        return set()
    return set(
        get_user_model()
        .objects.annotate(fname=folded("username"))
        .filter(fname__in=wanted)
        .values_list("fname", flat=True)
    )


def _card(name, *, stats, member, bonk_player=None, flash_friends=None, listed_by=None):
    """One player card. It links to the profile only when there is one
    (replays, a Bonkverse account, or a bonk.io account from friend lists)."""
    has_profile = bool(stats) or member or bonk_player is not None
    known_id = bonk_player.bonk_id if bonk_player and (bonk_player.bonk_id or 0) > 0 else None
    age = calculator.account_age(known_id) if known_id else None
    return {
        "username": name,
        "shown_name": shown_name(name),
        "initials": initials(name),
        "profile_url": charts.profile_path(name) if has_profile else None,
        "member": member,
        "level": calculator.sane_level((stats or {}).get("level")),
        "games": (stats or {}).get("games"),
        "bonk_id": known_id,
        # Copied in from replays (players/replay_sync.py): no DBID yet.
        "replay_only": bonk_player is not None and known_id is None,
        "friends": bonk_player.last_friend_count if bonk_player else None,
        "joined": age,
        "flash_friends": flash_friends,
        "listed_by": listed_by,
    }


def shown_name(name):
    """A name as shown on a card: spaces that would otherwise vanish (at the
    ends, two in a row, or a name of only spaces) are drawn as "␣"."""
    if name != name.strip() or "  " in name or not name.strip():
        return name.replace(" ", "\u2423")
    return name


def _exact_first(qs, name_field, text):
    """`qs` with `exact` = 0 for the name `text` (ignoring case and spaces at
    the end of the name), 1 for the rest. The search box is trimmed, and
    padded names ("ako" + 17 spaces) look unpadded wherever they're shown,
    so typing what you see still puts that account first."""
    qs = qs.annotate(exact_key=Lower(RTrim(name_field)))
    return qs.annotate(
        exact=Case(
            When(exact_key=text.lower(), then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    )


def _players_base(f):
    """BonkPlayers with `linked`, an exact name first when there is one."""
    qs = BonkPlayer.objects.filter(opted_out_at__isnull=True).annotate(
        linked=Exists(BonkAccountLink.objects.filter(bonk_player=OuterRef("pk"), active=True))
    )
    if f.text:
        qs = _exact_first(qs, "username", f.text)
        return qs.order_by("exact", "-linked", "-last_friend_count", "username")
    return qs.order_by("-linked", "-last_friend_count", "username")


def _flash_base(f):
    qs = FlashFriend.objects.select_related("bonk_player").annotate(listed_by=Count("friend_of"))
    if f.text:
        qs = _exact_first(qs, "name", f.text)
        return qs.order_by("exact", "-listed_by", "name")
    return qs.order_by("-listed_by", "name")


def _exact_replay_card(query, cards):
    """A card for the replay player named exactly `query` when no card has
    that name, so searching "." finds the player called "." first."""
    if not query or any(c["username"].lower() == query.lower() for c in cards):
        return None
    stats, _ = replay_lookup([query])
    row = (stats or {}).get(query.lower())
    if not row:
        return None
    name = row.get("username") or query
    return _card(name, stats=row, member=fold(name) in _accounts_named([name]))


def directory(get):
    """Context for players/directory.html (see _directory), with each card's
    skin avatar."""
    ctx = _directory(get)
    # Opted-out players (players/opt_out.py) never get a card. The Bonk
    # players query already leaves them out; replay and Flash cards are
    # matched by name.
    ctx["cards"] = [c for c in ctx["cards"] if not opt_out.is_opted_out(c["username"])]
    with_skin_avatars(ctx["cards"])
    return ctx


def _directory(get):
    """Context for players/directory.html: one search over Bonk players
    (synced from bonk.io friend lists), replay players and legacy flash
    friends, as cards that open player profiles. The advanced-search rule
    builder (players/search.py) narrows the Bonk players and flash friend
    views."""
    view = get.get("view")
    view = view if view in dict(DIRECTORY_VIEWS) else "all"
    page = get.get("page", 1)
    f = search.parse(get, view)
    query = f.text
    advanced = view != "replays"
    ctx = {
        "query": query,
        "view": view,
        "views": DIRECTORY_VIEWS,
        "cards": [],
        "page_obj": None,
        "replays_error": None,
        "advanced": advanced,
        "adv_active": f.active and advanced,
        "chips": f.chips() if advanced else [],
        "sort": f.sort,
        "base_qs": urlencode_qs(query, view, f.params() if advanced else None),
        "clear_qs": urlencode_qs(query, view),
    }
    if advanced:
        ctx.update(_builder(f, view))

    if view == "replays":
        if not query:
            ctx["needs_query"] = True
            return ctx
        found, error = _cached(
            _cache_key("search", query), lambda: search_players_configured(query)
        )
        ctx["replays_error"] = error
        rows = found or []
        names = [r["username"] for r in rows]
        bonk = bonk_players_named(names)
        members = _accounts_named(names)
        ctx["cards"] = [
            _card(
                r["username"],
                stats=r,
                member=fold(r["username"]) in members,
                bonk_player=bonk.get(fold(r["username"])),
            )
            for r in rows
        ]
        return ctx

    if view == "flash":
        qs = search.apply(_flash_base(f), f, "name", players=False)
        page_obj = Paginator(qs, DIRECTORY_PAGE_SIZE).get_page(page)
        names = [fr.bonk_player.username if fr.bonk_player else fr.name for fr in page_obj]
        stats, ctx["replays_error"] = replay_lookup(names)
        members = _accounts_named(names)
        ctx["cards"] = [
            _card(
                n,
                stats=(stats or {}).get(n.lower()),
                member=fold(n) in members,
                bonk_player=fr.bonk_player,
                listed_by=fr.listed_by,
            )
            for fr, n in zip(page_obj, names, strict=True)
        ]
        ctx.update(page_obj=page_obj, elided_range=elided_page_range(page_obj))
        return ctx

    qs = search.apply(_players_base(f), f, "username")
    page_obj = Paginator(qs, DIRECTORY_PAGE_SIZE).get_page(page)
    rows = list(page_obj)
    names = [p.username for p in rows]
    stats, ctx["replays_error"] = replay_lookup(names)
    links = account_links_for(rows)
    flash = flash_friend_counts(links.values())
    members = _accounts_named(names)
    ctx["cards"] = [
        _card(
            p.username,
            stats=(stats or {}).get(p.username.lower()),
            member=p.linked or fold(p.username) in members,
            bonk_player=p,
            flash_friends=flash.get(links.get(p.id)),
        )
        for p in rows
    ]
    if not f.rules and page_obj.number == 1:
        pinned = _exact_replay_card(query, ctx["cards"])
        if pinned:
            ctx["cards"].insert(0, pinned)
            ctx["pinned"] = True
    ctx.update(page_obj=page_obj, elided_range=elided_page_range(page_obj))
    return ctx


def _builder(f, view):
    """What the rule builder needs: the field schema for its script, the
    rows to draw now (one blank "Name contains" row when there are none),
    sorts and example links."""
    fields = search.schema(view, timezone.now().date())
    by_key = {spec["key"]: spec for spec in fields}
    rules = f.rules or [search.Rule("and", "name", "contains")]
    rows = []
    for i, rule in enumerate(rules):
        spec = by_key[rule.field]
        rows.append(
            {
                "i": i,
                "conn": rule.conn,
                "field": rule.field,
                "op": rule.op,
                "value": rule.value,
                "value2": rule.value2,
                "case": rule.case,
                "trim": rule.trim,
                "spec": spec,
            }
        )
    return {
        "builder_fields": fields,
        "builder_rows": rows,
        "builder_state": {
            "fields": fields,
            "rules": [
                {
                    "conn": r["conn"],
                    "field": r["field"],
                    "op": r["op"],
                    "value": r["value"],
                    "value2": r["value2"],
                    "case": r["case"],
                    "trim": r["trim"],
                }
                for r in rows
            ],
            "max": search.MAX_RULES,
        },
        "sorts": [(k, label) for k, label, lists in search.SORTS if view in lists],
        "examples": [
            (label, urlencode_qs(f.text, view, params))
            for label, params in search.example_links(view)
        ],
    }


def urlencode_qs(query, view, extra=None):
    params = {"view": view}
    if query:
        params["q"] = query
    params.update(extra or {})
    return urlencode(params)


# ── XP & Level calculator ────────────────────────────────────────

DISTRIBUTION_CACHE_SECONDS = 6 * 60 * 60


def level_distribution():
    """(data, error): players per highest level seen in replays."""
    key = _cache_key("levels-distribution")
    found = cache.get(key)
    if found is not None:
        return found, None
    result = level_distribution_configured()
    if result.error:
        return None, result.error
    data = {"levels": result.data["levels"], "players": result.data.get("players")}
    cache.set(key, data, DISTRIBUTION_CACHE_SECONDS)
    return data, None


def calculator_player(username, viewer):
    """(summary, error) for the calculator: level, XP when known, account
    age, level history and recent pace. Error is "not_found", "private"
    (the player hides their level) or "unavailable"."""
    username = (username or "")[:100]
    base = profile_base(username, viewer) if username else None
    if base is not None and base.get("opted_out"):
        return None, "not_found"
    if base is None or base["profile"] is None:
        error = (base or {}).get("replays_error") or PlayerError.NOT_FOUND
        return None, "unavailable" if error == PlayerError.UNAVAILABLE else "not_found"
    if not base["shown"]["level_history"]:
        return None, "private"
    player = base["bonk_player"]
    summary = calculator.player_summary(
        base["profile"],
        bonk_id=player.bonk_id if player else None,
        xp=player.xp if player else None,
    )
    skin_code = worn_skin_codes([base["username"]]).get(fold(base["username"]))
    summary["skin"] = skin_avatar_url(base["username"], skin_code) if skin_code else None
    return summary, None


def known_player_count() -> int:
    """How many bonk.io players Bonkverse knows of (friend lists and
    replays). Cached an hour: it's a count over a large table, shown on
    the home page."""
    count = cache.get("players:known_count")
    if count is None:
        count = BonkPlayer.objects.count()
        cache.set("players:known_count", count, 60 * 60)
    return count
