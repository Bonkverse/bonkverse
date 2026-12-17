# 2026-12-17: Crawlers on player pages and full-table name lookups

**Impact:** the site got slower from early November on. BonkverseDB CPU went
from ~0.03 vCPU to 1–2.5 vCPU, all day, and the Railway bill for Nov 23 – Dec
23 ran about twice the cycle before (CPU $2.33 → $27, almost all the database).
**Fixed in:** this PR (indexes, robots.txt).

## What happened

- Crawlers found the player profiles. Each of ~185k players has eight
  crawlable URLs: the profile, six tabs, `skin.png` and `skin-thumb.png`.
- By mid-December it was ~739k requests a day, and 711k of them were
  `/player/*`. The main sources were:
  - Applebot (~84k a day)
  - a scraper on 43.172.x / 43.173.x that rotates fake Chrome user agents (~300k a day)
  - meta-webindexer, SemrushBot, Amzn-SearchBot and Claude-SearchBot
- There was no robots.txt (first noted 11-10).
- Every one of those requests looked players up by name, and no index could
  serve the lookup:
  - `username__iexact` compiles to `UPPER(username::text) = UPPER(%s)`.
  - `core.db.folded()` compiles to `lower(username COLLATE "C")`.
  - The plain `username` indexes match neither.
- So `bonk_players_named` (every profile tab, via `profile_base`) and
  `worn_skins` (every skin avatar and friend card) read all of
  `skins_bonkplayer`, at 50–170 ms a query.
- pg_stat_statements showed these as the top ~11 statements, about 20,000
  minutes of database time since 2026-10-22, and 59M sequential scans of the
  table.
- Request volume and database CPU rose and fell together: peaks on 11-25 and
  11-27, then a climb from 12-11.

## What changed

- Expression indexes for both lookups, on `skins_bonkplayer` and
  `skins_bonkuser`. They are built `CONCURRENTLY`, so the tables aren't locked:
  - players `0012`: `UPPER(username)` and `lower(username COLLATE "C")`
  - accounts `0020`: the same two on `skins_bonkuser`
  - With 185k rows, a 3-name avatar lookup goes from a 22 ms sequential scan
    to 0.06 ms.
- `tests/test_username_lookup_indexes.py` fails if either lookup style stops
  using an index.
- `/robots.txt` (`site_pages.views.pages.ROBOTS_TXT`):
  - It asks crawlers to skip player subpages and avatars, search, login,
    settings and the APIs, with a crawl delay.
  - Profiles, skins and media stay crawlable.
  - Link-preview bots (Discord, Slack, ...) may fetch anything.
  - It blocks nothing: BonxBot, the extension, the replay site and other API
    clients don't read it.

## Still open

- The 43.172.0.0/15 scraper ignores robots.txt. It needs a Cloudflare WAF or
  rate-limit rule (see the [runbook](../operations/runbook.md#someone-is-scraping-or-flooding)).
- Anonymous `/player/*` HTML isn't cached anywhere.

## Lessons

- An index on a column doesn't help a lookup on a function of that column.
  Any new name lookup should use one of the two indexed forms
  (`__iexact` or `core.db.folded()`).
- Watch request volume per path, not just totals. The rise showed in Railway's
  HTTP logs weeks before the bill did.
