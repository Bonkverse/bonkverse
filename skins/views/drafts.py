"""The skin editor's cloud drafts (RFC-0005 phase 2B), as JSON.

    GET  /api/drafts/                          your drafts, newest first (no data)
    POST /api/drafts/                          a new draft: name, data, skin_code, published?
    GET  /api/drafts/<id>/                     one draft, with data
    POST /api/drafts/<id>/                     save: rev, data, skin_code, published?, reason?, force?
                                               (reason: auto, save, publish or restore)
    POST /api/drafts/<id>/delete/              delete it and its versions
    GET  /api/drafts/<id>/versions/            its versions (no data)
    GET  /api/drafts/<id>/versions/<number>/   one version, with data
    POST /api/drafts/<id>/versions/<number>/   name it: label ("" un-names it)

Signed in only (401 auth "bonkverse" otherwise, like Wear and Publish).
Someone else's draft is a 404. A save from an out-of-date copy is a 409
with the stored draft, so the editor can ask which to keep. The rules are in
skins/drafts.py.
"""

from django.http import HttpResponseNotAllowed, JsonResponse
from django.views.decorators.http import require_GET, require_POST

from core.auth_guards import api_login_required
from core.ratelimits import limit
from skins import drafts
from skins.models import SkinDraft, SkinDraftVersion

NOT_FOUND = {"ok": False, "error": "not_found", "message": "That draft isn't in your account."}


def _bad(err: drafts.DraftError, status=422):
    return JsonResponse({"ok": False, "error": err.code, "message": str(err)}, status=status)


def _read_body(request):
    """(data, code, published) from a create or save, or raises DraftError."""
    data = drafts.clean_data(request.POST.get("data", ""))
    if "name" in request.POST:
        data["name"] = drafts.clean_name(request.POST["name"])
    code = drafts.clean_code(request.POST.get("skin_code"))
    published = drafts.own_skin(request.user, request.POST.get("published"))
    return data, code, published


@api_login_required
@limit("drafts", key="user_or_ip")
def draft_list(request):
    if request.method == "GET":
        mine = SkinDraft.objects.filter(user=request.user).select_related("published_skin")
        return JsonResponse(
            {"ok": True, "drafts": [drafts.summary(d) for d in mine], "max": drafts.MAX_DRAFTS}
        )
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    try:
        data, code, published = _read_body(request)
        origin = drafts.clean_origin(request.POST.get("origin"), request.user)
        draft = drafts.create(
            request.user, data=data, code=code, published=published, origin=origin
        )
    except drafts.DraftError as err:
        return _bad(err, 409 if err.code == "draft_limit" else 422)
    return JsonResponse({"ok": True, "draft": drafts.summary(draft)}, status=201)


@api_login_required
@limit("drafts", key="user_or_ip")
def draft_detail(request, draft_id):
    if request.method == "GET":
        try:
            draft = SkinDraft.objects.select_related("published_skin").get(
                id=draft_id, user=request.user
            )
        except SkinDraft.DoesNotExist:
            return JsonResponse(NOT_FOUND, status=404)
        return JsonResponse({"ok": True, "draft": drafts.full(draft)})
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    try:
        data, code, published = _read_body(request)
        rev = int(request.POST["rev"]) if request.POST.get("rev") else None
        reason = request.POST.get("reason") or None
        if reason not in (None, *drafts.Reason.values):
            raise drafts.DraftError("bad_reason", "reason is auto, save, publish or restore.")
        saved = drafts.save(
            draft_id,
            request.user,
            rev=rev,
            data=data,
            code=code,
            published=published,
            reason=reason,
            force=request.POST.get("force") == "1",
        )
    except ValueError as err:
        if isinstance(err, drafts.DraftError):
            return _bad(err)
        return JsonResponse({"ok": False, "error": "bad_rev"}, status=422)
    except SkinDraft.DoesNotExist:
        return JsonResponse(NOT_FOUND, status=404)
    except drafts.Conflict as conflict:
        return JsonResponse(
            {
                "ok": False,
                "error": "conflict",
                "message": "This draft was changed in another tab or on another device.",
                "draft": drafts.full(conflict.draft),
            },
            status=409,
        )
    version = saved.version
    return JsonResponse(
        {
            "ok": True,
            "draft": drafts.summary(saved.draft),
            "version": {"number": version.number, "reason": version.reason} if version else None,
        }
    )


@require_POST
@api_login_required
@limit("drafts", key="user_or_ip")
def draft_delete(request, draft_id):
    deleted, _ = SkinDraft.objects.filter(id=draft_id, user=request.user).delete()
    if not deleted:
        return JsonResponse(NOT_FOUND, status=404)
    return JsonResponse({"ok": True})


@require_GET
@api_login_required
@limit("drafts", key="user_or_ip")
def draft_versions(request, draft_id):
    try:
        draft = SkinDraft.objects.get(id=draft_id, user=request.user)
    except SkinDraft.DoesNotExist:
        return JsonResponse(NOT_FOUND, status=404)
    versions = draft.versions.values("number", "reason", "label", "name", "skin_code", "created_at")
    return JsonResponse(
        {
            "ok": True,
            "versions": [{**v, "created_at": v["created_at"].isoformat()} for v in versions],
        }
    )


@api_login_required
@limit("drafts", key="user_or_ip")
def draft_version(request, draft_id, number):
    if request.method == "POST":
        try:
            named = drafts.name_version(draft_id, request.user, number, request.POST.get("label"))
        except SkinDraftVersion.DoesNotExist:
            return JsonResponse(NOT_FOUND, status=404)
        return JsonResponse({"ok": True, "version": {"number": named.number, "label": named.label}})
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET", "POST"])
    version = (
        SkinDraft.objects.filter(id=draft_id, user=request.user)
        .values_list(
            "versions__data",
            "versions__name",
            "versions__reason",
            "versions__label",
            "versions__created_at",
        )
        .filter(versions__number=number)
        .first()
    )
    if version is None:
        return JsonResponse(NOT_FOUND, status=404)
    data, name, reason, label, created_at = version
    return JsonResponse(
        {
            "ok": True,
            "version": {
                "number": number,
                "name": name,
                "reason": reason,
                "label": label,
                "created_at": created_at.isoformat(),
                "data": data,
            },
        }
    )
