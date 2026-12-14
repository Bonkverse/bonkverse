from django.conf import settings
from django.db import models
from django.contrib.postgres.indexes import GinIndex, HashIndex
from django.contrib.postgres.search import SearchVector, SearchVectorField
import uuid
from django.urls import reverse

from core.bonk import InvalidSkinCode, SkinCode, WearStatus, same_name
from core.validators import validate_bonk_username


# SKIN_SEARCH_CONFIG: the text-search language Skin.search_vector is built
# with; every SearchQuery against it must use the same one.
from .querysets import SKIN_SEARCH_CONFIG, SkinQuerySet


class SubmissionSource(models.TextChoices):
    """Where a skin was sent in from."""

    WEBSITE = "website", "Upload form"
    EDITOR = "editor", "Skin editor"
    DISCORD = "discord", "BonxBot (Discord)"
    LEGACY = "legacy", "Before submitters were recorded"


class CreatorSource(models.TextChoices):
    """Where a skin's `creator` name came from."""

    SUBMITTER = "submitter", "The submitter's own account"
    AS_ENTERED = "as_entered", "Typed or accepted by the submitter, not checked"
    BONKLEAGUES = "bonkleagues", "The BonkLeagues author; the submitter didn't make it"
    STAFF = "staff", "Set by staff after a report"
    LEGACY = "legacy", "Before creators' sources were recorded"


def check_code(skin_code):
    """core.bonk.WearCheck for a skin code, or None if it isn't a skin."""
    if not skin_code:
        return None
    try:
        return SkinCode(skin_code).parse().wear_check()
    except (InvalidSkinCode, ValueError):
        return None


def wear_fields(skin_code):
    """(wear_status, layer_count) for Skin's stored fields: (DAMAGED, None)
    for a code that can't be read, (None, None) for no code."""
    if not skin_code:
        return (None, None)
    check = check_code(skin_code)
    return (check.status, check.layers) if check else (WearStatus.DAMAGED, None)


class Skin(models.Model):
    name = models.CharField(max_length=1000, default="UnnamedSkin")
    link = models.URLField(
        blank=True,
        null=True,
        help_text="Legacy external source (e.g. Bonkleagues import)",
    )
    creator = models.CharField(max_length=1000, blank=True, null=True, default="UnknownSkinCreator")
    image_url = models.URLField(
        max_length=4000,
        blank=True,
        null=True,
        default="https://bonkleagues.io/api/avatar.svg?skinCode=CgcDYQACCQkBCgcFYWwAAQBNPlt5PUI19d8%2FGMUDPsJvGgAAAAAAAAoFAAEATT5beT1CNfXfvvn8kL80i70BAAAAAAAKBQABAEs%2BgkonQjVq%2FL2vivk9L4r5AAAAzxsPCgUAAQANP1yl2D9VbKUAAAAAAAAAAAAAAM8bDwAAAAA%3D",
    )  # Store the extracted image URL
    skin_code = models.TextField(blank=True, null=True)
    # What bonk.io does with it when worn (core.bonk.WearStatus) and its
    # shape count, from skin_code, set on every save that writes the code
    # (save() below); null for a code that isn't a skin, or a row saved in
    # bulk before `python manage.py set_wear_status` filled it in. Skin
    # pages, cards, search's "Wearable only" and the bot API read them
    # (RFC-0005 2D, owner 2026-12-13).
    wear_status = models.CharField(
        max_length=10, choices=WearStatus.CHOICES, blank=True, null=True, db_index=True
    )
    layer_count = models.PositiveSmallIntegerField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # When its owner last published an update over it from the editor
    # (skins/views/publish.py); null if never. Earlier versions: SkinVersion.
    updated_at = models.DateTimeField(blank=True, null=True)
    description = models.TextField(blank=True, null=True)
    labels = models.JSONField(
        blank=True, null=True
    )  # Django 3.1+ uses this instead of `from contrib.postgres`
    labeled_at = models.DateTimeField(blank=True, null=True)
    upvotes = models.PositiveIntegerField(default=0)
    downvotes = models.PositiveIntegerField(default=0)
    favorited_by = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name="favorite_skins", blank=True
    )
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)

    # Who sent the skin in, separate from who made it (`creator`). Website and
    # editor submissions have a site account; BonxBot ones have a Discord id.
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="submitted_skins",
    )
    submitted_by_discord_id = models.BigIntegerField(null=True, blank=True)
    submission_source = models.CharField(
        max_length=20,
        choices=SubmissionSource.choices,
        default=SubmissionSource.LEGACY,
        db_default=SubmissionSource.LEGACY,
    )
    creator_source = models.CharField(
        max_length=20,
        choices=CreatorSource.choices,
        default=CreatorSource.LEGACY,
        db_default=CreatorSource.LEGACY,
    )

    # Remix credit (RFC-0005 2C, owner 2026-12-13): set when a skin is first
    # published from a skin opened in the editor that someone else made, and
    # never removed. remix_of points at a Bonkverse skin; the name, creator
    # and link are kept as text too, so the credit stays if the original is
    # deleted, and for BonkLeagues skins that aren't on Bonkverse (link set,
    # remix_of empty).
    remix_of = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="remixes"
    )
    remix_of_name = models.CharField(max_length=1000, blank=True, default="")
    remix_of_creator = models.CharField(max_length=1000, blank=True, default="")
    remix_of_link = models.URLField(max_length=500, blank=True, default="")

    # Full-text search data, kept up to date by Postgres on every insert/update.
    # Same fields and weights the search page always used; storing it lets a GIN
    # index find matches instead of rebuilding this for every row on every search.
    search_vector = models.GeneratedField(
        expression=(
            SearchVector("labels", weight="A", config=SKIN_SEARCH_CONFIG)
            + SearchVector("description", weight="A", config=SKIN_SEARCH_CONFIG)
            + SearchVector("name", weight="B", config=SKIN_SEARCH_CONFIG)
            + SearchVector("creator", weight="C", config=SKIN_SEARCH_CONFIG)
        ),
        output_field=SearchVectorField(),
        db_persist=True,
    )

    objects = SkinQuerySet.as_manager()

    class Meta:
        indexes = [
            # Relevance search: full-text match.
            GinIndex(fields=["search_vector"], name="skin_search_vector_gin"),
            # Fuzzy name match (pg_trgm `%`) and name mode (`ilike_contains`).
            GinIndex(fields=["name"], opclasses=["gin_trgm_ops"], name="skin_name_trgm"),
            # name / creator / description modes (`ilike_contains`, core/lookups.py).
            GinIndex(fields=["creator"], opclasses=["gin_trgm_ops"], name="skin_creator_trgm"),
            GinIndex(
                fields=["description"], opclasses=["gin_trgm_ops"], name="skin_description_trgm"
            ),
            # Newest sort, New Releases, and the "added today" header count.
            models.Index(fields=["-created_at"], name="skin_created_at_desc"),
            # Finding a published skin by its exact code (the editor's Open box,
            # skins/skin_source.py). A hash index: codes can be longer than a
            # b-tree entry allows.
            HashIndex(fields=["skin_code"], name="skin_code_hash"),
        ]

    def __str__(self):
        return f"{self.name} ({self.link})"

    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        if fields is None or "skin_code" in fields:
            self.wear_status, self.layer_count = wear_fields(self.skin_code)
            if fields is not None:
                kwargs["update_fields"] = {*fields, "wear_status", "layer_count"}
        super().save(*args, **kwargs)

    @property
    def wear_check(self):
        """core.bonk.WearCheck for this skin's code, or None (not a skin)."""
        return check_code(self.skin_code)

    @property
    def cant_wear(self) -> bool:
        """bonk.io can't wear it (WearStatus.CANT_WEAR): Wear is greyed out."""
        return self.wear_status in WearStatus.CANT_WEAR

    def get_absolute_url(self):
        return reverse("skins:skin_detail", kwargs={"skin_id": self.id})

    def is_owned_by(self, user) -> bool:
        """Whether `user` may edit or delete this skin: only its creator may.

        Matches the creator name ignoring case but not spaces, like bonk.io
        usernames (ADR 0007). Only A-Z fold (core.bonk.usernames.fold):
        casefold() also made "ſ" an "s" and "ß" an "ss", which would hand an
        account with a look-alike name someone else's skins. Submitting
        someone else's skin gives no rights over it.
        """
        if not getattr(user, "is_authenticated", False) or not self.creator:
            return False
        return same_name(self.creator, user.username)


class SkinVote(models.Model):
    VOTE_CHOICES = [
        ("up", "Upvote"),
        ("down", "Downvote"),
    ]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    skin = models.ForeignKey(Skin, on_delete=models.CASCADE)
    vote = models.CharField(max_length=4, choices=VOTE_CHOICES)
    # When it was cast; null for votes from before RFC-0003 phase 5.
    voted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ("user", "skin")

    def __str__(self):
        return f"{self.user.username} voted {self.vote} on {self.skin.name}"


class SkinImage(models.Model):
    skin = models.ForeignKey("skins.Skin", on_delete=models.CASCADE, related_name="images")
    kind = models.CharField(max_length=50, default="original")
    path = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.kind} image for {self.skin.name}"


class SkinVersion(models.Model):
    """An earlier name and code of a published skin, kept when its owner
    publishes an update over it from the skin editor (RFC-0005 phase 2).

    The images aren't kept: they can be drawn again from the code. Only the
    newest KEEP versions of a skin are kept.
    """

    KEEP = 20

    skin = models.ForeignKey("skins.Skin", on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()  # 1 for the first published version
    name = models.CharField(max_length=1000)
    skin_code = models.TextField()
    created_at = models.DateTimeField()  # when this version was published

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["skin", "number"], name="skin_version_unique_number")
        ]

    def __str__(self):
        return f"{self.skin_id} v{self.number}: {self.name}"


class SkinDraft(models.Model):
    """A skin someone is working on in the skin editor, saved to their account
    (RFC-0005 phase 2B). Only its owner sees it. Rules: skins/drafts.py.

    `data` is the editor's own form (name, base colour, every shape with its
    hidden/locked flags); `skin_code` is what it would publish as (hidden
    shapes left out), used for thumbnails. `rev` goes up on every save, so a
    save made from an older copy (another tab or device) is caught.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="skin_drafts"
    )
    name = models.CharField(max_length=100)
    data = models.JSONField()
    skin_code = models.TextField(blank=True, default="")
    # The published skin this draft publishes over (its owner's own skin).
    published_skin = models.ForeignKey(
        "skins.Skin", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    rev = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_version_at = models.DateTimeField(null=True, blank=True)
    # Where the draft started, when it was opened from someone else's skin
    # (RFC-0005 2C): {"skin": id, "name", "creator"} for a Bonkverse skin, or
    # {"link", "name", "creator"} for a BonkLeagues one. Set when the draft
    # is made and never changed, so the remix credit can't be dropped.
    origin = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ["-updated_at"]
        indexes = [models.Index(fields=["user", "-updated_at"], name="skin_draft_user_recent")]

    def __str__(self):
        return f"draft {self.id} of {self.user_id}: {self.name}"


class SkinDraftVersion(models.Model):
    """A saved point in a draft's history that its owner can go back to:
    kept after each burst of edits, on Save, on Publish and on restoring an
    older version; older ones are thinned (skins/drafts.py). A version with a
    `label` (named by its owner) is never thinned."""

    class Reason(models.TextChoices):
        AUTO = "auto"
        SAVE = "save"
        PUBLISH = "publish"
        RESTORE = "restore"

    draft = models.ForeignKey(SkinDraft, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    reason = models.CharField(max_length=10, choices=Reason.choices)
    label = models.CharField(max_length=60, blank=True, default="")
    name = models.CharField(max_length=100)
    data = models.JSONField()
    skin_code = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["draft", "number"], name="skin_draft_version_unique")
        ]

    def __str__(self):
        return f"draft {self.draft_id} v{self.number} ({self.reason})"


class EditorSettings(models.Model):
    """One account's skin editor settings that follow it between browsers
    (RFC-0005 phase 3): for now its recent colours, newest first.
    Rules: skins/editor_settings.py."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="editor_settings"
    )
    recent_colours = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"editor settings of {self.user_id}"


# Old migrations (0016) import the validator by this path; keep it.
validate_username = validate_bonk_username


class SkinReport(models.Model):
    REASON_CHOICES = [
        ("inappropriate", "Inappropriate content"),
        ("stolen", "Stolen / reposted without credit"),
        ("spam", "Spam or low-effort"),
        ("broken", "Broken / not loading"),
        ("other", "Other"),
    ]

    skin = models.ForeignKey(Skin, on_delete=models.CASCADE, related_name="reports")
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="skin_reports",
    )  # null = anonymous report
    reason = models.CharField(max_length=32, choices=REASON_CHOICES)
    details = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    resolved = models.BooleanField(default=False)
    # The staff decision that closed it (skins/moderation.py); empty for
    # reports closed before decisions were recorded, or in the Django admin.
    decision = models.ForeignKey(
        "skins.ModerationDecision",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="closed_reports",
    )

    class Meta:
        # One report per user per skin (authenticated users only)
        constraints = [
            models.UniqueConstraint(
                fields=["skin", "reporter"],
                condition=models.Q(reporter__isnull=False),
                name="one_report_per_user_per_skin",
            )
        ]

    def __str__(self):
        return f"Report on {self.skin.name} ({self.reason})"


class CategoryCover(models.Model):
    """The skin a staff member picked as a category's cover on /categories/.

    Covers are picked by hand because the most upvoted skin in a category
    can be anything (design review 2026-11-09). A category without a pick,
    or whose pick has an open report, shows an empty tile.
    `category` is a key of skins.categories.CATEGORIES; the admin form
    offers only those.
    """

    category = models.CharField(max_length=40, unique=True)
    skin = models.ForeignKey(Skin, on_delete=models.CASCADE, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.category}: {self.skin.name}"


# Holds skins.moderate_skins; made by migration 0039, joined via grant_moderator.
MODERATOR_GROUP = "Moderator"


class ModerationDecision(models.Model):
    """What staff decided about a reported skin, and who decided it.

    Made by skins/moderation.py, one per decision. It keeps the skin's name,
    the old and new creator, and who reported it, so the record (and, later,
    telling reporters and creators what happened) outlives a deleted skin.
    """

    class Action(models.TextChoices):
        DISMISSED = "dismissed", "Kept the skin"
        CREATOR_CHANGED = "creator_changed", "Changed the creator"
        DELETED = "deleted", "Deleted the skin"

    skin = models.ForeignKey(
        Skin, on_delete=models.SET_NULL, null=True, blank=True, related_name="decisions"
    )
    skin_name = models.CharField(max_length=1000)
    action = models.CharField(max_length=20, choices=Action.choices)
    old_creator = models.CharField(max_length=1000, blank=True)
    new_creator = models.CharField(max_length=1000, blank=True)
    note = models.TextField(blank=True)
    report_count = models.PositiveIntegerField(default=0)
    reasons = models.JSONField(default=list, blank=True)  # reason codes, one per report
    reporter_ids = models.JSONField(default=list, blank=True)  # signed-in reporters
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="moderation_decisions",
    )
    decided_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-decided_at"]
        # The /moderation/ queue. Given through the "Moderator" group
        # (manage.py grant_moderator); superusers have it anyway.
        permissions = [("moderate_skins", "Can use the skin report queue (/moderation/)")]

    def __str__(self):
        return f"{self.get_action_display()}: {self.skin_name}"
