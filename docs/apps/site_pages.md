# site_pages

The site's own pages: the home page, privacy, terms, the staff page, and small tools that don't belong to a domain (the map decoder). Created in RFC-0001 Phase 5.1.

**Owns:** what these pages show. **Does not own:** the skins on the home page (`skins.selectors.home_strips`), the page frame (`templates/base.html`, `templates/partials/`) and skin partials (`skins/partials/`), the map decoder service call (`integrations/map_decoder.py`), the XP calculator (`players`).

## Routes

Names are in the `site_pages` namespace (`app_name` in `site_pages/urls.py`): `{% url 'site_pages:<name>' %}`, `reverse("site_pages:<name>")`.

| Path | Name | View |
|---|---|---|
| `/` | `home` | `views/pages.py: home`, data from `selectors.py: home`: what Bonkverse is, three doors (Skins, Replays, Players), latest replays and the collector countdown from the replay site (cached a minute), new and most favorited skins |
| `/privacy/` | `privacy` | `views/pages.py: privacy` |
| `/terms/` | `terms` | `views/pages.py: terms` |
| `/robots.txt` | `robots_txt` | `views/pages.py: robots_txt`: asks crawlers to skip player subpages, search, login and the APIs; link-preview bots may fetch anything. Changing it: edit `ROBOTS_TXT` |
| `/staff/` | `staff` | `views/pages.py: staff_page`: the team, from `STAFF_MEMBERS` |
| `/tools/map-decode/` | `map_decode_page` | `views/tools.py: map_decode_page` |
| `/api/tools/map-decode/` | `api_map_decode` | `views/tools.py: api_map_decode` (POST `encoded`; 400 / 502 / 503 as in [integrations.md](../architecture/integrations.md)) |

All are rate-limited `browse`, except the decode API (`search`).

## Files

```
site_pages/
  views/pages.py, views/tools.py
  urls.py                         # included at "" from bonk_skin_search/urls.py
  templates/site_pages/           # home, privacy, terms, staff, map_decoder
  static/site_pages/css/          # legal.css (privacy, terms), home.css, map_decoder.css
  static/site_pages/js/           # map_decoder.js
```

No models. The changelog was retired in 5.1 (it had no page and no visible banner); its `Changelog` model and `skins_changelog` table were deleted in 5.1b (`skins/migrations/0029_delete_changelog.py`, rows not kept, owner decision).

## Changing the staff page

Edit `STAFF_MEMBERS` in `views/pages.py`; images are in `static/images/`.
