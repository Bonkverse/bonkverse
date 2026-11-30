from django.urls import path

from .views import extension as views

# Mounted at /api/ext/v1/: the Bonkverse extension (views/extension.py,
# ADR 0029). The sign-in is off unless settings.EXTENSION_API_ENABLED;
# version/ always answers (the update reminder).
app_name = "extension_api"

urlpatterns = [
    path("session/", views.session, name="session"),
    path("connect/", views.connect, name="connect"),
    path("me/", views.me, name="me"),
    path("token/", views.tokens, name="token"),
    path("alt/", views.alt, name="alt"),
    path("wear/", views.wear, name="wear"),
    path("signout/", views.signout, name="signout"),
    path("version/", views.version, name="version"),
]
