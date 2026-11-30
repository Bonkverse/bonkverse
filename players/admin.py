from django.contrib import admin, messages

from . import opt_out
from .models import BonkPlayer, ProfileVisibility


@admin.register(ProfileVisibility)
class ProfileVisibilityAdmin(admin.ModelAdmin):
    list_display = ("user", "level_history", "activity", "play_partners", "skins", "updated_at")
    search_fields = ("user__username",)
    raw_id_fields = ("user",)


class OptedOutFilter(admin.SimpleListFilter):
    title = "opted out"
    parameter_name = "opted_out"

    def lookups(self, request, model_admin):
        return [("yes", "Opted out"), ("no", "Not opted out")]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(opted_out_at__isnull=False)
        if self.value() == "no":
            return queryset.filter(opted_out_at__isnull=True)
        return queryset


@admin.register(BonkPlayer)
class BonkPlayerAdmin(admin.ModelAdmin):
    """For opt-out requests (players/opt_out.py): find the player by name or
    DBID, then "Opt out". Check the person asking owns the account first."""

    list_display = ("username", "bonk_id", "last_friend_count", "opted_out_at", "last_seen")
    list_filter = (OptedOutFilter,)
    search_fields = ("username", "=bonk_id")
    readonly_fields = [f.name for f in BonkPlayer._meta.fields]
    actions = ["opt_out_players", "opt_in_players"]
    # A large table: don't count all of it on every page.
    show_full_result_count = False

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Opt out (hide profile, delete friend data)")
    def opt_out_players(self, request, queryset):
        for player in queryset:
            deleted = opt_out.opt_out(player)
            self.message_user(
                request,
                f"{player.username}: opted out; deleted {deleted['friendships']} friendships "
                f"and {deleted['friend_count_history']} friend-count rows.",
                messages.SUCCESS,
            )

    @admin.action(description="Undo opt-out")
    def opt_in_players(self, request, queryset):
        for player in queryset:
            opt_out.opt_in(player)
        self.message_user(request, f"{queryset.count()} player(s) opted back in.", messages.SUCCESS)
