"""The skin editor's account settings (RFC-0005 phase 3), as JSON.

    GET  /api/editor-settings/   {"ok": true, "recent_colours": [...]}
    POST /api/editor-settings/   recent_colours: a JSON list of "#rrggbb",
                                 newest first (the whole list; up to 10 kept)

Signed in only (401 auth "bonkverse" otherwise). Rules: skins/editor_settings.py.
"""

from django.http import HttpResponseNotAllowed, JsonResponse

from core.auth_guards import api_login_required
from core.ratelimits import limit
from skins import editor_settings


@api_login_required
@limit("drafts", key="user_or_ip")
def editor_settings_api(request):
    if request.method == "GET":
        mine = editor_settings.for_user(request.user)
        return JsonResponse({"ok": True, **editor_settings.as_json(mine)})
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    if "recent_colours" not in request.POST:
        return JsonResponse(
            {"ok": False, "error": "nothing_to_save", "message": "Send recent_colours."},
            status=422,
        )
    try:
        colours = editor_settings.clean_recent_colours(request.POST["recent_colours"])
    except editor_settings.SettingsError as err:
        return JsonResponse({"ok": False, "error": err.code, "message": str(err)}, status=422)
    saved = editor_settings.save_recent_colours(request.user, colours)
    return JsonResponse({"ok": True, **editor_settings.as_json(saved)})
