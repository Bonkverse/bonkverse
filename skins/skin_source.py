"""What a pasted skin code or link is (the skin editor's Open box, RFC-0005 2C).

Owns: telling apart a raw skin code, a skin editor link (`?skin=`), a
Bonkverse skin page link and a BonkLeagues link; finding the Bonkverse skin
behind any of them (a raw code counts when it exactly matches a published
skin's code, owner 2026-12-13); and for a BonkLeagues link, checking whether
Bonkverse already has it before asking the BL-skin-fetcher service (without
images: only the code, name and author are needed).
Does not own: fetching from BonkLeagues (integrations/bl_skin_fetcher.py,
through skin_import.fetch_info_cached), what counts as a valid code
(core/bonk/skin_codes.py), or the HTTP reply (skins/views/skin_source.py).

A BonkLeagues skin that isn't on Bonkverse is only read, never added: the
owner chose that it opens in the editor with text credit (2026-12-13).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlparse

from core.bonk import InvalidSkinCode, SkinCode
from skins.models import Skin
from skins.skin_import import canonical_link, existing_skin, fetch_info_cached

# Longest text the Open box accepts (a 128-layer code URL-encoded is ~6 KB).
MAX_INPUT = 13000

# Bonkverse's own skin page paths.
_DETAIL_PATH = re.compile(r"^/skins/detail/(\d+)/?$")
_SHARE_PATH = re.compile(r"^/skins/share/(\d+)/[0-9a-fA-F-]{36}/?$")
BONKVERSE_HOSTS = {"bonkverse.io", "www.bonkverse.io"}
_SKIN_PARAM = re.compile(r"(?:^|&)skin=([^&]+)")


class SourceError(Exception):
    """Why a pasted text can't be opened; `message` is shown to the person."""

    def __init__(self, code: str, message: str):
        super().__init__(code)
        self.code = code
        self.message = message


NOT_A_SKIN = SourceError(
    "not_a_skin",
    "That isn't a skin code or a skin link. Paste a code, an editor link, "
    "a Bonkverse skin page or a BonkLeagues link.",
)
NO_SUCH_SKIN = SourceError("not_found", "That skin isn't on Bonkverse any more.")
BONKLEAGUES_DOWN = SourceError(
    "fetch_failed",
    "Couldn't get that skin from BonkLeagues right now. Check the link opens "
    "on BonkLeagues, then try again in a minute.",
)


@dataclass(frozen=True)
class Source:
    kind: str  # "code" | "editor_link" | "bonkverse" | "bonkleagues"
    skin_code: str  # decoded (plain base64)
    skin: Skin | None = None  # the Bonkverse skin it is, if any
    # A BonkLeagues skin that isn't on Bonkverse: who it's credited to there.
    bonkleagues: dict | None = None  # {"link", "name", "creator"}
    # A Bonkverse skin whose stored code can't be read (WearStatus.DAMAGED):
    # skin_code is the stored code as it is, for an editor to open as best
    # it can; its name and creator still come along for the credit.
    damaged: bool = False


def resolve(text: str, *, site_hosts=()) -> Source:
    """What `text` is. Raises SourceError."""
    text = (text or "").strip()
    if not text or len(text) > MAX_INPUT:
        raise NOT_A_SKIN

    if text.lower().startswith(("http://", "https://")):
        return _from_link(text, site_hosts)
    # A code pasted without its link still counts (and URL-encoded codes too).
    code = _code(text)
    return Source(kind="code", skin_code=code, skin=find_by_code(code))


def _from_link(text: str, site_hosts) -> Source:
    url = urlparse(text)
    host = (url.hostname or "").lower()

    # BonkLeagues: Bonkverse's copy if it has one, else the fetcher.
    if canonical_link(text):
        skin = existing_skin(text)
        if skin is not None:
            if not skin.skin_code:
                raise NOT_A_SKIN
            return Source(kind="bonkleagues", skin_code=_code(skin.skin_code), skin=skin)
        fetched = fetch_info_cached(canonical_link(text))
        if fetched.error or not fetched.info:
            raise BONKLEAGUES_DOWN
        code = _code(fetched.info.skin_code)
        return Source(
            kind="bonkleagues",
            skin_code=code,
            skin=find_by_code(code),
            bonkleagues={
                "link": canonical_link(text),
                "name": (fetched.info.name or "")[:100],
                # No author (or BonkLeagues' placeholder, see bl_skin_fetcher): no credit.
                "creator": (fetched.info.author or "")[:100],
            },
        )

    # A Bonkverse skin page (or its share link).
    if host in BONKVERSE_HOSTS or host in {h.lower() for h in site_hosts}:
        page = _DETAIL_PATH.match(url.path) or _SHARE_PATH.match(url.path)
        if page:
            skin = Skin.objects.filter(id=int(page.group(1))).first()
            if skin is None:
                raise NO_SUCH_SKIN
            if not skin.skin_code:
                raise NOT_A_SKIN
            try:
                return Source(kind="bonkverse", skin_code=_code(skin.skin_code), skin=skin)
            except SourceError:
                return Source(
                    kind="bonkverse", skin_code=_stored(skin.skin_code), skin=skin, damaged=True
                )

    # A skin editor link, from either editor (or any link carrying ?skin=).
    # Read by hand: a query parser turns an unencoded "+" (base64) into a space.
    value = _SKIN_PARAM.search(url.query)
    if value:
        code = _code(value.group(1))
        return Source(kind="editor_link", skin_code=code, skin=find_by_code(code))
    raise NOT_A_SKIN


def _stored(raw: str) -> str:
    """A stored code with its URL-encoding undone (it may be encoded more than
    once), without checking it's a skin."""
    code = raw.strip()
    for _ in range(3):
        if "%" not in code:
            break
        code = unquote(code)
    return code


def _code(raw: str) -> str:
    """The plain (decoded) code, or SourceError if it isn't a real skin."""
    try:
        code = SkinCode(raw.strip())
        code.parse()
        return code.decoded
    except (InvalidSkinCode, ValueError):
        raise NOT_A_SKIN from None


def spellings(code: str) -> list[str]:
    """How a decoded code may be stored: plain, or URL-encoded up to 3 times
    (imports stored some codes encoded more than once)."""
    out = [code]
    for _ in range(3):
        out.append(quote(out[-1], safe=""))
    return out


def find_by_code(code: str) -> Skin | None:
    """The published skin with exactly this code, oldest first (the original)."""
    return Skin.objects.filter(skin_code__in=spellings(code)).order_by("id").first()
