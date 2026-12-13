from urllib.parse import quote

from django.shortcuts import render, get_object_or_404

from core.bonk import WearStatus
from skins.wearing import describe_adjusted
from core.ratelimits import limit
from skins.models import Skin
from skins.selectors import vote_state
from django.conf import settings


REMIXES_SHOWN = 12


def wear_note_for(skin) -> dict | None:
    """The skin page's line about wearing it: {"kind": "no"|"adjusted",
    "text"}, or None when bonk.io wears it as made (or it isn't a skin)."""
    check = skin.wear_check
    if check is None:
        if skin.skin_code:
            return {"kind": "no", "text": "Can't be worn in bonk.io (its code is damaged)."}
        return None
    if check.status == WearStatus.TOO_MANY:
        return {
            "kind": "no",
            "text": f"Can't be worn in bonk.io (over 16 shapes: it has {check.layers}).",
        }
    if check.status == WearStatus.BROKEN:
        return {
            "kind": "no",
            "text": "Can't be worn in bonk.io (a shape has a value that isn't a number).",
        }
    if check.status == WearStatus.ADJUSTED:
        return {"kind": "adjusted", "text": "Can be worn, but " + describe_adjusted(check)}
    return None


@limit("browse")
def skin_detail(request, skin_id):
    # remix_of: a remix's credit links to its original without another query.
    skin = get_object_or_404(Skin.objects.select_related("remix_of"), id=skin_id)

    # The page's own address without any query string: what Copy link copies
    # and what link previews point at.
    page_url = request.build_absolute_uri(skin.get_absolute_url())
    editor_url = f"{settings.BONKVERSE_EDITOR_URL}?skin={skin.skin_code}"
    # The beta opens it from this page, so it knows whose skin it is (remix
    # credit, RFC-0005 2C): `from` is this skin's id.
    beta = settings.BONKVERSE_BETA_EDITOR_URL
    beta_url = (
        f"{beta}{'' if beta.endswith('.html') else '/'}?skin={quote(skin.skin_code, safe='%')}&from={skin.id}"
        if skin.skin_code
        else None
    )
    # What bonk.io does with it when worn (RFC-0005 2D, owner 2026-12-13).
    wear_note = wear_note_for(skin)
    # Remixes published from this skin in the editor, newest first.
    remixes = list(skin.remixes.order_by("-created_at")[: REMIXES_SHOWN + 1])
    png_path = f"{settings.MEDIA_URL}skins/{skin.id}.png"
    image_url = request.build_absolute_uri(png_path)

    # Descriptions and tags stay behind the scenes (search and moderation),
    # so link previews say the same thing the page does.
    name_and_creator = f"{skin.name} by {skin.creator}" if skin.creator else skin.name
    desc = f"{name_and_creator} on Bonkverse."[:200]

    og = {
        "title": f"{name_and_creator} · Bonkverse",
        "description": desc,
        "url": page_url,
        "image": image_url,
        "site_name": "Bonkverse",
    }

    share_url = page_url

    # ── Pre-compute favorite state + count in the view ────────────
    #
    # skin_detail.html previously called skin.favorited_by.all twice and
    # skin.favorited_by.count once — 3 separate queries for one page.
    # We do it here in 2 queries and pass the results as plain variables.

    fav_count = skin.favorited_by.count()  # 1 query: COUNT(*)
    is_favorited = False

    if request.user.is_authenticated:
        # .exists() → SELECT 1 LIMIT 1, not a full fetch
        is_favorited = skin.favorited_by.filter(pk=request.user.pk).exists()

    return render(
        request,
        "skins/skin_detail.html",
        {
            "skin": skin,
            "og": og,
            "editor_url": editor_url,
            "beta_url": beta_url,
            "wear_note": wear_note,
            "remixes": remixes[:REMIXES_SHOWN],
            "more_remixes": len(remixes) > REMIXES_SHOWN,
            "share_url": share_url,
            "fav_count": fav_count,
            "is_favorited": is_favorited,
            # The person's vote (one per group) and why they can't vote, if so.
            "vote": vote_state(request.user, skin),
        },
    )
