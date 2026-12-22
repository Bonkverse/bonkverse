"""Fail-closed sanitizer for user-uploaded SVG skins.

Policy: an upload is REJECTED (not silently rewritten) if it contains
<script> in any form, or any other active-content vector (event handlers,
javascript:/data: URIs, foreignObject, animation of href, CSS injection,
DOCTYPE/entities, stylesheet PIs). CSS url() is allowed only for local
fragments (#id) — any external url() is an outbound request to an
attacker-controlled server (tracking/exfil). <use> may only reference
local fragments, never an external document. Plain shapes and <image>
references (https or raster data: URIs) are allowed. <a> may only link to a
local fragment.

References (<use href>, url(#id)) repeat what they point at, so a small file
can ask the renderer for a huge number of shapes. The number of elements they
add is capped, reference loops are refused, and so are what would repeat
without showing up in that count: <marker> (on every point of a path),
<pattern> (on every shape that inherits the fill), inherited masks and clips,
and <style> rules that apply anything but a gradient (CSS can put one
reference on every element).

The document must be an SVG: its root is <svg> in the SVG namespace, and no
element may be in the XHTML or MathML namespace. A file served as
image/svg+xml whose root is XHTML is rendered by browsers as an HTML page, and
HTML has script vectors this list doesn't cover (<form action="javascript:">).
/media/ also serves files with a sandbox CSP (skins/views/media.py), so a
file that got past these rules still couldn't run script there.
"""

import re
import xml.etree.ElementTree as ET

MAX_SVG_BYTES = 2_000_000
# Elements that references may add to what is written in the file.
MAX_REFERENCED_ELEMENTS = 10_000

# Shown to people whose skin is over MAX_SVG_BYTES.
TOO_LARGE_MESSAGE = (
    "This skin is too detailed to upload: its image is over the 2 MB limit. "
    "Try fewer or simpler layers."
)

# Elements that can execute or smuggle script. <image> is intentionally
# NOT here — raster image references are fine.
BLOCKED_ELEMENTS = {
    "script",
    "foreignobject",
    "animate",
    "set",
    "handler",
    "listener",
    "iframe",
    "embed",
    "object",
    "applet",
    "frame",
    "frameset",
    "base",
    "meta",
    "link",
    "marker",
    "pattern",
}

SVG_NS = "http://www.w3.org/2000/svg"
# Namespaces whose elements browsers render as HTML/MathML inside an XML
# document: never part of a skin.
BLOCKED_NAMESPACES = {"http://www.w3.org/1999/xhtml", "http://www.w3.org/1998/Math/MathML"}

# Attributes whose value is a URI and must be scheme-checked. action and
# formaction submit a form to a javascript: URL on click.
URI_ATTRS = {"href", "src", "action", "formaction"}

# data: URIs allowed only for raster images on <image> (never image/svg+xml).
RASTER_DATA_RE = re.compile(r"^data:image/(png|jpe?g|gif|webp|bmp|avif);")

# Raw-text checks, applied before parsing (defense in depth; also catches
# <script> hidden in comments/CDATA, which the parser would not see).
RAW_BLOCKED_RES = [
    re.compile(r"<\s*script\b", re.IGNORECASE),  # any <script ...>
    re.compile(r"<!\s*(doctype|entity)\b", re.IGNORECASE),  # XXE / billion laughs
    re.compile(r"<\?\s*xml-stylesheet\b", re.IGNORECASE),  # PI CSS injection
]

CSS_BLOCKED_TOKENS = (
    "javascript:",
    "vbscript:",
    "expression(",
    "@import",
    "-moz-binding",
    "behavior:",
    # image-set() takes quoted URLs, not url(), so the url() check misses it.
    "image-set(",
)

# CSS escapes: "\\75 rl(" is "url(", "\\@import" is "@import".
CSS_ESCAPE_RE = re.compile(r"\\([0-9a-fA-F]{1,6})[ \t\n\r\f]?|\\(.)", re.DOTALL)

# Every url( in CSS must be a complete url(#id), quoted or not; anything else
# can be a request to an external server (browsers also close an unfinished
# url( at the end of the CSS). Checked on the obfuscation-stripped string, so
# 'u r l ( "https://..." )' is caught too.
CSS_LOCAL_URL_RE = re.compile(r"""url\((["']?)#([^)"']*)\1\)""")
# A mask or clip taken from the parent repeats on every child that asks.
INHERITED_EFFECT_RE = re.compile(r"(mask|clip-path|filter):inherit")
CSS_COMMENT_RE = re.compile(r"/\*.*?(\*/|\Z)", re.DOTALL)

# What <use> may point at: a plain id, so it can be followed here exactly as
# the renderer follows it.
USE_TARGET_RE = re.compile(r"#[A-Za-z0-9_.:-]+")


class UnsafeSVGError(ValueError):
    """Raised when an uploaded SVG fails validation."""


class SVGTooLargeError(UnsafeSVGError):
    """Raised when an SVG is over MAX_SVG_BYTES.

    Not a safety problem: a legitimate skin can render this large, so callers
    show the person a size message instead of calling the skin unsafe.
    """


def _localname(name):
    # ElementTree namespaces look like '{http://...}href'.
    return name.rsplit("}", 1)[-1].lower() if isinstance(name, str) else ""


def _strip_obfuscation(value):
    # Browsers ignore control chars/whitespace inside URLs and CSS, so
    # 'java\tscript:' must be treated as 'javascript:'.
    return re.sub(r"[\x00-\x20]", "", value or "").lower()


def _uri_is_safe(value, allow_raster_data):
    cleaned = _strip_obfuscation(value)
    if not cleaned:
        return True
    scheme = cleaned.split(":", 1)[0] if ":" in cleaned else ""
    if scheme in ("http", "https"):
        return True
    if scheme == "data":
        return allow_raster_data and bool(RASTER_DATA_RE.match(cleaned))
    if scheme == "":
        return cleaned.startswith("#")  # local fragment only
    return False


def _decode_css_escapes(css):
    def char(m):
        if m.group(1):
            code = int(m.group(1), 16)
            return chr(code) if 0 < code <= 0x10FFFF else "\ufffd"
        return m.group(2)

    return CSS_ESCAPE_RE.sub(char, css)


def _namespace(name):
    return name[1:].split("}", 1)[0] if isinstance(name, str) and name.startswith("{") else ""


def _css_is_safe(css):
    decoded = _decode_css_escapes(css or "")
    # With and without comments: neither reading may hide anything.
    for text in (decoded, CSS_COMMENT_RE.sub("", decoded)):
        norm = _strip_obfuscation(text)
        if any(tok in norm for tok in CSS_BLOCKED_TOKENS):
            return False
        if norm.count("url(") != len(CSS_LOCAL_URL_RE.findall(norm)):
            return False
    return True


def _url_targets(value):
    """The ids named by url(#id) in an attribute or a <style> element."""
    norm = re.sub(r"[\x00-\x20]", "", _decode_css_escapes(value))
    return [m[1] for m in re.findall(r"""url\((["']?)#([^)"']*)\1\)""", norm, re.IGNORECASE)]


def _target(ids, target):
    """The element with this id, as a list; [] if there is none."""
    found = ids.get(target, [])
    if len(found) > 1:
        raise UnsafeSVGError("an id that is referenced appears more than once")
    return found


def _references(el, ids):
    """The elements `el` pulls in through href="#id" or url(#id)."""
    found = []
    for attr, value in el.attrib.items():
        name = _localname(attr)
        if name == "href":
            # A link isn't drawn.
            if _localname(el.tag) != "a" and value.strip().startswith("#"):
                found += _target(ids, value.strip()[1:])
        else:
            for target in _url_targets(value):
                found += _target(ids, target)
    return found


def _check_expansion(root):
    """Refuse reference loops and files whose references repeat too much.

    Iterative: a file may nest deeper than Python can recurse.
    """
    elements = list(root.iter())
    ids = {}
    for el in elements:
        if el.get("id"):
            ids.setdefault(el.get("id"), []).append(el)

    limit = len(elements) + MAX_REFERENCED_ELEMENTS
    size = {}  # element -> how many elements drawing it takes
    open_ = set()  # on the current path: meeting one again is a loop
    stack = [root]
    while stack:
        el = stack[-1]
        if el in size:
            stack.pop()
            continue
        parts = [*el, *_references(el, ids)]
        if el not in open_:
            open_.add(el)
            for part in parts:
                if part in open_:
                    raise UnsafeSVGError("SVG references form a loop")
                if part not in size:
                    stack.append(part)
            continue
        stack.pop()
        open_.discard(el)
        size[el] = min(1 + sum(size[part] for part in parts), limit + 1)

    if size[root] > limit:
        raise UnsafeSVGError("SVG repeats too many shapes through references")


def validate_svg_upload(content):
    """Raise UnsafeSVGError if `content` (bytes/str) is not a safe SVG.

    Returns the original bytes unchanged when the upload is accepted.
    """
    if isinstance(content, str):
        content = content.encode("utf-8")
    if not content:
        raise UnsafeSVGError("empty SVG")
    if len(content) > MAX_SVG_BYTES:
        raise SVGTooLargeError(f"SVG exceeds {MAX_SVG_BYTES} bytes")

    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        raise UnsafeSVGError("SVG must be valid UTF-8") from None

    for rx in RAW_BLOCKED_RES:
        if rx.search(text):
            raise UnsafeSVGError(
                "SVG contains a blocked construct (<script>, DOCTYPE/ENTITY, or xml-stylesheet)"
            )

    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise UnsafeSVGError(f"malformed XML: {e}") from e

    if root.tag != f"{{{SVG_NS}}}svg":
        raise UnsafeSVGError("the root element must be <svg> in the SVG namespace")

    for el in root.iter():
        tag = _localname(el.tag)
        if _namespace(el.tag) in BLOCKED_NAMESPACES:
            raise UnsafeSVGError(f"HTML/MathML element <{tag}> is not allowed in a skin")
        if tag in BLOCKED_ELEMENTS:
            raise UnsafeSVGError(f"blocked element <{tag}>")

        allow_raster_data = tag == "image"
        for attr, value in el.attrib.items():
            name = _localname(attr)
            if name.startswith("on"):
                raise UnsafeSVGError(f"event handler attribute '{name}' on <{tag}>")
            if name in URI_ATTRS:
                # <use> pulls in another document; only same-document
                # fragments are safe, anything else can carry script.
                if tag == "use" and not USE_TARGET_RE.fullmatch(value.strip()):
                    raise UnsafeSVGError(f"external <use> reference in '{name}' on <use>")
                # A skin is a picture: it doesn't link to other sites.
                if tag == "a" and not _strip_obfuscation(value).startswith("#"):
                    raise UnsafeSVGError(f"external link in '{name}' on <a>")
                if not _uri_is_safe(value, allow_raster_data):
                    raise UnsafeSVGError(f"unsafe URI in '{name}' on <{tag}>")
            if name == "style" and not _css_is_safe(value):
                raise UnsafeSVGError(f"unsafe CSS in style attribute on <{tag}>")
            effect = f"{name}:{value}" if name != "style" else value
            if INHERITED_EFFECT_RE.search(_strip_obfuscation(_decode_css_escapes(effect))):
                raise UnsafeSVGError(f"inherited mask or clip on <{tag}>")
            # Presentation attributes take url() too: fill="url(https://...)".
            if name != "style" and "url(" in _strip_obfuscation(_decode_css_escapes(value)):
                if not _css_is_safe(value):
                    raise UnsafeSVGError(f"unsafe url() in '{name}' on <{tag}>")

        # All of the element's text, not just .text: in <style>a{}<x/>@import ...
        # the CSS after <x/> is <x/>'s tail, and browsers apply it.
        if tag == "style" and not _css_is_safe("".join(el.itertext())):
            raise UnsafeSVGError("unsafe CSS in <style> element")

    gradients = {
        el.get("id")
        for el in root.iter()
        if _localname(el.tag) in ("lineargradient", "radialgradient")
    }
    for el in root.iter():
        if _localname(el.tag) == "style":
            css = CSS_COMMENT_RE.sub("", "".join(el.itertext()))
            if any(target not in gradients for target in _url_targets(css)):
                raise UnsafeSVGError("<style> may only use url() for gradients")
    _check_expansion(root)

    return content
