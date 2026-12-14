"""The skin editor settings that follow an account between browsers
(RFC-0005 phase 3). For now, its recent colours: the beta editor keeps the
last colours someone used and offers them in the Colours panel.

The editor sends the whole list each time (newest first); it's cleaned here
and stored as given. Views: skins/views/editor_settings.py.
"""

import json
import re

from skins.models import EditorSettings

MAX_RECENT = 10
HEX = re.compile(r"^#[0-9a-f]{6}$")


class SettingsError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def clean_recent_colours(raw: str) -> list[str]:
    """A JSON list of "#rrggbb" strings, lower-cased, repeats dropped, the
    newest MAX_RECENT kept. Anything else is refused."""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        raise SettingsError("bad_colours", "recent_colours must be a JSON list.") from None
    if not isinstance(value, list):
        raise SettingsError("bad_colours", "recent_colours must be a JSON list.")
    colours = []
    for item in value:
        if not isinstance(item, str) or not HEX.match(item.lower()):
            raise SettingsError("bad_colours", "Each colour must look like #1a2b3c.")
        hex_ = item.lower()
        if hex_ not in colours:
            colours.append(hex_)
    return colours[:MAX_RECENT]


def for_user(user) -> EditorSettings:
    """This account's settings (unsaved defaults if it has none yet)."""
    found = EditorSettings.objects.filter(user=user).first()
    return found or EditorSettings(user=user)


def as_json(settings: EditorSettings) -> dict:
    return {"recent_colours": list(settings.recent_colours or [])}


def save_recent_colours(user, colours: list[str]) -> EditorSettings:
    settings, _ = EditorSettings.objects.update_or_create(
        user=user, defaults={"recent_colours": colours}
    )
    return settings
