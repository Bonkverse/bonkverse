# accounts

Signing in to Bonkverse with a bonk.io account. Bonkverse has no passwords of its own: `/login/` sends the bonk.io username and password to bonk.io once, and a successful reply signs the visitor in to their site account (created on first login). RFC-0001 step 5.5 moved this out of `skins/`.

**Owns:** the login and logout pages, the one way any page tries a bonk.io login (`attempt_login`), Bonkverse's limit on wrong passwords, the sentences a player sees when a login is turned down, what a successful login does on our side, `/api/me/`, and `grant_admin`. **Does not own:** the bonk.io calls (`integrations/bonk_api.py`) or bonk.io's own pause after `ratelimited` (the cooldown there), which bonk.io account a browser acts as (`core/bonk/session.py`), the JSON auth guards every app uses (`core/auth_guards.py`), friend storage and syncing (`players`), or wearing a skin (`skins/views/wear.py`, which uses this app's services for its in-page login).

## Routes

Names are in the `accounts` namespace (`app_name` in `accounts/urls.py`): `{% url 'accounts:<name>' %}`, `reverse("accounts:<name>")`.

| Path | Name | What |
|---|---|---|
| `/login/` | `login` | Login page (GET) and bonk.io login (POST, `login` rate tier). Signed out with accounts used here before: "Choose an account" (`?other=1` skips it). `?username=` fills the name; `?add=1` while signed in: "Add account" |
| `/login/forget/` | `forget_known_account` | POST `username`: take it off this browser's "Choose an account" and end its one-click sign-in here |
| `/login/choose/` | `one_click_sign_in` | POST `username`: one-click sign-in from "Choose an account" (ADR 0025); otherwise redirects to the way it last signed in |
| `/accounts/add-used-here/` | `add_used_here` | POST `account` (repeated) + `confirm=on`: add accounts proven on this browser (one-click window, no group) to your group (`used_here.py`, ADR 0025) |
| `/accounts/one-click/remove/` | `remove_one_click_browser` | POST `browser`: Settings, end one-click sign-in for the account in use on that browser |
| `/logout/` | `logout` | POST only, so another site can't sign people out with a link. `scope=this`: only the account in use, switching to another signed in here; `forget=on` (with all): stop trusting this browser |
| `/api/me/` | `api_me` | Who is signed in (the skin editor and the other sites' headers use it), with `accounts`: the person's bonk.io accounts for the switcher, each with its worn-skin `avatar`; 401 when nobody is |
| `/api/me/switch/` | `api_switch_account` | The other sites' switcher: POST JSON `{"account": id}` with the `X-Bonkverse-Switch` header, from an origin in `CORS_ALLOWED_ORIGINS`. Answers like `/api/me/` |
| `/accounts/switch/` | `switch_account` | POST `account`: use another account signed in on this browser |
| `/accounts/remove/` | `remove_account` | POST `account`: take it out of the group (it keeps its own history) |
| `/accounts/main/` | `make_main_account` | POST `account`: make it the group's main |
| `/login/friend/`, `/login/friend/<id>/` | `friend_request_login`, `friend_request_wait` | Removed 2026-11-27: send people to room codes (keeping `add`, the name and `next`) |
| `/login/friend/<id>/status/` | `friend_request_status` | Removed: answers `410` "refused" so an open waiting page says friend requests are gone |
| `/accounts/browsers/remove/` | `remove_trusted_browser` | POST `device`: stop trusting one of the group's browsers (main signed in here) |
| `/accounts/show-on-profiles/` | `show_on_profiles` | POST `show=1/0`: "Also plays as…" on the group's profiles (main signed in here) |
| `/accounts/discord/code/` | `discord_code` | POST: a one-time code for BonxBot's `/connect`, shown once in Settings (main signed in here; ADR 0028) |
| `/accounts/discord/disconnect/` | `discord_disconnect` | POST: unlink the person's Discord account (main signed in here) |
| `/extension/connect/` | `extension_connect` | Connect the Bonkverse extension on this browser: when the account or its group's main is signed in here by its own proof (not a room code alone), the page makes a one-time code on load and hands it to the extension, with no button (ADR 0029) |
| `/extension/connect/code/` | `extension_connect_code` | POST `{account}`, only with the header `X-Bonkverse-Extension: 1`: the extension's background check, with this browser's sign-in cookie; a one-time code under the same rules, or `not_signed_in` (ADR 0029, 2026-11-30) |
| `/accounts/extension/remove/` | `remove_extension_token` | POST: sign one of this account's extensions out (Settings) |

## A person's bonk.io accounts (groups)

RFC-0003 phase 5, [ADR 0023](../adr/0023-account-groups-of-site-accounts.md), `accounts/groups.py`. Each bonk.io account is its own site account (`BonkUser`), with its own profile, favorites, votes, uploads and privacy. An `AccountGroup` ties a person's accounts together:

- **The account in use** is `request.user`. It decides Wear (its link's tokens), upload credit, votes, favorites, and the header on every Bonkverse site (they share the session cookie).
- **Switching** needs no password, but only between accounts signed in on this browser: with their own password (`groups.SIGNED_IN_KEY`), or unlocked by the main (`groups.UNLOCKED_KEY`). The group's other accounts show "Sign in".
- **Friend-request sign-in (phase 6) was removed on 2026-11-27** (ADR 0024): a friend request can't show who started the claim it proves. Accounts that came in that way are left as they are (voting needs a password or room code); old `LinkClaim` rows with `method="friend"` are history.
- **The owner's proof takes an account back** (`sign_in._reclaim`): a password from a friend-request claim or from a room code newer than its last password; a room code from a friend-request claim. Out of its group (if it never used its password), one-click sign-ins ended, other sessions ended on the worker (`tasks.end_other_sessions`), unless its group's main is signed in on that browser or the group trusts it.
- **Room-code sign-in** (ADR 0026, experimental): `/login/room/` (`?add=1` to add). `room_claims.py` opens a hidden bonk.io room through roombot (`integrations/roombot.py`); the person types a code shown only in their browser. Works for any account, on Bonkverse already or not (2026-11-27): it counts like a password (`room_proven_at`, `sign_in.sign_in_by_room_code`), records the room's level for voting (`room_level`), and takes back friend-request-only claims. A code can be relayed, so on an account that has used its password a code opens only that account (no group unlock, can't be added to a group), and a password sign-in takes an account back from a room code newer than its last password (ADR 0026).
- **Only the main unlocks:** a password sign-in to the main unlocks every account in the group on that browser and trusts it (`devices.py`: `TrustedDevice`, cookie `bv_device`, hash only; 90 days from last use). Other accounts open only themselves. Settings lists "Trusted browsers" with Remove (main signed in here); "Sign out of all accounts" has "Also forget this device"; `groups.UnlockedAccountMiddleware` signs out of an unlocked account once its browser isn't trusted.
- **Adding:** "Add account" (`/login/?add=1`) or a Wear popup login with another account joins the group and keeps both signed in. A plain login while signed in replaces the session, so logging in to a friend's account never groups it. An account in another group moves (the password proves who controls it now).
- **Removing:** the account itself, or the main when it's signed in here. Its history goes with it. Two becoming one deletes the group; the main leaving hands main to the next account.
- **Shared:** appearance (`appearance.from_cookies` writes it to every account in the group; a new account takes the group's), one vote per skin (`skins.votes`, via `group_member_ids` and the `account_joined_group` signal), and API keys (`public_api`: listed, revoked and limited per group).
- **Level 5 to vote:** `bonk_level(user)` reads the XP stored at the account's last sign-in.
- **Privacy:** per account; "Apply these to all my accounts" (`players` settings) and "Also plays as…" (`AccountGroup.show_on_profiles`, `/accounts/show-on-profiles/`, `shown_alongside(user)` on profiles) need the main signed in on this browser (`main_signed_in_here`).
- `manage.py group_linked_accounts` (dry run; `--run`) converts site accounts that hold links to several bonk.io accounts, from before groups: each link moves to its own account's site account, all in one group, main = the most recently connected.

## The Bonkverse extension (RFC-0007 phase 3, ADR 0029)

The extension signs in by itself from any bonk.io login on that browser: it sends bonk.io's remember-me token (checked with login_auto.php) or, without "Remember me", the login's session token (checked with one friends.php call, then its `un`/`uid` are trusted) to `POST /api/ext/v1/session/` (`public_api/views/extension.py`). The site finds or makes the account like a password login, keeps the token for Wear and gives the extension its own key (`ExtensionToken`, only a hash stored). With a key, newer bonk.io tokens go to `token/` (the freshest wins; a session token whose `uid` matches is kept without asking bonk.io). The group main's key gets keys for the group's other accounts on the same install (`alt/`, never the reverse). Otherwise the extension asks `/extension/connect/code/` in the background with the browser's cookie, and if that can't help opens `/extension/connect/`, which links by itself when the account or its group's main is signed in here by its own proof; the extension asks for the account playing on bonk.io (`?account=`), and the page offers to sign it in here first when it isn't. A key may read `me/` (with `wear`: "works" or "needs_password"), `wear/` on its account (same limits as Wear) and `signout/`. Signing out (the extension or Settings) holds: neither bonk.io's automatic login nor the main's key signs that install back in until the connect page does, or the player types their bonk.io password (`typed`). Each install sends an `install_id`; signing in again replaces only its own key, at most 20 live keys per account. A link the extension recognizes is left as it is (no password sign-in recorded, imported Discord links stay). The extension only recognizes accounts: it never moves one between groups. Off until the extension ships (`EXTENSION_API_ENABLED`; `staff` opens it to staff accounts only, checked before an account is made).

## Discord (phase 7, ADR 0028)

One Discord account per person, linked with a code from the site: the main, signed in here by its own proof, gets a code in Settings ("Get a code for /connect", 10 minutes, once) and runs `/connect CODE` in BonxBot. BonxBot's API (`/api/bot/discord/…`, `public_api/views/bot.py`) then answers `/whois` (following "Also plays as…"), `/switch` (which account Discord actions use), `/equip` (wear a skin on that account, `skins/wearing.py`, same limits as Wear), the replay feed's list of linked accounts (`discord/linked/`) and unlinking. Changing the main or removing accounts stays on the site.

BonxBot's old links were imported once on 2026-11-28 (`import_bonxbot_links`, `discord_import.py`). At the time it linked 105 accounts for 57 Discord users and left 27 alone; those are in the admin under **Discord import conflicts**, and those people use `/connect`. BonxBot has read only the site since (BonxBot #29; #30 removes its old-table code).

## Public entry points for other apps

`accounts/services.py`:
- `attempt_login(request, username, password, via=...)`: tries the bonk.io login unless a guard on the shared login budget turns it away first (holds, the site-wide wrong-password budget, per-minute caps, one at a time). Every attempt is logged with pseudonyms, never names or IPs.
- `login_failure_message(error, retry_after)`: the sentence for a turned-down login.
- `log_event(user, event_type, skin=None, **metadata)`: the event log (logins, wears, votes, uploads, friend syncs…); never raises. `manage.py analyze_events` reports on it.
- `sign_in(request, result, remember=...)`: logs in the site account, notes in the session which bonk.io account this browser acts as (id, username, active slot; never a token), links it to the BonkPlayer and hands the tokens to the token broker (`bonk_tokens.store_login`; recording the skin the player wears, `players.services.record_worn_skin`), stores Flash friends and queues the friend sync on the worker (`players.services`): from the login answer's own friend list when it has one, else from `friends.php`. Each login logs which (`login answer carried friends` / `carried no friend list`).
- `connect_from_wear(user, result, remember=...)`: after the wear popup's login, links the bonk.io account the player just proved they own (or updates their link) and stores its tokens.
- The token broker (`accounts/bonk_tokens.py`, exported as `usable_bonk_token`, `active_link`, `bonk_connection`, `disconnect_bonk` and the exceptions `ReconnectNeeded`, `TokensPaused`, `TokensUnavailable`): see below.

The wear popup (`/api/bonk/login/`, in `skins`) uses `attempt_login`, `login_failure_message` and `connect_from_wear`.

## How long sign-ins last

Two lifetimes, kept apart (RFC-0003 phase 2):

- **The Bonkverse sign-in** (the Django session): 90 days from the last visit (`SESSION_COOKIE_AGE`). `sessions.SessionRenewalMiddleware` re-saves a signed-in player's session at most once a day, and a login counts as that day's renewal. Browsing, favorites, votes, settings and API keys need nothing more.
- **The bonk.io connection**: the session token bonk.io issued at the latest login, about a day, stored only on the account link. Its own `exp` (`core/bonk/tokens.py`) sets `BonkAccountLink.token_expires_at`; an expired one is never sent to bonk.io. Every login also keeps bonk.io's remember-me token, the Wear token (a password login always asks for one; the extension forwards bonk.io's), and the token broker swaps it for a fresh session token when an action needs one, so the player isn't asked for the password again. The freshest token wins: a login that brings only a session token keeps a stored remember-me token. Settings' "Wear" card says "Wear works" (or until a time) or "needs your password once", with **Forget Wear token** (`remember_status = opted_out`: Bonkverse deletes its copy, never signs it out on bonk.io, and keeps none from any source until **Keep Wear token again**; `players/views.py`). Wear's status shows on Wear itself: the popup asks "To wear on {account}, sign in with its password once" (RFC-0007 phase 3).

## The token broker

`accounts/bonk_tokens.py` is the one place that reads or writes stored bonk.io tokens (RFC-0003 Part 2, [ADR 0022](../adr/0022-remember-me-tokens-and-the-token-broker.md)). `usable_token(link)`:

1. The stored session token while it's good for more than 5 minutes. No bonk.io call.
2. Else, with a remember-me token: `login_auto.php`, one refresh per link at a time (a Redis lock; others wait and use what it stored). Stores the new token, its expiry, the active slot and XP, and queues the friend list from the answer.
3. bonk.io answers `not_found`: the remember-me token is marked revoked and deleted; `ReconnectNeeded` (the password login).
4. bonk.io's login pause is on, or it limits `login_auto.php`: `Paused(seconds)`. During the login pause nothing is sent at all.
5. bonk.io can't be reached: `Unavailable`.

Wear asks again with `force_refresh=True` once if bonk.io refuses a token before its expiry. Nothing refreshes on a schedule. `disconnect(link)` revokes the remember-me token on bonk.io (`login_clearauto.php`, which revokes only that token) and deletes both tokens; the link stays. `manage.py revoke_bonk_remember_tokens --run` does that for every link's remember-me token (the runbook says when).

## How a login works

1. `login_attempts.attempt_login`: checks the per-account and per-visitor holds, calls bonk.io once (`integrations/bonk_api.py`), counts wrong passwords. Why the limit exists: bonk.io limits logins per IP, and Bonkverse's IP is everyone's ([docs/bonk/login-rate-limit.md](../bonk/login-rate-limit.md)).
2. `sign_in.sign_in`: only the session and the site login are required; a failure in a later step is logged and the player stays signed in.
3. `views.login_view`: shows the message, or redirects to `next` (same host only) or My Profile.

A bonk.io name signs in to the site account with the same name (`site_account_for`, capitalization ignored, look-alike letters refused). It never lands in a **staff, superuser or password-holding** site account that isn't linked to that bonk.io account (`ProtectedSiteAccount`, 2026-11-27): anyone can register a free bonk.io name, so an account made with `createsuperuser admin` would otherwise go to whoever owns bonk.io's "admin". Linked means a link to that bonk.io id when the sign-in knows it (a name can change hands; an id can't), else to that name. This covers every way in (password, friend request, room code; BonxBot's collect answers `403 account_protected`). If a real staff member is ever refused (their link row was never written), untick **Staff status** in the admin, let them sign in once with their bonk.io password (that writes the link), then tick it again.

## Choose an account

After signing out, the login page lists the accounts that signed in on this browser, newest first, like Google's chooser (`known_accounts.py`: a signed HttpOnly `bv_known` cookie of names, the way in and when, at most 8, each dropped after 90 days unused; nothing stored on our side).

- **One click** (ADR 0025): an account that proved itself on this browser (password or room code) in the last `ONE_CLICK_SIGN_IN_DAYS` (30) signs straight back in, with no bonk.io call (`devices.remember_sign_in` / `one_click_ids`, `RememberedSignIn`, `sign_in.sign_in_with_one_click`). One-click sign-ins don't extend the window.
- **After that**, it opens the way it last signed in, password or room code (accounts that last used a friend request: room code), with the name filled in.
- **Used on this browser** (`used_here.py`): signed in, accounts proven here within the window and in no group can join your group after you tick them and confirm they're yours, with no password. Offered on "Add a bonk.io account", in Settings, and once after a sign-in (`used_here_offer` context processor, session flag `bv_offer_used_here`).
- Remove takes one off (and ends its one-click here); "Also forget this device" on sign-out clears the list and every one-click here; Settings → "One-click sign-in" lists the account's browsers with Remove.

## Files

```
accounts/
  views.py              # /login/, /logout/, /api/me/
  services.py           # what other apps call
  login_attempts.py     # attempt_login + the wrong-password limit
  login_messages.py     # what a turned-down login says
  bot_check.py          # when a login needs the Turnstile "not a bot" check, and checking it
  sign_in.py            # what a successful login does; connect_from_wear for the wear popup
  bonk_tokens.py        # the token broker: stored bonk.io tokens, refreshed with remember-me
  groups.py             # a person's bonk.io accounts: add, switch, sign out, remove, main
  devices.py            # the device cookie; TrustedDevice (group) and RememberedSignIn (one click)
  known_accounts.py     # "Choose an account": the bv_known cookie
  used_here.py          # add accounts used on this browser to your group
  link_claims.py        # what claims share: per-name limit, name checks, ClaimProblem
  discord_link.py       # the Discord link: /connect codes, whois, switch (ADR 0028)
  extension.py          # the extension's keys: bonk.io token exchange, newer tokens, alts' keys, connect codes, me (ADR 0029)
  discord_import.py     # once: BonxBot's links into groups (import_bonxbot_links)
  retire_friend_requests.py  # one-off: take back what friend requests gave (ADR 0024)
  tasks.py              # end_other_sessions
  context_processors.py # viewer_accounts: the header's account switcher
  sessions.py           # 90-day sign-ins, renewed at most once a day
  forms.py              # LoginForm (username and password never stripped)
  models.py             # BonkUser (AUTH_USER_MODEL), BonkAccountLink, UserEvent
  admin.py              # site accounts in /admin/
  templates/accounts/login.html, choose_account.html, _chooser_identity.html, _used_here.html, _used_here_offer.html
  static/accounts/js/login.js   # keeps Login off until a wait ends; one submit per click
  events.py             # log_event: the event log (UserEvent)
  management/commands/grant_admin.py, reencrypt_bonk_tokens.py,
                        # revoke_bonk_remember_tokens.py, group_linked_accounts.py,
                        # analyze_events.py
```

## Models

| Model | Table | What |
|---|---|---|
| `BonkUser` | `skins_bonkuser` (+ `skins_bonkuser_groups`, `skins_bonkuser_user_permissions`) | The site account: `AUTH_USER_MODEL`, a bonk.io username, no usable password (sign-in is through bonk.io). Admin: `/admin/accounts/bonkuser/` |
| `AccountGroup` | `accounts_accountgroup` | A person's bonk.io accounts: `main`, `show_on_profiles` ("Also plays as…"), and `BonkUser.account_group` / `joined_group_at` on each member. Never one member (groups.py deletes it) |
| `LinkClaim` | `accounts_linkclaim` | A sign-in claim, now always a room code (`method="room"`; `"friend"` rows are history): `name`/`name_key`, `purpose` (sign_in/add), `requested_by`, `status`, `started_at`/`expires_at`, `bonk_name`/`bonk_level` when proven, `room_id`, `wrong_codes` |
| `DiscordLink` | `accounts_discordlink` | A person's Discord account (ADR 0028): `discord_user_id` (unique), `discord_name`, `account` (the anchor, the main when linked; the person is its group), `active` (which account Discord actions use; unset = the main), `source` (connect/import). One per person |
| `DiscordImportConflict` | `accounts_discordimportconflict` | A BonxBot link the import left alone (ADR 0028): `discord_user_id`, `bonk_username`, `reason` (needs_connect, other_discord, staff_account, invalid_name), `site_account`, `resolved_at` (admin action "Mark resolved") |
| `DiscordConnectCode` | `accounts_discordconnectcode` | A one-time `/connect` code: `account`, `code_hash` (HMAC), `expires_at` (10 min), `used_at` |
| `ExtensionToken` | `accounts_extensiontoken` | The extension's key for an account (ADR 0029): `user`, `token_hash` (SHA-256), `source` (bonk_remember: any bonk.io token / site_connect / from_main), `label` (rough browser name), `install_id` (the extension's id for its install), `signed_out` (the person signed that install out), `created_at`, `last_used_at`, `revoked_at` |
| `ExtensionConnectCode` | `accounts_extensionconnectcode` | A one-time code from the connect page: `account`, `code_hash` (HMAC), `expires_at` (10 min), `used_at` |
| `TrustedDevice` | `accounts_trusteddevice` | A browser where the group's main signed in: `group`, `device_hash` (SHA-256 of the `bv_device` cookie), `label`, `created_at`, `last_used_at` |
| `UserEvent` | `skins_userevent` | The event log: one row per thing a person (or the site for them) did. Written only by `log_event`. Moved from `skins` in 5.6c, no data moved (`accounts.0003`, `skins.0035`) |
| `BonkAccountLink` | `skins_bonkaccountlink` | A site account ↔ a `players.BonkPlayer`, with the bonk.io session token from the latest login, encrypted (`encrypt_token()` / `bonk_token()`, [ADR 0016](../adr/0016-bonk-tokens-encrypted-at-rest.md)), when it stops being usable (`token_expires_at`, from the token's `exp`; `bonk_token()` returns None after it) the account's active slot (`active_slot`), and bonk.io's remember-me token (the Wear token), encrypted the same way (`remember_token_encrypted`, `remember_token()`; `remember_status`: none, active, revoked, or opted_out after "Forget Wear token"; `last_refreshed_at`) |

It moved here from `skins/` in step 5.5 without moving data (migrations `accounts.0001` and `skins.0033`, both state-only). It keeps its table, and its constraint and index names (they come from the table name). Since 5.5b the token is encrypted with `BONK_TOKEN_KEYS` (`core/token_crypto.py`); `manage.py reencrypt_bonk_tokens` re-encrypts every stored copy after a key change.

`BonkUser` moved here in step 5.5c, also without moving data, and `AUTH_USER_MODEL` is now `accounts.BonkUser`. Django doesn't support switching that setting, so the move pins the old migrations to `skins.bonkuser` and creates the model in `accounts.0001`'s state; [ADR 0017](../adr/0017-user-model-moved-by-pinning-history.md) explains how, and the runbook has the rollback.

## Staff: bonk.io token check

`/staff/bonk-token-check/` (staff only, `accounts/token_check.py`): paste a bonk.io session token from your own browser; the server uses it once for friends.php (not a login) and says whether bonk.io accepted it from Bonkverse's IP. The token is never stored, logged or shown back. It answers whether the extension can use session tokens from logins without "Remember me" (RFC-0007 phase 3 rework).
