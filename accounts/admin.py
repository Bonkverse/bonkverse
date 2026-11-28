"""Django admin: site accounts (BonkUser).

The admin site's login (through bonk.io) is set up in skins/admin.py.
"""

from django.contrib import admin

from .models import BonkUser, DiscordImportConflict, DiscordLink


@admin.register(BonkUser)
class BonkUserAdmin(admin.ModelAdmin):
    """Site accounts. Passwords are not shown or editable: there are none."""

    list_display = ("username", "is_staff", "is_superuser", "date_joined", "last_login")
    list_filter = ("is_staff", "is_superuser")
    search_fields = ("username",)
    ordering = ("username",)
    fields = ("username", "is_staff", "is_superuser", "groups", "date_joined", "last_login")
    readonly_fields = ("username", "date_joined", "last_login")
    filter_horizontal = ("groups",)

    def has_add_permission(self, request):
        # Accounts are created by signing in with bonk.io.
        return False


@admin.register(DiscordLink)
class DiscordLinkAdmin(admin.ModelAdmin):
    """BonxBot's Discord links (discord_link.py, ADR 0028). Staff can see and
    remove one; links are made only by /connect or the BonxBot import."""

    list_display = ("discord_user_id", "discord_name", "account", "active", "source", "linked_at")
    list_filter = ("source",)
    search_fields = ("discord_user_id", "discord_name", "account__username")
    readonly_fields = (
        "discord_user_id",
        "discord_name",
        "account",
        "active",
        "source",
        "linked_at",
    )

    def has_add_permission(self, request):
        return False


@admin.register(DiscordImportConflict)
class DiscordImportConflictAdmin(admin.ModelAdmin):
    """BonxBot links the import left alone (discord_import.py, ADR 0028). The
    person can fix it themselves with /connect; staff mark it resolved."""

    list_display = ("bonk_username", "discord_user_id", "reason", "site_account", "resolved_at")
    list_filter = ("reason", ("resolved_at", admin.EmptyFieldListFilter))
    search_fields = ("bonk_username", "discord_user_id")
    readonly_fields = ("discord_user_id", "bonk_username", "reason", "site_account", "created_at")
    actions = ["mark_resolved"]

    def has_add_permission(self, request):
        return False

    @admin.action(description="Mark resolved")
    def mark_resolved(self, request, queryset):
        from django.utils import timezone

        queryset.filter(resolved_at__isnull=True).update(resolved_at=timezone.now())
