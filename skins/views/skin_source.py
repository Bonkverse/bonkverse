"""GET /api/skin-source/?q=<code or link>: what a pasted skin is.

The skin editor's Open box and paste (RFC-0005 2C) ask this before opening a
skin, so the editor knows its code and, for remix credit, whose skin it is.
Rules live in skins/skin_source.py; this view only replies.

Open to signed-out people too (the beta works signed out). A BonkLeagues link
can cost a render on the BL-skin-fetcher service, so the "upload" tier limits
it like the upload form.
"""

from django.http import HttpResponseNotAllowed, JsonResponse

from core.ratelimits import limit
from skins.skin_source import SourceError, resolve


@limit("upload", key="user_or_ip")
def skin_source(request):
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    try:
        source = resolve(request.GET.get("q", ""), site_hosts=[request.get_host().split(":")[0]])
    except SourceError as err:
        status = 404 if err.code == "not_found" else 502 if err.code == "fetch_failed" else 422
        return JsonResponse({"ok": False, "error": err.code, "message": err.message}, status=status)

    skin = source.skin
    return JsonResponse(
        {
            "ok": True,
            "kind": source.kind,
            "skin_code": source.skin_code,
            "skin": (
                {
                    "id": skin.id,
                    "name": skin.name,
                    "creator": skin.creator or "",
                    "page_url": request.build_absolute_uri(skin.get_absolute_url()),
                    "mine": skin.is_owned_by(request.user),
                }
                if skin
                else None
            ),
            "bonkleagues": source.bonkleagues,
            "damaged": source.damaged,
        }
    )
