"""Accounts' models.

BonkAccountLink moved here from skins/ in RFC-0001 Phase 5.5 without moving
any data: it keeps its table (`skins_bonkaccountlink`), and its constraint and
index names come from that table, so they're unchanged too. BonkUser, the
site account (`AUTH_USER_MODEL`), followed in 5.5c the same way, keeping
`skins_bonkuser` (ADR 0017), and UserEvent (the event log) in 5.6c, keeping
`skins_userevent` and its index names.
"""

import time
from datetime import datetime
from datetime import timezone as dt_timezone

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.db.models.functions import Upper
from django.utils import timezone

from core import token_crypto
from core.bonk.session import EXPIRY_MARGIN_SECONDS
from core.bonk.tokens import token_expiry


class BonkUserManager(BaseUserManager):
    def create_user(self, username, **extra_fields):
        """Create a site account for a bonk.io username.

        Accounts never have a usable password: people sign in through bonk.io,
        and we never store bonk.io passwords.
        """
        if not username:
            raise ValueError("Bonk.io username is required")
        user = self.model(username=username, **extra_fields)
        user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, username, password=None, **extra_fields):
        """Used by `manage.py createsuperuser --noinput --username X`.

        The password is ignored: admins sign in through bonk.io like everyone
        else. To promote an existing account, use `manage.py grant_admin`.
        """
        extra_fields.update(is_staff=True, is_superuser=True)
        return self.create_user(username, **extra_fields)


class AccountGroup(models.Model):
    """The bonk.io accounts one person plays as (RFC-0003 phase 5, ADR 0023).

    Each bonk.io account keeps its own site account (BonkUser) with its own
    profile, favorites, votes and uploads; the group only ties them together
    so the person can switch between them without a password and share one
    appearance. A site account belongs to at most one group. Groups are made
    by "Add account" (accounts/groups.py) and never hold a single member: the
    last two splitting up deletes the group.
    """

    # The account the group started from, or the one its owner picked.
    # Never null while the group has members (groups.py keeps it set).
    main = models.ForeignKey(
        "accounts.BonkUser",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # "Also plays as…": every account's public profile lists the group's
    # other accounts. Off by default (RFC-0003: grouping is private).
    show_on_profiles = models.BooleanField(default=False)

    def __str__(self):
        return f"group {self.pk} (main: {self.main_id})"


class TrustedDevice(models.Model):
    """A browser where a group's main account signed in (RFC-0003 phase 5,
    accounts/devices.py).

    Signing in to the main there makes every account in the group one-click
    switchable in that browser. The record lets the owner see those browsers
    and remove one (which ends the switching there), and expires 90 days
    after it was last used. Only a hash of the browser's device cookie is
    stored.
    """

    group = models.ForeignKey(
        "accounts.AccountGroup", on_delete=models.CASCADE, related_name="trusted_devices"
    )
    device_hash = models.CharField(max_length=64)
    # A rough name for the settings list ("Chrome on Windows"), from the
    # User-Agent when it was trusted.
    label = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["group", "device_hash"], name="one_trust_per_device")
        ]

    def __str__(self):
        return f"{self.label or 'device'} for group {self.group_id}"


class RememberedSignIn(models.Model):
    """A browser where one bonk.io account proved it was its owner (password
    or friend request), so the login page's "Choose an account" signs it
    back in with one click, without bonk.io (accounts/devices.py).

    One click works for ONE_CLICK_SIGN_IN_DAYS after the last proof; a
    one-click sign-in doesn't extend it, so after that the account proves
    itself again. Only a hash of the browser's device cookie is stored.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="remembered_sign_ins"
    )
    device_hash = models.CharField(max_length=64)
    label = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    proven_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "device_hash"], name="one_remembered_sign_in_per_device"
            )
        ]

    def __str__(self):
        return f"{self.label or 'device'} for user {self.user_id}"


class BonkUser(AbstractBaseUser, PermissionsMixin):
    """A Bonkverse site account, identified by its bonk.io username.

    One per bonk.io account. A person with several bonk.io accounts has
    several site accounts in one AccountGroup.

    PermissionsMixin adds is_superuser, groups and user_permissions, which the
    Django admin needs (has_perm / has_module_perms). Those "groups" are
    Django's permission groups, unrelated to `account_group`.
    """

    username = models.CharField(max_length=100, unique=True)
    date_joined = models.DateTimeField(auto_now_add=True)
    is_staff = models.BooleanField(default=False)

    # The person's other bonk.io accounts (accounts/groups.py). Null for most
    # players: one account, no group.
    account_group = models.ForeignKey(
        AccountGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="members",
    )
    joined_group_at = models.DateTimeField(null=True, blank=True)

    # Appearance, saved to the account so it follows them to other devices
    # (accounts/appearance.py). Blank until they first pick something.
    THEMES = ["bonkverse", "light", "dark"]
    theme = models.CharField(
        max_length=12,
        blank=True,
        choices=[(t, t) for t in THEMES],
        help_text="Bonkverse/ui theme; blank means the site default.",
    )
    seasonal = models.BooleanField(default=True, help_text="Show seasonal themes in season.")
    appearance_at = models.BigIntegerField(
        null=True,
        blank=True,
        help_text="When they last chose (ms since 1970, the bv-appearance-at cookie).",
    )

    objects = BonkUserManager()

    USERNAME_FIELD = "username"

    class Meta:
        # Its table from when it lived in skins/ (RFC-0001 5.5c): keeping it
        # means no data moves. Its groups and permissions tables are named
        # from it (skins_bonkuser_groups, skins_bonkuser_user_permissions).
        db_table = "skins_bonkuser"
        # Name lookups: `username__iexact` compares UPPER(username) and
        # core.db.folded() compares lower(username COLLATE "C"); the unique
        # index on `username` serves neither (see players.BonkPlayer). The
        # folded() index is plain SQL in migration 0020.
        indexes = [
            models.Index(Upper("username"), name="bonkuser_username_upper_idx"),
        ]

    def __str__(self):
        return self.username


class BonkAccountLink(models.Model):
    """Links a Bonkverse site account to a bonk.io player (BonkPlayer).

    Holds the bonk.io session token from the latest login, for calls the
    server makes on the player's behalf (the friend sync). Never the password.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bonk_accounts"
    )
    bonk_player = models.ForeignKey(
        "players.BonkPlayer", on_delete=models.CASCADE, related_name="linked_site_users"
    )
    # Encrypted with BONK_TOKEN_KEYS (core/token_crypto.py, ADR 0016). Read
    # and written only through encrypt_token() and bonk_token().
    token_encrypted = models.TextField(blank=True, null=True)
    # The token's own expiry (its `exp`, about a day after login), less a
    # minute's margin (core.bonk.session.EXPIRY_MARGIN_SECONDS). Null for
    # links saved before RFC-0003 phase 2; bonk_token() then reads `exp`.
    token_expires_at = models.DateTimeField(blank=True, null=True)
    # The account's active avatar slot (1-5) at its latest login: the slot
    # the player wears in game. Null before RFC-0003 phase 2.
    active_slot = models.PositiveSmallIntegerField(blank=True, null=True)
    # What's in each of the account's 5 avatar slots (skin codes, slot 1
    # first; null for a slot that held something unreadable), as of
    # slots_seen_at: every login and token refresh brings them, and a Wear
    # puts its code in its slot. Shown when picking a slot to wear in (owner,
    # 2026-12-13).
    slot_codes = models.JSONField(blank=True, null=True)
    slots_seen_at = models.DateTimeField(blank=True, null=True)

    # Remember-me (RFC-0003 Part 2): a bonk.io remember-me token, the "Wear
    # token". Kept from every login that brings one (a password login always
    # asks for one; the extension forwards bonk.io's) unless the player chose
    # "Forget Wear token" in Settings (REMEMBER_OPTED_OUT, RFC-0007 phase 3).
    # It works like the password until bonk.io revokes it, so it's encrypted
    # like the session token and read only by accounts/bonk_tokens.py (the
    # token broker).
    REMEMBER_NONE = "none"  # never had one (or "Keep Wear token again")
    REMEMBER_ACTIVE = "active"
    REMEMBER_REVOKED = "revoked"  # bonk.io refused it (login_auto.php: not_found)
    REMEMBER_OPTED_OUT = "opted_out"  # "Forget Wear token": never keep one
    REMEMBER_STATUSES = [
        (REMEMBER_NONE, "None"),
        (REMEMBER_ACTIVE, "Active"),
        (REMEMBER_REVOKED, "Revoked"),
        (REMEMBER_OPTED_OUT, "Opted out"),
    ]
    remember_token_encrypted = models.TextField(blank=True, null=True)
    remember_status = models.CharField(
        max_length=10, choices=REMEMBER_STATUSES, default=REMEMBER_NONE
    )
    # Last successful refresh through login_auto.php.
    last_refreshed_at = models.DateTimeField(blank=True, null=True)
    # How the owner proved this bonk.io account themselves, strongest first
    # (sign_in._reclaim). A password login also stores its XP (its level);
    # every link from before friend-request linking was made by password. A
    # friend request proves neither (ADR 0024): an account proven only that
    # way can't vote, and either proof takes it back.
    password_proven_at = models.DateTimeField(blank=True, null=True)
    # A code typed in a bot-hosted room (ADR 0026): proves the account was
    # logged in on bonk.io, but a code can be relayed (someone talked into
    # typing another person's code), so a password still takes the account
    # back from it, and on an account that has used its password a code opens
    # only that account. `room_level`: the level the room showed, for the
    # vote rule (not written into the player's XP, which other pages show).
    room_proven_at = models.DateTimeField(blank=True, null=True)
    room_level = models.PositiveSmallIntegerField(blank=True, null=True)
    scopes = models.JSONField(blank=True, null=True)  # e.g. {"friends": true}
    active = models.BooleanField(default=True)
    connected_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "skins_bonkaccountlink"
        unique_together = ("user", "bonk_player")

    @classmethod
    def encrypt_token(cls, bonk_token: str) -> str:
        """The value stored in `token_encrypted` for a bonk.io token."""
        return token_crypto.encrypt(bonk_token)

    def bonk_token(self) -> str | None:
        """The stored bonk.io token, or None if there is none, no key opens
        it, or it has expired (so nothing spends a bonk.io call to find out)."""
        if self.token_expires_at is not None and self.token_expires_at <= timezone.now():
            return None
        token = token_crypto.decrypt(self.token_encrypted)
        if token is None:
            return None
        exp = token_expiry(token)
        if exp is not None and time.time() >= exp - EXPIRY_MARGIN_SECONDS:
            return None
        return token

    def remember_token(self) -> str | None:
        """The stored remember-me token, or None. Only accounts/bonk_tokens.py
        should call this."""
        if self.remember_status != self.REMEMBER_ACTIVE:
            return None
        return token_crypto.decrypt(self.remember_token_encrypted)

    @staticmethod
    def expiry_for(bonk_token: str):
        """When a stored `bonk_token` stops being usable, as a datetime, or
        None when its `exp` can't be read."""
        exp = token_expiry(bonk_token)
        if exp is None:
            return None
        return datetime.fromtimestamp(exp - EXPIRY_MARGIN_SECONDS, tz=dt_timezone.utc)


class UserEvent(models.Model):
    """One entry in the event log: something a person (or the site for them) did.

    Written only through accounts.services.log_event (events.py).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="events",
    )
    event_type = models.CharField(max_length=50, db_index=True)
    skin = models.ForeignKey("skins.Skin", on_delete=models.SET_NULL, null=True, blank=True)
    metadata = models.JSONField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        # Its table and index from when it lived in skins/ (RFC-0001 5.6c).
        db_table = "skins_userevent"
        indexes = [
            models.Index(fields=["event_type", "created_at"], name="skins_usere_event_t_2396a8_idx")
        ]

    def __str__(self):
        return f"{self.event_type} by {self.user_id} at {self.created_at}"


class LinkClaim(models.Model):
    """ "I own bonk.io account NAME": proven within CLAIM_MINUTES by a code
    typed in a bot-hosted bonk.io room (method ROOM_CODE, room_claims.py,
    ADR 0026).

    Made by a browser that wants to sign in as NAME without its password, or
    by a signed-in person adding NAME to their accounts; the browser that
    made it finishes it (signs in, or adds the account) once. FRIEND_REQUEST
    rows are history: that way in was removed on 2026-11-27 (ADR 0024).
    """

    SIGN_IN = "sign_in"
    ADD = "add"
    PURPOSES = [(SIGN_IN, "Sign in"), (ADD, "Add to my accounts")]

    # How it's proven: a friend request to the bot (ADR 0024), or a code typed
    # in a room the room service hosts (ADR 0026, experimental). The friend
    # request worker only ever looks at FRIEND_REQUEST claims: a friend
    # request must never prove a room-code claim.
    FRIEND_REQUEST = "friend"
    ROOM_CODE = "room"
    METHODS = [(FRIEND_REQUEST, "Friend request"), (ROOM_CODE, "Room code")]

    PENDING = "pending"
    PROVEN = "proven"
    DONE = "done"
    EXPIRED = "expired"
    REFUSED = "refused"
    STATUSES = [
        (PENDING, "Waiting for the friend request"),
        (PROVEN, "Proven"),
        (DONE, "Finished"),
        (EXPIRED, "Expired"),
        (REFUSED, "Refused"),
    ]

    name = models.CharField(max_length=64)  # as typed
    name_key = models.CharField(max_length=64, db_index=True)  # casefolded
    purpose = models.CharField(max_length=10, choices=PURPOSES)
    # ADD: the signed-in account the new one joins. SIGN_IN: null.
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    status = models.CharField(max_length=10, choices=STATUSES, default=PENDING, db_index=True)
    started_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    # Filled in when proven: bonk.io's id and spelling of the account.
    bonk_id = models.BigIntegerField(null=True, blank=True)
    bonk_name = models.CharField(max_length=64, blank=True)
    proven_at = models.DateTimeField(null=True, blank=True)
    # Why it was refused, in words for the person.
    problem = models.CharField(max_length=200, blank=True)

    method = models.CharField(max_length=10, choices=METHODS, default=FRIEND_REQUEST)
    # ROOM_CODE only: sha256 of the code (the code itself lives in the
    # session of the browser that started the claim), the room service's room
    # and its bonk.io link, and wrong codes typed so far.
    code_hash = models.CharField(max_length=64, blank=True)
    room_id = models.CharField(max_length=40, blank=True)
    room_link = models.URLField(max_length=200, blank=True)
    wrong_codes = models.PositiveSmallIntegerField(default=0)
    # ROOM_CODE: the bonk.io level the room showed for the player who typed
    # the right code (null if they'd left the room by then).
    bonk_level = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "expires_at"], name="linkclaim_pending")]

    def __str__(self):
        return f"claim {self.pk} ({self.purpose}, {self.status})"


class DiscordLink(models.Model):
    """The Discord account of one person: their group of bonk.io accounts,
    or a single account without a group (RFC-0003 phase 7, ADR 0028).

    `account` is the account it's anchored to, the group's main when it was
    linked; the person is that account's group (groups.members). One Discord
    account per person: linking another replaces it (discord_link.py).
    `active` is which account Discord actions use (BonxBot's /switch); unset
    means the main. Made by `/connect CODE` with a code from the site's
    Settings (DiscordConnectCode), or imported from BonxBot (`source`).
    """

    CONNECT = "connect"
    IMPORT = "import"
    SOURCES = [(CONNECT, "Code from the site"), (IMPORT, "Imported from BonxBot")]

    discord_user_id = models.BigIntegerField(unique=True)
    # Shown in Settings ("Linked to @name"); BonxBot sends it with /connect.
    discord_name = models.CharField(max_length=64, blank=True)
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="discord_links"
    )
    active = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    source = models.CharField(max_length=10, choices=SOURCES, default=CONNECT)
    linked_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Discord {self.discord_user_id} → account {self.account_id}"


class DiscordConnectCode(models.Model):
    """A one-time code for BonxBot's `/connect CODE` (discord_link.py): made
    in Settings by the group's main, signed in on that browser by its own
    proof. Stored as an HMAC; good for CODE_MINUTES, once."""

    account = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    code_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)


class DiscordImportConflict(models.Model):
    """A BonxBot link the import left alone, for staff to look at
    (accounts/discord_import.py, ADR 0028). The person can always fix it
    themselves with /connect from the site's Settings."""

    NEEDS_CONNECT = "needs_connect"  # its owner proved it on the site
    OTHER_DISCORD = "other_discord"  # the site links it to another Discord user
    STAFF_ACCOUNT = "staff_account"  # a staff or admin site account
    INVALID_NAME = "invalid_name"  # not a bonk.io username
    REASONS = [
        (NEEDS_CONNECT, "Proven on the site: needs /connect"),
        (OTHER_DISCORD, "Linked to another Discord user on the site"),
        (STAFF_ACCOUNT, "Staff or admin site account"),
        (INVALID_NAME, "Not a bonk.io username"),
    ]

    discord_user_id = models.BigIntegerField()
    bonk_username = models.CharField(max_length=64)
    reason = models.CharField(max_length=20, choices=REASONS)
    site_account = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["discord_user_id", "bonk_username"], name="one_conflict_per_bot_link"
            )
        ]

    def __str__(self):
        return f"{self.bonk_username} ({self.get_reason_display()})"


class ExtensionToken(models.Model):
    """The Bonkverse extension's key for one account (accounts/extension.py,
    ADR 0029). Made from a bonk.io token (the player logged in on bonk.io in
    that browser), from a connect code made on the site, or from the key of
    the account's group main on the same install. Only a SHA-256 of the
    random key is stored; the extension keeps the key."""

    # Proven by a bonk.io token: remember-me, or (since the phase 3 rework)
    # a session token from any login. The value predates session tokens.
    BONK_REMEMBER = "bonk_remember"
    SITE_CONNECT = "site_connect"  # a connect code from a site sign-in
    FROM_MAIN = "from_main"  # the group main's key on this install asked for it
    SOURCES = [
        (BONK_REMEMBER, "Signed in on bonk.io"),
        (SITE_CONNECT, "Connected on Bonkverse"),
        (FROM_MAIN, "From your main account"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="extension_tokens"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    source = models.CharField(max_length=16, choices=SOURCES)
    label = models.CharField(max_length=80, blank=True, default="")
    # A random id the extension keeps for its install: the same install
    # signing in again replaces its own key, never another device's.
    install_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    # The person signed this install out (the extension or Settings). bonk.io's
    # automatic login and the main's key can't sign it back in; only a typed
    # bonk.io password or the connect page.
    signed_out = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"Extension token {self.pk} ({self.source})"


class ExtensionConnectCode(models.Model):
    """A one-time code the connect page hands to the extension
    (accounts/extension.py): made by an account signed in on that browser by
    its own proof. Stored as an HMAC; good for CODE_MINUTES, once."""

    account = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    code_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
