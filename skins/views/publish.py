"""Publishing a skin from the Bonkverse skin editor (POST /api/publish-skin/).

Owns: the endpoint, its validation and its JSON reply, and publishing an
update over one of your own skins (RFC-0005 phase 2): the skin keeps its id,
page, votes and favourites, and its previous name and code are kept as a
SkinVersion (the newest SkinVersion.KEEP are kept).
Does not own: SVG safety rules (svg_sanitizer.py), what counts as a skin code
(core/bonk/skin_codes.py), tag rules (editing.py) or writing the files and
image rows (skin_media.py).
"""

import json
import logging
import re
import uuid

from django.db import transaction
from django.http import HttpResponseNotAllowed, JsonResponse
from django.urls import reverse
from django.utils import timezone

from core.bonk import InvalidSkinCode, SkinCode
from core.ratelimits import limit
from accounts.services import log_event
from integrations.cloudflare import purge_media_paths
from skins import editing
from skins.models import CreatorSource, Skin, SkinDraft, SkinVersion, SubmissionSource
from skins.skin_media import bundle_from_svg, save_render
from skins.submitters import Submission
from core.auth_guards import api_login_required
from skins.svg_sanitizer import (
    TOO_LARGE_MESSAGE,
    SVGTooLargeError,
    UnsafeSVGError,
    validate_svg_upload,
)

logger = logging.getLogger(__name__)

# Error replies are shown to the player as-is: plain sentences, never
# exception text (details go to the server log).
IMAGES_FAILED = "Couldn't make this skin's images. Try again later."
INVALID_CODE = "That isn't a bonk.io skin code. Publish from the skin editor."
NOT_YOURS = "You can only update your own skins. Publish it as a new skin instead."
GONE = "That skin isn't on Bonkverse any more. Publish it as a new skin instead."

# Validation
SKIN_NAME_PATTERN = re.compile(r"^[A-Za-z0-9 _]+$")


@api_login_required
@limit("upload")
def publish_skin(request):
    """
    Publish a skin from the Bonkverse skin editor.
    Expected POST (multipart/form-data): skin_name, skin_code, svg.
    Optional: tags (a JSON list of strings), update (the id of one of the
    signed-in account's skins, to publish over it instead of making a new one)
    and draft (the account's draft being published: a new skin gets the
    draft's remix credit, see remix_fields).
    `creator` is the authenticated user's username; a `creator` field is ignored.
    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"], "Invalid request method")

    skin_name = request.POST.get("skin_name", "").strip()
    skin_code = request.POST.get("skin_code", "").strip()
    # The signed-in account's bonk.io name, exactly as spelled: never trimmed
    # (spaces are part of real names), and never taken from the form.
    creator = request.user.username

    svg_file = request.FILES.get("svg")
    svg_text = request.POST.get("svg")

    if not skin_name or not skin_code:
        return JsonResponse({"error": "skin_name and skin_code are required"}, status=422)
    if not creator:
        return JsonResponse({"error": "could not determine creator"}, status=400)
    if not SKIN_NAME_PATTERN.match(skin_name):
        return JsonResponse(
            {"error": "Skin name can only contain letters, numbers, spaces, and underscores"},
            status=422,
        )
    if len(skin_name) > 1000:
        return JsonResponse({"error": "Skin name must be under 1000 characters"}, status=422)
    if not svg_file and not svg_text:
        return JsonResponse({"error": "SVG content is required"}, status=422)
    # Tags typed on the beta's Publish form (the current editor sends none).
    tags = None
    if "tags" in request.POST:
        try:
            tags = editing.clean_tags(json.loads(request.POST["tags"] or "[]"))
        except (ValueError, editing.EditError) as e:
            message = str(e) if isinstance(e, editing.EditError) else "Tags must be a list."
            return JsonResponse({"error": message}, status=422)

    # Publishing over one of your own skins.
    target = None
    if request.POST.get("update"):
        try:
            target = Skin.objects.get(id=int(request.POST["update"]))
        except (ValueError, Skin.DoesNotExist):
            return JsonResponse({"error": GONE}, status=404)
        if not target.is_owned_by(request.user):
            return JsonResponse({"error": NOT_YOURS}, status=403)

    # The code is stored and served as this skin's code (wear, editor,
    # re-render), so it must be a real skin: text or other data is refused.
    try:
        SkinCode(skin_code).parse()
    except InvalidSkinCode as e:
        logger.warning(
            "publish skin: rejected skin code from user %s: %s", request.user.pk, e.reason
        )
        return JsonResponse({"error": INVALID_CODE}, status=422)

    try:
        svg_content = svg_file.read() if svg_file else svg_text.encode("utf-8")
    except Exception:
        logger.warning("publish skin: could not read the SVG", exc_info=True)
        return JsonResponse({"error": "Couldn't read the SVG."}, status=400)

    # Reject active content (script, event handlers, javascript:/data: URIs,
    # foreignObject, ...) before anything is written to disk or the DB.
    try:
        validate_svg_upload(svg_content)
    except SVGTooLargeError:
        return JsonResponse({"error": TOO_LARGE_MESSAGE}, status=422)
    except UnsafeSVGError as e:
        return JsonResponse({"error": f"Unsafe SVG rejected: {e}"}, status=422)

    # The editor sends only the SVG; the PNG and thumbnail are drawn here.
    try:
        bundle = bundle_from_svg(svg_content)
    except Exception:
        logger.exception("publish skin: could not draw PNGs from the SVG")
        return JsonResponse({"error": IMAGES_FAILED}, status=500)

    if target is not None:
        return _update(request, target, name=skin_name, code=skin_code, tags=tags, bundle=bundle)

    skin = Skin.objects.create(
        name=skin_name,
        creator=creator,
        skin_code=skin_code,
        image_url="",
        uuid=uuid.uuid4(),
        **remix_fields(request),
        **Submission(
            source=SubmissionSource.EDITOR,
            creator_source=CreatorSource.SUBMITTER,
            user=request.user,
        ).skin_fields(),
    )
    if tags is not None:
        skin.labels = editing.labels_with_tags(skin.labels, tags)
        skin.save(update_fields=["labels"])
    try:
        save_render(skin, bundle)
    except OSError:
        logger.exception("publish skin %s: could not write media files", skin.id)
        skin.delete()
        return JsonResponse({"error": IMAGES_FAILED}, status=500)

    log_event(request.user, "skin_uploaded", skin=skin, source="editor")
    return _reply(request, skin, updated=False, status=201)


def remix_fields(request) -> dict:
    """Remix credit for a new skin (RFC-0005 2C, owner 2026-12-13): taken from
    the publishing account's own draft (`draft`), whose origin was set when
    it was made and can't be changed, so the credit can't be left off by the
    editor. Nothing for a draft that isn't a remix, or no draft."""
    try:
        draft = SkinDraft.objects.get(id=int(request.POST.get("draft") or 0), user=request.user)
    except (ValueError, SkinDraft.DoesNotExist):
        return {}
    origin = draft.origin or {}
    if origin.get("skin"):
        original = Skin.objects.filter(id=origin["skin"]).first()
        if original is not None and original.is_owned_by(request.user):
            return {}
        return {
            "remix_of": original,
            "remix_of_name": (original.name if original else origin.get("name", ""))[:1000],
            "remix_of_creator": ((original.creator if original else origin.get("creator")) or "")[
                :1000
            ],
        }
    if origin.get("link"):
        return {
            "remix_of_name": origin.get("name", "")[:1000],
            "remix_of_creator": origin.get("creator", "")[:1000],
            "remix_of_link": origin["link"][:500],
        }
    return {}


def _update(request, skin, *, name, code, tags, bundle):
    """Publish over `skin` (its owner's check is done): keep its previous name
    and code as a version, then replace them and its images."""
    with transaction.atomic():
        skin = Skin.objects.select_for_update().get(id=skin.id)
        latest = skin.versions.order_by("-number").first()
        SkinVersion.objects.create(
            skin=skin,
            number=(latest.number + 1) if latest else 1,
            name=skin.name,
            skin_code=skin.skin_code or "",
            # When the replaced version went live: its last update, else the skin's creation.
            created_at=skin.updated_at or skin.created_at,
        )
        stale = skin.versions.order_by("-number")[SkinVersion.KEEP :].values_list("id", flat=True)
        SkinVersion.objects.filter(id__in=list(stale)).delete()

        skin.name, skin.skin_code = name, code
        fields = ["name", "skin_code", "updated_at"]
        skin.updated_at = timezone.now()
        if tags is not None:
            skin.labels = editing.labels_with_tags(skin.labels, tags)
            fields.append("labels")
        skin.save(update_fields=fields)
        # Inside the transaction: if the files can't be written, the name and
        # code roll back and the old images stay.
        try:
            paths = save_render(skin, bundle)
        except OSError:
            logger.exception("publish update %s: could not write media files", skin.id)
            transaction.set_rollback(True)
            return JsonResponse({"error": IMAGES_FAILED}, status=500)

    # Drop Cloudflare's cached copies so the new images show straight away.
    purge_media_paths([f"/media/{rel_path}" for rel_path in paths.values()])
    log_event(request.user, "skin_updated", skin=skin, source="editor")
    return _reply(request, skin, updated=True, status=200)


def _reply(request, skin, *, updated, status):
    share_url = request.build_absolute_uri(
        reverse("skins:share_skin", kwargs={"skin_id": skin.id, "uuid": skin.uuid})
    )
    page_url = request.build_absolute_uri(reverse("skins:skin_detail", kwargs={"skin_id": skin.id}))
    return JsonResponse(
        {
            "success": True,
            "updated": updated,
            "skin": {
                "id": skin.id,
                "uuid": str(skin.uuid),
                "name": skin.name,
                "creator": skin.creator,
                "image_url": skin.image_url,
                "share_url": share_url,
                "page_url": page_url,
                "remix_of": (
                    {"name": skin.remix_of_name, "creator": skin.remix_of_creator}
                    if skin.remix_of_name or skin.remix_of_link
                    else None
                ),
            },
        },
        status=status,
    )
