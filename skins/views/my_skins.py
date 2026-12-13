"""Your own skins: the owner's actions on their profile's Skins tab.

The tab itself is players/ (players/templates/players/skins.html); its owner
script (skins/static/js/skin_owner.js) calls these JSON endpoints. Each one
checks Skin.is_owned_by. /my-profile/ is kept as a redirect for old links
and the account menu.
"""

import json

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_GET
from django.views.decorators.http import require_POST

from core.auth_guards import api_login_required
from core.ratelimits import limit
from skins import drafts, editing
from skins.models import Skin, SkinDraft

MAX_BULK_DELETE = 100


def _not_yours():
    return JsonResponse({"ok": False, "error": "not_owner"}, status=403)


@login_required
@limit("browse")
def my_profile(request):
    """The old My profile page: your profile's Skins tab now."""
    return redirect("players:player_skins", request.user.username)


@require_POST
@api_login_required
@limit("write")
def edit_skin(request, skin_id):
    """Rename a skin and set its tags (POST name, tags as a JSON list)."""
    skin = get_object_or_404(Skin, id=skin_id)
    if not skin.is_owned_by(request.user):
        return _not_yours()
    try:
        tags = json.loads(request.POST.get("tags") or "[]")
        edited = editing.edit(skin.id, name=request.POST.get("name"), tags=tags)
    except json.JSONDecodeError:
        return JsonResponse(
            {"ok": False, "error": "bad_tags", "message": "Tags must be a list."}, status=400
        )
    except editing.EditError as error:
        return JsonResponse(
            {"ok": False, "error": "invalid_edit", "message": str(error)}, status=400
        )
    return JsonResponse({"ok": True, "data": {"name": edited.name, "tags": edited.tags}})


@require_POST
@api_login_required
@limit("write")
def delete_skin(request, skin_id):
    """Delete one skin you own. POST only: a visit to the URL never deletes."""
    skin = get_object_or_404(Skin, id=skin_id)
    if not skin.is_owned_by(request.user):
        return _not_yours()
    skin.delete()
    return JsonResponse({"ok": True, "data": {"deleted_ids": [skin_id]}})


@require_POST
@api_login_required
@limit("write")
def bulk_delete_skins(request):
    """Delete the selected skins (POST skin_ids, repeated). Only skins the
    requester owns are deleted, so a doctored list can't touch anyone else's."""
    try:
        ids = [int(i) for i in request.POST.getlist("skin_ids")]
    except ValueError:
        return JsonResponse({"ok": False, "error": "bad_ids"}, status=400)
    if not ids:
        return JsonResponse({"ok": False, "error": "nothing_selected"}, status=400)
    if len(ids) > MAX_BULK_DELETE:
        return JsonResponse({"ok": False, "error": "too_many"}, status=400)

    # made_by narrows the search in the database; is_owned_by decides, the
    # same check edit and delete make (made_by alone matches more loosely).
    candidates = Skin.objects.made_by(request.user.username).filter(id__in=ids)
    deleted_ids = [skin.id for skin in candidates if skin.is_owned_by(request.user)]
    candidates.filter(id__in=deleted_ids).delete()
    return JsonResponse({"ok": True, "data": {"deleted_ids": deleted_ids}})


MAX_LISTED = 500


@require_GET
@api_login_required
@limit("drafts", key="user_or_ip")
def my_skins_api(request):
    """Your published skins, newest first, for the skin editor's Skins page
    (RFC-0005 2B): what Publish made, with codes to draw thumbnails and open
    them in the editor. `draft_id` is the skin's draft in the editor, if it
    has one; `unpublished_changes`, whether that draft has edits not yet
    published."""
    skins = list(Skin.objects.made_by(request.user.username).order_by("-created_at")[:MAX_LISTED])
    # Each skin's draft in the editor (the newest, if several), so the Skins
    # page opens that draft, with its history, instead of a fresh copy.
    linked = {}
    for draft in (
        SkinDraft.objects.filter(user=request.user, published_skin__in=skins)
        .select_related("published_skin")
        .order_by("updated_at")
    ):
        linked[draft.published_skin_id] = draft
    return JsonResponse(
        {
            "ok": True,
            "skins": [
                {
                    "id": s.id,
                    "name": s.name,
                    "skin_code": s.skin_code or "",
                    "image_url": s.image_url or "",
                    "page_url": request.build_absolute_uri(
                        reverse("skins:skin_detail", kwargs={"skin_id": s.id})
                    ),
                    "upvotes": s.upvotes,
                    "created_at": s.created_at.isoformat(),
                    "updated_at": (s.updated_at or s.created_at).isoformat(),
                    "draft_id": linked[s.id].id if s.id in linked else None,
                    "unpublished_changes": (
                        drafts.unpublished_changes(linked[s.id]) if s.id in linked else False
                    ),
                }
                for s in skins
            ],
        }
    )
