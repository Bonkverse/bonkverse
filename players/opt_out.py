"""Players who asked not to have a profile on Bonkverse.

A request comes in (Discord, email, the privacy policy's "request deletion"
line) and staff opt the player out: the admin action on BonkPlayer, or
`python manage.py opt_out_player NAME`. Check that the person asking owns
the account first (it's linked to an account they're signed in to, or they
prove it another way): anyone can type a name.

What opting out does:
- Their profile, every tab of it, shows as unavailable (selectors.profile_base),
  except to the owner when they have a Bonkverse account.
- They're left out of player search, other players' friend lists and
  Friends cards, and the public API (shown as private).
- Their worn skin is cleared and no longer recorded or shown as an avatar.
- Their stored friendship edges and friend-count history are deleted, and
  friend syncs stop adding new ones.

What it doesn't touch: replays. Those are public bonk.io games kept by the
replay archive; the player's name still appears in them and in other
players' People lists (which come from replays).

The flag lives on BonkPlayer (`opted_out_at`), so it follows the bonk.io
account through name changes. Lookups by name use the player's current name.
"""

from __future__ import annotations

from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.bonk import fold

from .models import BonkPlayer, FriendCountHistory, Friendship

CACHE_KEY = "players:opted_out:v1"
CACHE_SECONDS = 10 * 60


def _load():
    rows = BonkPlayer.objects.filter(opted_out_at__isnull=False).values_list("id", "username")
    ids = frozenset(pk for pk, _ in rows)
    names = frozenset(fold(name) for _, name in rows)
    return ids, names


def _cached():
    """(BonkPlayer ids, folded names) of every opted-out player. A short
    list, read on every profile and friend list, so it's cached; opt_out
    and opt_in clear it."""
    found = cache.get(CACHE_KEY)
    if found is None:
        found = _load()
        cache.set(CACHE_KEY, found, CACHE_SECONDS)
    return found


def opted_out_ids() -> frozenset[int]:
    return _cached()[0]


def opted_out_names() -> frozenset[str]:
    """Folded (core.bonk.fold) names: test with `fold(name) in ...`."""
    return _cached()[1]


def is_opted_out(name) -> bool:
    return bool(name) and fold(name) in opted_out_names()


def forget_cache():
    cache.delete(CACHE_KEY)


@transaction.atomic
def opt_out(player: BonkPlayer) -> dict:
    """Opt `player` out and delete the data Bonkverse built about them.

    Returns:
        How many friendship edges and friend-count history rows were deleted.
    """
    edges, _ = Friendship.objects.filter(Q(player_low=player) | Q(player_high=player)).delete()
    history, _ = FriendCountHistory.objects.filter(player=player).delete()
    BonkPlayer.objects.filter(pk=player.pk).update(
        opted_out_at=player.opted_out_at or timezone.now(),
        worn_skin_code=None,
        worn_skin_seen_at=None,
        worn_skin_source="",
        last_friend_count=0,
    )
    player.refresh_from_db()
    transaction.on_commit(forget_cache)
    return {"friendships": edges, "friend_count_history": history}


def opt_in(player: BonkPlayer) -> None:
    """Undo opt_out. Deleted data isn't restored; syncs rebuild it."""
    BonkPlayer.objects.filter(pk=player.pk).update(opted_out_at=None)
    player.refresh_from_db()
    forget_cache()


def find_or_create(name: str) -> BonkPlayer:
    """The BonkPlayer for `name` (exact name, capitalization aside), or a new
    DBID-less row for a name only seen in replays, so it can carry the flag.
    The newest-seen row when several share the name."""
    matches = [
        p
        for p in BonkPlayer.objects.filter(username__iexact=name).order_by("-last_seen")
        if fold(p.username) == fold(name)
    ]
    if matches:
        return matches[0]
    return BonkPlayer.objects.create(username=name)


def players_named(name: str) -> list[BonkPlayer]:
    """Every BonkPlayer row with this exact name (capitalization aside):
    replay copies can share a registered player's name."""
    return [
        p
        for p in BonkPlayer.objects.filter(username__iexact=name)
        if fold(p.username) == fold(name)
    ]
