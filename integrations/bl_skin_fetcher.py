"""BLSkinFetcher: the Railway service that reads a BonkLeagues link and renders the skin.

Owns: the request shape for `/api/getSkin?link=...&media=true`, the timeout,
decoding the rendered PNGs from base64, reading the skin's name and author as
BonkLeagues lists them, and turning every failure into a `FetchResult` with an
error instead of an exception.
Does not own: checking the SVG is safe, files on disk or database rows
(skins/skin_import.py does those).

Free of Django at import time; `fetch_skin()` reads the URL from settings.
"""

from __future__ import annotations

import base64
import binascii
import logging
from dataclasses import dataclass

import requests

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = (5.0, 30.0)  # (connect, read) seconds; rendering can be slow


@dataclass(frozen=True)
class FetchedSkin:
    skin_code: str
    svg: str
    png: bytes
    thumbnail: bytes
    # As BonkLeagues lists them ("'Name' by Author"); None when the listing has none.
    # The name is trimmed; the author is a bonk.io name, so its spaces are kept.
    name: str | None = None
    author: str | None = None


@dataclass(frozen=True)
class FetchResult:
    skin: FetchedSkin | None = None
    error: str | None = None  # short reason for logs, never shown to players as-is


def fetch(url: str, link: str, *, timeout=DEFAULT_TIMEOUT) -> FetchResult:
    """Fetch and render one BonkLeagues skin. Never raises for network or reply problems."""
    try:
        response = requests.get(url, params={"link": link, "media": "true"}, timeout=timeout)
    except requests.RequestException as exc:
        logger.warning("skin fetcher unreachable: %s", type(exc).__name__)
        return FetchResult(error="fetcher_unreachable")

    if response.status_code != 200:
        logger.warning("skin fetcher returned %s for %s", response.status_code, link)
        return FetchResult(error=f"fetcher_status_{response.status_code}")

    try:
        data = response.json()
    except ValueError:
        return FetchResult(error="fetcher_bad_json")

    media = data.get("media") or {}
    skin_code = data.get("skinCode")
    svg = media.get("svg")
    png_b64 = media.get("pngBase64")
    if not skin_code or not svg or not png_b64:
        return FetchResult(error="fetcher_missing_fields")

    try:
        png = base64.b64decode(png_b64, validate=True)
        thumb_b64 = media.get("thumbnailBase64")
        thumbnail = base64.b64decode(thumb_b64, validate=True) if thumb_b64 else png
    except (binascii.Error, ValueError):
        return FetchResult(error="fetcher_bad_media")

    return FetchResult(
        skin=FetchedSkin(
            skin_code=skin_code,
            svg=svg,
            png=png,
            thumbnail=thumbnail,
            name=_text_or_none(data.get("name")),
            author=_username_or_none(data.get("author")),
        )
    )


@dataclass(frozen=True)
class SkinInfo:
    """What a BonkLeagues link holds, without images (`media` off)."""

    skin_code: str
    name: str | None = None
    author: str | None = None


@dataclass(frozen=True)
class InfoResult:
    info: SkinInfo | None = None
    error: str | None = None


def fetch_info(url: str, link: str, *, timeout=DEFAULT_TIMEOUT) -> InfoResult:
    """A BonkLeagues skin's code, name and author, without asking the service
    to render it (the skin editor's Open box only needs these; rendering
    costs a call to the editor's render-bundle). Never raises."""
    try:
        response = requests.get(url, params={"link": link}, timeout=timeout)
    except requests.RequestException as exc:
        logger.warning("skin fetcher unreachable: %s", type(exc).__name__)
        return InfoResult(error="fetcher_unreachable")
    if response.status_code != 200:
        logger.warning("skin fetcher returned %s for %s", response.status_code, link)
        return InfoResult(error=f"fetcher_status_{response.status_code}")
    try:
        data = response.json()
    except ValueError:
        return InfoResult(error="fetcher_bad_json")
    skin_code = data.get("skinCode") if isinstance(data, dict) else None
    if not skin_code or not isinstance(skin_code, str):
        return InfoResult(error="fetcher_missing_fields")
    return InfoResult(
        info=SkinInfo(
            skin_code=skin_code,
            name=_text_or_none(data.get("name")),
            author=_username_or_none(data.get("author")),
        )
    )


def _text_or_none(value) -> str | None:
    """A trimmed string, or None for anything blank or not a string."""
    if not isinstance(value, str):
        return None
    return value.strip() or None


# What BonkLeagues lists as the author of a skin saved without one (seen in
# the fetcher's logs, 2026-12-12: "'Connecting Dots X' by Bonk Leagues Skin
# Editor"). It isn't a player: such a skin has no BonkLeagues author, so an
# upload credits the uploader (owner, 2026-12-13) and a remix credits no one.
NO_AUTHOR_PLACEHOLDERS = frozenset({"bonk leagues skin editor"})


def _username_or_none(value) -> str | None:
    """A bonk.io name exactly as given (spaces can be part of it), or None if
    blank or BonkLeagues' no-author placeholder."""
    if not isinstance(value, str) or not value.strip():
        return None
    if value.strip().lower() in NO_AUTHOR_PLACEHOLDERS:
        return None
    return value


def fetch_skin_info(link: str) -> InfoResult:
    """`fetch_info` against the configured service (settings.BLSKIN_FETCHER_URL)."""
    from django.conf import settings

    return fetch_info(settings.BLSKIN_FETCHER_URL, link)


def fetch_skin(link: str) -> FetchResult:
    """`fetch` against the configured service (settings.BLSKIN_FETCHER_URL)."""
    from django.conf import settings

    return fetch(settings.BLSKIN_FETCHER_URL, link)
