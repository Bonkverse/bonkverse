"""Cloud drafts: skins people are working on in the skin editor, saved to
their account (RFC-0005 phase 2B; owner's decisions 2026-12-12).

Owns: what a draft may hold (`clean_data`, the editor's own format checked
field by field), the limits (MAX_DRAFTS per account, KEEP_VERSIONS per
draft), saving with conflict detection (`save`: a save made from an older
copy, from another tab or device, is refused unless forced), when a version
is kept, and which old versions are thinned (`versions_to_drop`).

Versions (owner, 2026-12-12, like a Google Docs version history):
- The editor asks for an "auto" version when someone pauses after a burst
  of edits. One within AUTO_MIN_GAP of the last auto version replaces it,
  so a burst is one version. A save also keeps one if the last was
  AUTO_VERSION_EVERY ago (someone who never pauses).
- Save (Ctrl+S), Publish and Restore always keep one.
- Thinning: everything from the last day is kept; then the newest per hour
  for a week; then the newest per day; at most KEEP_VERSIONS. Named versions
  and Publish versions are never thinned.
Used by: skins/views/drafts.py (the editor's JSON endpoints).
Does not own: who is signed in (the views), skin codes (core/bonk), or
publishing (views/publish.py).

Only a draft's owner can see or change it; the views answer 404 for anyone
else's, so ids don't reveal whether a draft exists.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from core.bonk import InvalidSkinCode, SkinCode
from core.bonk.skin_codes import MAX_LAYERS, MAX_SHAPE_ID
from skins.models import Skin, SkinDraft, SkinDraftVersion
from skins.skin_import import canonical_link

Reason = SkinDraftVersion.Reason

MAX_DRAFTS = 50
KEEP_VERSIONS = 100
AUTO_MIN_GAP = timedelta(minutes=2)
AUTO_VERSION_EVERY = timedelta(minutes=10)
MAX_LABEL_LENGTH = 60
MAX_LAYER_LABEL = 40
MAX_DATA_BYTES = 64 * 1024  # 128 shapes are about 20 KB
MAX_NAME_LENGTH = 100
DATA_VERSION = 1  # the editor's draft format (skin-editor src/beta/draft.js)

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_SHAPE_NUMBERS = ("x", "y", "angle", "scale")
_SHAPE_FLAGS = ("flipX", "flipY", "locked", "hidden")


class DraftError(ValueError):
    """A draft that can't be saved; `code` for the editor, the message for people."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Conflict(Exception):
    """The draft was saved elsewhere since the copy this save started from."""

    def __init__(self, draft: SkinDraft):
        super().__init__("draft changed elsewhere")
        self.draft = draft


def clean_name(raw) -> str:
    name = " ".join(str(raw or "").split())[:MAX_NAME_LENGTH]
    return name or "Untitled Skin"


def clean_data(raw: str) -> dict:
    """The editor's draft (a JSON string) checked and rebuilt field by field.

    Raises DraftError("bad_data") for anything that isn't a draft. Unknown
    keys are dropped, so nothing else is stored.
    """
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_DATA_BYTES:
        raise DraftError("bad_data", "That draft is too big to save.")
    try:
        data = json.loads(raw)
    except ValueError:
        raise DraftError("bad_data", "That isn't a skin editor draft.") from None
    if not isinstance(data, dict) or data.get("v") != DATA_VERSION:
        raise DraftError("bad_data", "That isn't a skin editor draft.")
    shapes = data.get("shapes")
    if not isinstance(shapes, list) or len(shapes) > MAX_LAYERS:
        raise DraftError("bad_data", f"A draft can have up to {MAX_LAYERS} shapes.")
    base = data.get("baseColor")
    if not isinstance(base, str) or not _HEX.match(base):
        raise DraftError("bad_data", "The base colour isn't a colour.")
    return {
        "v": DATA_VERSION,
        "name": clean_name(data.get("name")),
        "baseColor": base.lower(),
        "shapes": [_clean_shape(s) for s in shapes],
    }


def _clean_shape(s) -> dict:
    bad = DraftError("bad_data", "A shape in the draft isn't a shape.")
    if not isinstance(s, dict):
        raise bad
    shape_id = s.get("id")
    if type(shape_id) is not int or not 1 <= shape_id <= MAX_SHAPE_ID:
        raise bad
    out = {"id": shape_id}
    for key in _SHAPE_NUMBERS:
        v = s.get(key)
        if type(v) not in (int, float) or not math.isfinite(v):
            raise bad
        out[key] = v
    for key in _SHAPE_FLAGS:
        out[key] = s.get(key) is True
    color = s.get("color")
    if not isinstance(color, str) or not _HEX.match(color):
        raise bad
    out["color"] = color.lower()
    # A layer's own name ("left eye"), given in the editor (owner,
    # 2026-12-13; Karol #16). Kept with the draft, never in the skin code.
    label = " ".join(str(s.get("label") or "").split())[:MAX_LAYER_LABEL]
    if label:
        out["label"] = label
    return out


def clean_code(raw) -> str:
    """The code the draft would publish as ("" if none); must be a real skin."""
    code = str(raw or "").strip()
    if not code:
        return ""
    try:
        SkinCode(code).parse()
    except (InvalidSkinCode, ValueError):
        raise DraftError("bad_code", "That isn't a bonk.io skin code.") from None
    return code


def own_skin(user, skin_id) -> Skin | None:
    """The user's own published skin with this id, or None."""
    try:
        skin = Skin.objects.get(id=int(skin_id))
    except (TypeError, ValueError, Skin.DoesNotExist):
        return None
    return skin if skin.is_owned_by(user) else None


@dataclass(frozen=True)
class Saved:
    draft: SkinDraft
    version: SkinDraftVersion | None  # the version kept by this save, if any


def clean_origin(raw, user) -> dict | None:
    """Where a new draft started (RFC-0005 2C), checked: a JSON object with
    `skin` (a Bonkverse skin id) or `link` (a BonkLeagues link) plus its name
    and creator. A Bonkverse skin's name and creator are read from the skin,
    never from the request; the person's own skin isn't a remix (None).
    """
    if raw in (None, ""):
        return None
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        raise DraftError("bad_origin", "origin must be JSON.") from None
    if not isinstance(value, dict):
        raise DraftError("bad_origin", "origin must be an object.")
    if value.get("skin") is not None:
        try:
            skin = Skin.objects.get(id=int(value["skin"]))
        except (TypeError, ValueError, Skin.DoesNotExist):
            return None  # deleted since it was opened: no credit to give
        if skin.is_owned_by(user):
            return None
        return {"skin": skin.id, "name": skin.name[:100], "creator": (skin.creator or "")[:100]}
    link = canonical_link(value.get("link"))
    if link is None or len(link) > 500:
        raise DraftError("bad_origin", "origin needs a Bonkverse skin or a BonkLeagues link.")

    def text(key):
        v = value.get(key)
        return v.strip()[:100] if isinstance(v, str) else ""

    return {"link": link, "name": text("name"), "creator": text("creator")}


def create(
    user, *, data: dict, code: str, published: Skin | None = None, origin: dict | None = None
) -> SkinDraft:
    """A new draft; DraftError("draft_limit") past MAX_DRAFTS. `origin` comes
    from clean_origin."""
    with transaction.atomic():
        # Locks the account's drafts so two creates can't both pass the count.
        count = len(SkinDraft.objects.select_for_update().filter(user=user).values_list("id"))
        if count >= MAX_DRAFTS:
            raise DraftError(
                "draft_limit",
                f"You have {MAX_DRAFTS} drafts. Delete some on the start screen to save new ones.",
            )
        return SkinDraft.objects.create(
            user=user,
            name=data["name"],
            data=data,
            skin_code=code,
            published_skin=published,
            origin=origin,
        )


def save(
    draft_id: int,
    user,
    *,
    rev: int | None,
    data: dict,
    code: str,
    published: Skin | None,
    reason: str | None = None,
    force: bool = False,
) -> Saved:
    """Save over a draft. `rev` is the draft's rev the editor last saw: a
    different one means it was saved elsewhere since, and Conflict is raised
    (with the stored draft) unless `force`. `reason` "save", "publish" or
    "restore" keeps a version; "auto" keeps or refreshes one (see the module
    docstring); a plain save keeps one if the last was AUTO_VERSION_EVERY ago.

    Raises SkinDraft.DoesNotExist for a draft that isn't the user's.
    """
    with transaction.atomic():
        draft = SkinDraft.objects.select_for_update().get(id=draft_id, user=user)
        if not force and rev != draft.rev:
            raise Conflict(draft)
        draft.name, draft.data, draft.skin_code = data["name"], data, code
        draft.published_skin = published
        draft.rev += 1
        now = timezone.now()
        due = draft.last_version_at is None or now - draft.last_version_at >= AUTO_VERSION_EVERY
        version = None
        if reason in (Reason.SAVE, Reason.PUBLISH, Reason.RESTORE):
            version = _keep_version(draft, reason, now)
        elif reason == Reason.AUTO or due:
            version = _keep_auto_version(draft, now)
        if version is not None:
            draft.last_version_at = now
        draft.save()
    return Saved(draft=draft, version=version)


def _keep_auto_version(draft: SkinDraft, now) -> SkinDraftVersion:
    """A new auto version, or the last one refreshed if it's an unnamed auto
    version from under AUTO_MIN_GAP ago (one burst of edits, one version)."""
    latest = draft.versions.order_by("-number").first()
    if (
        latest
        and latest.reason == Reason.AUTO
        and not latest.label
        and now - latest.created_at < AUTO_MIN_GAP
    ):
        latest.name, latest.data, latest.skin_code = draft.name, draft.data, draft.skin_code
        latest.save(update_fields=["name", "data", "skin_code"])
        return latest
    return _keep_version(draft, Reason.AUTO, now)


def _keep_version(draft: SkinDraft, reason: str, now) -> SkinDraftVersion:
    latest = draft.versions.order_by("-number").first()
    version = SkinDraftVersion.objects.create(
        draft=draft,
        number=(latest.number + 1) if latest else 1,
        reason=reason,
        name=draft.name,
        data=draft.data,
        skin_code=draft.skin_code,
    )
    kept = draft.versions.values("id", "number", "created_at", "label", "reason")
    SkinDraftVersion.objects.filter(id__in=versions_to_drop(list(kept), now)).delete()
    return version


def versions_to_drop(versions: list[dict], now) -> list[int]:
    """Ids of versions thinning removes (see the module docstring).

    versions: dicts with id, number, created_at, label and reason.
    """
    newest_first = sorted(versions, key=lambda v: v["number"], reverse=True)
    keep, drop, seen = [], [], set()
    for i, v in enumerate(newest_first):
        age = now - v["created_at"]
        always = i == 0 or v["label"] or v["reason"] == Reason.PUBLISH
        if always or age < timedelta(days=1):
            keep.append(v)
            continue
        local = timezone.localtime(v["created_at"])
        bucket = local.strftime("%Y-%m-%d %H" if age < timedelta(days=7) else "%Y-%m-%d")
        if bucket in seen:
            drop.append(v["id"])
        else:
            seen.add(bucket)
            keep.append(v)
    # Past the cap, the oldest versions that aren't named or published go first.
    spare = [
        v
        for v in reversed(keep[1:])  # never the newest
        if not (v["label"] or v["reason"] == Reason.PUBLISH)
    ]
    extra = len(keep) - KEEP_VERSIONS
    drop += [v["id"] for v in spare[: max(0, extra)]]
    return drop


def name_version(draft_id: int, user, number: int, label) -> SkinDraftVersion:
    """Name (or with "" un-name) one of the user's versions; named ones are
    never thinned. Raises SkinDraftVersion.DoesNotExist if it isn't theirs."""
    version = SkinDraftVersion.objects.get(draft_id=draft_id, draft__user=user, number=number)
    version.label = " ".join(str(label or "").split())[:MAX_LABEL_LENGTH]
    version.save(update_fields=["label"])
    return version


def _same_code(a: str, b: str) -> bool:
    """Two codes for the same skin, however URL-encoded."""
    try:
        return SkinCode(a or "").decoded == SkinCode(b or "").decoded
    except (InvalidSkinCode, ValueError):
        return (a or "") == (b or "")


def unpublished_changes(draft: SkinDraft) -> bool:
    """Whether a draft linked to a published skin differs from it (its code
    or name), i.e. has edits that haven't been published yet.

    The Skins page shows a published draft under Published, and back under
    Drafts only while this is true (owner, 2026-12-13).
    """
    skin = draft.published_skin
    if skin is None:
        return False
    return draft.name != skin.name or not _same_code(draft.skin_code, skin.skin_code)


def summary(draft: SkinDraft) -> dict:
    """A draft for lists (no data): what the start screen and My skins show.

    `unpublished_changes` is only meaningful when `published` is set.
    """
    published = draft.published_skin
    return {
        "id": draft.id,
        "name": draft.name,
        "rev": draft.rev,
        "skin_code": draft.skin_code,
        "shapes": len(draft.data.get("shapes", [])),
        "updated_at": draft.updated_at.isoformat(),
        "published": {"id": published.id, "name": published.name} if published else None,
        "unpublished_changes": unpublished_changes(draft),
        "origin": draft.origin,
    }


def full(draft: SkinDraft) -> dict:
    return {**summary(draft), "data": draft.data}
