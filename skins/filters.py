"""Skin filters: the Filters button on skin lists (owner, 2026-12-13).

One set of filters for Search, New, Top skins and a category's page:

- Can be worn: bonk.io wears it (WearStatus.CAN_WEAR; adjusted skins count).
- Colour: any of a fixed set of basic colours, matched against the skin's
  colour labels ("dark red" counts as red).
- Style: any of the categories (skins/categories.py), matched the same way a
  category page matches its skins.
- Uploaded: today, this week, this month or this year (core.periods).

Within a group any choice matches (red or blue); groups all apply (red, and
can be worn). A page leaves out a group it already has its own control for
(New and Top skins have their period chips; a category page is one style).

Owns: reading filters from a query string, narrowing a queryset, the chips
that show what's on, and the query string to carry them across pages.
"""

from dataclasses import dataclass, field
from urllib.parse import urlencode

from django.db.models import Q

from core.bonk import WearStatus
from core.periods import period_start
from skins.categories import CATEGORIES, keyword_q

# Basic colours, in panel order: label and the words that count as it. A
# word counts at the start of a word in a colour label ("dark red",
# "reddish"), never inside one ("multicolored" isn't red).
COLOURS = {
    "red": ("Red", ["red", "crimson", "maroon", "scarlet"]),
    "orange": ("Orange", ["orange"]),
    "yellow": ("Yellow", ["yellow", "gold"]),
    "green": ("Green", ["green", "lime", "olive"]),
    "blue": ("Blue", ["blue", "navy", "cyan", "teal", "turquoise"]),
    "purple": ("Purple", ["purple", "violet", "lavender", "magenta"]),
    "pink": ("Pink", ["pink"]),
    "brown": ("Brown", ["brown", "beige"]),
    "black": ("Black", ["black"]),
    "white": ("White", ["white"]),
    "gray": ("Gray", ["gray", "grey", "silver"]),
}

UPLOADED = {
    "today": "Today",
    "week": "This week",
    "month": "This month",
    "year": "This year",
}

GROUPS = ("wearable", "colour", "style", "uploaded")


@dataclass
class SkinFilters:
    wearable: bool = False
    colours: list[str] = field(default_factory=list)
    styles: list[str] = field(default_factory=list)
    uploaded: str = ""
    groups: tuple[str, ...] = GROUPS  # the groups this page offers

    @classmethod
    def from_request(cls, request, groups=GROUPS) -> "SkinFilters":
        """The filters in `request.GET`, keeping only known values and only
        the groups this page offers."""
        get = request.GET

        def known(values, allowed):
            return list(dict.fromkeys(v for v in values if v in allowed))

        return cls(
            wearable="wearable" in groups and get.get("wearable") == "1",
            colours=known(get.getlist("colour"), COLOURS) if "colour" in groups else [],
            styles=known(get.getlist("style"), CATEGORIES) if "style" in groups else [],
            uploaded=(
                get.get("uploaded", "")
                if "uploaded" in groups and get.get("uploaded") in UPLOADED
                else ""
            ),
            groups=tuple(groups),
        )

    @property
    def count(self) -> int:
        """How many filters are on (for the button: "Filters (2)")."""
        return int(self.wearable) + len(self.colours) + len(self.styles) + int(bool(self.uploaded))

    def __bool__(self) -> bool:
        return self.count > 0

    def apply(self, skins):
        """`skins` narrowed by every filter that's on."""
        if self.wearable:
            skins = skins.filter(wear_status__in=WearStatus.CAN_WEAR)
        if self.colours:
            words = [word for key in self.colours for word in COLOURS[key][1]]
            # Postgres: \m is the start of a word.
            skins = skins.filter(labels__colors__iregex=r"\m(" + "|".join(words) + ")")
        if self.styles:
            q = Q()
            for slug in self.styles:
                q |= keyword_q(CATEGORIES[slug]["keywords"])
            skins = skins.filter(q)
        if self.uploaded:
            skins = skins.filter(created_at__gte=period_start(self.uploaded))
        return skins

    def params(self) -> list[tuple[str, str]]:
        """The filters as query string pairs."""
        pairs = []
        if self.wearable:
            pairs.append(("wearable", "1"))
        pairs += [("colour", c) for c in self.colours]
        pairs += [("style", s) for s in self.styles]
        if self.uploaded:
            pairs.append(("uploaded", self.uploaded))
        return pairs

    def querystring(self, others=()) -> str:
        """`others` (the page's own pairs, e.g. q and sort) plus the filters."""
        return urlencode([(k, v) for k, v in others if v] + self.params())

    def chips(self, others=()) -> list[dict]:
        """One removable chip per filter that's on: {"label", "url"}, where
        `url` is this page's query string without it (keeping `others`)."""
        pairs = self.params()
        labels = {
            ("wearable", "1"): "Can be worn",
            **{("colour", k): label for k, (label, _) in COLOURS.items()},
            **{("style", k): meta["label"] for k, meta in CATEGORIES.items()},
            **{("uploaded", k): f"Uploaded {label.lower()}" for k, label in UPLOADED.items()},
        }
        base = [(k, v) for k, v in others if v]
        return [
            {"label": labels[pair], "url": "?" + urlencode(base + [p for p in pairs if p != pair])}
            for pair in pairs
        ]

    def clear_url(self, others=()) -> str:
        """This page with every filter off (keeping `others`)."""
        return "?" + urlencode([(k, v) for k, v in others if v])

    def panel(self) -> list[dict]:
        """The panel's groups, in order, with each option's state, for the
        template: {"key", "title", "kind": "check"|"radio", "options": [...]}."""
        groups = []
        if "wearable" in self.groups:
            groups.append(
                {
                    "key": "wearable",
                    "title": "Can be worn",
                    "kind": "check",
                    "options": [
                        {"value": "1", "label": "Only skins bonk.io can wear", "on": self.wearable}
                    ],
                }
            )
        if "colour" in self.groups:
            groups.append(
                {
                    "key": "colour",
                    "title": "Colour",
                    "kind": "check",
                    "options": [
                        {"value": k, "label": label, "on": k in self.colours}
                        for k, (label, _) in COLOURS.items()
                    ],
                }
            )
        if "style" in self.groups:
            groups.append(
                {
                    "key": "style",
                    "title": "Style",
                    "kind": "check",
                    "options": [
                        {"value": k, "label": meta["label"], "on": k in self.styles}
                        for k, meta in CATEGORIES.items()
                    ],
                }
            )
        if "uploaded" in self.groups:
            groups.append(
                {
                    "key": "uploaded",
                    "title": "Uploaded",
                    "kind": "radio",
                    "options": [{"value": "", "label": "Any time", "on": not self.uploaded}]
                    + [
                        {"value": k, "label": label, "on": k == self.uploaded}
                        for k, label in UPLOADED.items()
                    ],
                }
            )
        return groups


def filter_context(filters: SkinFilters, others=()) -> dict:
    """What skins/partials/_filters.html needs. `others`: the page's own
    query string pairs (q, sort, period...), kept when filters change."""
    others = [(k, v) for k, v in others if v]
    return {
        "filters": filters,
        "filter_panel": filters.panel(),
        "filter_chips": filters.chips(others),
        "filter_clear_url": filters.clear_url(others),
        "filter_keep": others,
    }
