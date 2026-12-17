"""Home, privacy, terms and the staff page.

Owns: what these pages show. Does not own: the home page's data
(`site_pages.selectors.home`).
"""

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import redirect, render

from core.ratelimits import limit
from site_pages import selectors

# The team page (site_pages/staff.html). "player" is their bonk.io name: the
# card links to their profile and their skins (design review: no raw search
# URLs in bios). Leave it out when we don't know it.
STAFF_MEMBERS = [
    {
        "name": "The Saucy Tulip",
        "role": "Owner & Developer",
        "bio": "Yerrrr. Hi all! I'm the creator of Bonkverse.io and owner of the Bonkverse Discord. I like to build cool stuff for the Bonk.io community.",
        "image": "images/saucy.png",
    },
    {
        "name": "ButteredToast55",
        "role": "Co-Owner & Events Manager",
        "bio": "Co-owner of Bonkverse.io and hosts many of our community events and tournaments. I love food 🫂",
        "image": "images/bt55.png",
        "player": "ButteredToast55",
    },
    {
        "name": "Zorroloko CRZ",
        "role": "Moderator & Furry Specialist",
        "bio": """The most og staff that still hasn't been promoted 🔥, and brazilian staph, creator of boykisser skin, pixel artist and photographer (not profissional), and person who makes the server's designs! And kids, always remember, Uncle Saucy needs you in our community! I also make skins btw.""",
        "image": "images/zorroloko.png",
    },
    {
        "name": "Green Ball",
        "role": "Moderator & Lore Writer",
        "bio": "Co-conspirator of the fall of Bonktown",
        "image": "images/greenball.png",
    },
]


@limit("browse")
def home(request):
    return render(request, "site_pages/home.html", selectors.home())


@limit("browse")
def privacy(request):
    return render(request, "site_pages/privacy.html")


@limit("browse")
def terms(request):
    return render(request, "site_pages/terms.html")


@limit("browse")
def staff_page(request):
    return render(request, "site_pages/staff.html", {"staff_members": STAFF_MEMBERS})


@limit("browse")
def ui_gallery(request):
    """/ui/: the Bonkverse/ui component gallery, synced with the package
    (scripts/sync_ui.py). Its unhashed static path, because the gallery
    loads its own files by relative URL."""
    return redirect(f"{settings.STATIC_URL}ui/index.html")


# /robots.txt. It only asks crawlers to stay away; it blocks nothing, and
# nothing that isn't a crawler reads it: BonxBot, the extension, the replay
# site, the renderer and other API clients call the site as before.
#
# Player subpages were most of all traffic in Nov-Dec 2026 (~700k requests a
# day, mostly crawlers; docs/incidents/2026-12-17-player-page-crawlers.md).
# The profile itself stays crawlable so people can still find players.
# Link previews (Discord, Slack, ...) get their own group that allows
# everything, so a shared link of any page still unfurls.
ROBOTS_TXT = """\
User-agent: Discordbot
User-agent: Twitterbot
User-agent: facebookexternalhit
User-agent: Slackbot
User-agent: Slackbot-LinkExpanding
User-agent: TelegramBot
User-agent: WhatsApp
User-agent: SentryUptimeBot
Allow: /

User-agent: *
Crawl-delay: 5
Disallow: /player/*/activity
Disallow: /player/*/level
Disallow: /player/*/maps
Disallow: /player/*/people
Disallow: /player/*/friends
Disallow: /player/*/skins
Disallow: /player/*/slot/
Disallow: /player/*/skin.png
Disallow: /player/*/skin-thumb.png
Disallow: /players_search/
Disallow: /search/
Disallow: /tools/xp/*.json
Disallow: /login
Disallow: /logout/
Disallow: /accounts/
Disallow: /extension/
Disallow: /settings/
Disallow: /my-profile/
Disallow: /moderation/
Disallow: /staff/bonk-token-check/
Disallow: /skin/
Disallow: /skins/share/
Disallow: /api/
Disallow: /admin/
"""

ROBOTS_CACHE_CONTROL = "public, max-age=86400"


@limit("browse")
def robots_txt(request):
    response = HttpResponse(ROBOTS_TXT, content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = ROBOTS_CACHE_CONTROL
    return response
