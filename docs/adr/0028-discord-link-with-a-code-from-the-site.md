# ADR 0028: Discord is linked with a code from the site

**Status:** accepted, 2026-11-28 (owner). RFC-0003 phase 7, PR 1. Done the
same day: the import ran, BonxBot switched to the site (BonxBot #29; #30
removes its old-table code) and `DISCORD_CONNECT_ENABLED` is on. BonxBot's friend-request `/link` is gone.

**Context.** BonxBot links a Discord user to bonk.io accounts with a friend
request to the bot account, the same weakness Bonkverse removed from its own
sign-in ([ADR 0024](0024-friend-request-sign-in.md), "Removed"): a friend
request can't show who started the claim. Phase 7 makes the site the single
source of links, so Discord needs a way in that proves the person.

**Decision.**

- **A code from the site.** The group's main, signed in on that browser by
  its own proof (`groups.main_signed_in_here`: a sign-in by room code alone
  doesn't count, [ADR 0026](0026-room-code-sign-in.md)), presses "Get a code
  for /connect" in Settings. The code (8 characters, `ABCD-2345`) is good
  for 10 minutes, once, and stored as an HMAC (`DiscordConnectCode`); a new
  code cancels the last. BonxBot's `/connect CODE` sends it with the Discord
  user's id and name. The person who made the code is already signed in, so
  this works for every account, including ones a room code can't add.
- **One Discord account per person** (`DiscordLink`, anchored to the main;
  the person is that account's group). Linking another replaces it (logged
  as `discord_replaced`, a trail if someone else used your code); a Discord
  account linked again moves to whoever linked it last. The link moves with
  the main when the main changes; if the account it hangs on leaves its
  group, the link ends (it can't tell which side is the person) and they
  `/connect` again. An account joining a group that has a link drops its
  own. Unlinking (from Settings or Discord) also cancels any code still out.
  Locks are taken person first, then codes, everywhere.
- **What Discord may do:** `/whois`, `/switch` (which of the person's
  accounts Discord actions use, `DiscordLink.active`, the main by default),
  unlink Discord, and `/equip`: wear a Bonkverse skin on that account with
  its stored bonk.io token (`POST discord/<id>/equip/`, phase 7 PR 1b). It runs the site's own wear code (`skins/wearing.py`: one wear at a
  time per account, one token refresh) and counts against the same
  per-account `wear_burst` / `wear` limits; an account not connected for
  Wear answers `not_connected` (connect it on the site). **Changing the main or removing
  accounts stays on the site** (owner), where the main must be signed in;
  BonxBot's `/setmain` and `/unlink` will point there.
- **`/whois` follows "Also plays as…"** (owner): the person sees all their
  accounts and which one Discord uses; others see the main, plus the rest
  only when the group shows them. A lookup by account name answers only for
  a main (or ungrouped account) unless the group shows its accounts, and
  otherwise looks exactly like "not linked".
- **The bot API** (`/api/bot/discord/…`, BonxBot's token): `connect/`,
  `<id>/?viewer=<id>`, `by-account/<name>/`, `<id>/switch/`,
  `<id>/disconnect/`, `<id>/equip/`, and `linked/` (for the replay feed:
  every account a lookup by name would show, with its Discord user).
- **Staff** see and can remove links in the admin; nobody adds them there.
- **The Settings card is off** (`DISCORD_CONNECT_ENABLED`) until BonxBot's
  `/connect` uses the site (PR 3), so nobody makes a code for a command that
  doesn't exist yet. The bot API works either way.
- A code dies when its maker's group changes (an account joins or leaves,
  or the main changes), so it can't land in a different person.

**The import (phase 7, PR 2).** `manage.py import_bonxbot_links`
(`accounts/discord_import.py`) reads BonxBot's `discord_bonk_accounts` once.
For each Discord user not already linked on the site: names new to the site
get a site account (as BonxBot's collect does); the usable ones join one
group under BonxBot's main (else the oldest) and are linked
(`source=import`). Left alone and recorded for staff
(`DiscordImportConflict`, admin): an account its owner proved on the site,
or whose person has a proven account (`needs_connect`); a person linked to
another Discord user (`other_discord`); a staff or admin account; a name
bonk.io can't have. `--dry-run` runs it all inside a transaction and rolls
back. Only the listed accounts move: other members of their old groups stay.
A real run takes one transaction per Discord user (a failure skips that
person only), then sweeps away any imported link whose person someone proved
during the run. Imported links stay second-class: when an owner later proves
the account on the site (password or room code), its imported link ends and
the account leaves the group the import made (`end_imported_link`; the
import's accounts have no bonk.io link, so `sign_in._reclaim` can't see
them). `/connect` links stay, and `/connect` marks that Discord user's own
conflicts resolved.

**Consequences.**

- BonxBot's existing links come over in PR 2 (import, owner: "fully", as
  real links for Discord features), with one guard: an imported link never
  merges, moves or takes over a site account its owner proved on the site
  (password or room code); those need `/connect`. Conflicts go to a staff
  page.
- Until BonxBot switches over (PR 3), its own table still decides Discord
  features; the site's links are unused by it.
- A code is a bearer secret for 10 minutes: the page says never to give it
  to anyone. Someone who got one could link their Discord to your accounts
  for `/switch` and `/equip` (Wear on your account) until you unlink in
  Settings; they couldn't sign in on the site with it.
