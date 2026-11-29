from django.urls import path

from .views import bot as views

# Mounted at /api/bot/ (BonxBot's read endpoints; see views/bot.py). Skin
# submissions, POST /api/bot/skins/, live in skins/urls.py. Usernames use the
# profile pages' <username:…> converter ("." and ".." are "~." and "~..").
app_name = "bot_api"

urlpatterns = [
    path("skins/search/", views.search_skins, name="search_skins"),
    path("skins/random/", views.random, name="random_skin"),
    path("skins/latest/", views.latest, name="latest_skins"),
    path("skins/<int:skin_id>/", views.skin, name="skin"),
    path("players/<username:username>/", views.player, name="player"),
    path("maps/decode/", views.decode_map, name="decode_map"),
    path("collection/", views.collect, name="collect"),
    # Discord link (accounts/discord_link.py, ADR 0028).
    path("discord/connect/", views.discord_connect, name="discord_connect"),
    path("discord/linked/", views.discord_linked, name="discord_linked"),
    path(
        "discord/by-account/<username:username>/",
        views.discord_by_account,
        name="discord_by_account",
    ),
    path("discord/<str:discord_user_id>/", views.discord_person, name="discord_person"),
    path("discord/<str:discord_user_id>/switch/", views.discord_switch, name="discord_switch"),
    path("discord/<str:discord_user_id>/equip/", views.discord_equip, name="discord_equip"),
    path(
        "discord/<str:discord_user_id>/disconnect/",
        views.discord_disconnect,
        name="discord_disconnect",
    ),
]
