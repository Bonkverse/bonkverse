# ADR 0029: The extension signs in with bonk.io's remember-me token or a code from the site

**Status:** accepted, 2026-11-29 (owner). RFC-0007 phase 3, PR 1 (site).
The extension side is PR 2; "Continue as" on the login page is PR 3. Off
until the extension ships (`EXTENSION_API_ENABLED`; `staff` turns it on for
staff accounts only, to try it on the live site first).

**Context.** The Bonkverse extension runs on bonk.io and needs to know whose
Bonkverse account it plays for (stats now, uploads in phase 5, Wear). A
player shouldn't have to learn anything new: most are already signed in on
bonk.io with "remember me", and bonk.io's remember-me token proves the
account as well as a password does (login_auto.php names its owner).

**Decision.**

- **Automatic.** The extension reads bonk.io's `rememberToken` cookie (an
  isolated content script; page scripts never see it) and sends it once to
  `POST /api/ext/v1/session/`. The site checks it with login_auto.php
  (doesn't count toward bonk.io's login limit, doesn't rotate the token;
  nothing is sent during a login pause), finds or makes the site account as
  a password login does (`site_account_for`; staff and password-holding
  accounts are protected), links it to the bonk.io account and keeps the
  remember-me token for Wear through the token broker (ADR 0022).
- **Otherwise, connect on the site.** `/extension/connect/` (signed in by the
  account's own proof: a room code alone doesn't count, ADR 0026) makes a
  one-time code: 8 characters, 10 minutes, once, stored as an HMAC, a new
  one cancels the last (the Discord link's rules, ADR 0028). The page hands
  it to the extension's content script on bonkverse.io with `postMessage`
  (this window only); it's never shown to type. The extension redeems it at
  `POST /api/ext/v1/connect/`.
- **The key.** Either way the extension gets its own key (`bvx_` + 32 random
  bytes), shown once; only its SHA-256 is stored (`ExtensionToken`, with
  how it was made, a rough browser name, created and last used). Requests
  send it as `Authorization: Bearer`. The background script calls with the
  extension's host permission: no cookies or CSRF involved. (Only
  Bonkverse's own sites get CORS headers, as for every route; a key is
  needed anyway.) A key unused for 90 days stops working. The extension
  sends a random id it keeps for its install; the same install signing in
  again replaces its own old key, never another device's.
- **What a key may do** (owner): `GET me/` (the account, whether Wear can
  use it, and the person's other accounts only where the site shows them:
  to the main, or when the group shows "Also plays as…"), `POST wear/` (a Bonkverse skin on that
  account, with its stored bonk.io token, the site's Wear code and the same
  per-account limits as Wear and BonxBot's /equip), `POST signout/`.
  Settings lists the account's extensions and signs any of them out.
- **The extension only recognizes the account** (owner, 2026-11-29). Its
  remember-me sign-in isn't recorded as a password sign-in and never moves
  an account between groups or takes one back from a group it joined by
  room code: that stays with a sign-in on the site, where the browser can
  be recognized as the group's own. So it can't pull a person's own
  room-code alt out of their group.
- **Wear consent.** The remember-me token is kept for Wear on a new link
  or one that already keeps one; where the player has a link without one
  (they didn't keep Wear connected, or turned it off) the extension doesn't
  turn it back on.
- **Signing out holds.** The extension's sign-out and Settings' "Sign out"
  mark that install (`signed_out`, by its `install_id`, for a year): the
  extension there can't sign back in with the remember-me token
  (`signed_out` 403, checked before bonk.io is asked) until the connect page
  does, or the person types their bonk.io password with "Remember me" (the
  extension sends `typed: true` for a token from login_legacy.php's answer;
  bonk's automatic login and stored tokens never count). The install id comes from the extension, so this stops the
  extension signing in again by itself, not someone with the browser who
  resets it (see Consequences). The extension
  remembers the sign-out and stops calling `session/` (each call costs a
  login_auto.php call before the site knows whose token it is). An account
  keeps at most 20 live keys (signing in past that ends the oldest; idle
  keys end first); ended keys are cleared after 90 days, but a sign-out
  mark stays until that install signs in through the connect page.
- **Rate limits.** `extension_signin` (30 an hour per IP) for making keys;
  `extension_signin_all` (1200 an hour for the whole site, counted only for
  well-formed `session/` calls just before bonk.io; `busy` 503 when spent),
  so junk from many IPs can't spend the login_auto.php budget and pause
  Wear and the friend sign-in. It is an availability trade-off, not a junk
  filter: a well-formed fake token still costs one unit, and spending the
  cap only stops new automatic sign-ins for up to an hour (keys already
  made, Wear, and the connect page keep working). bonk.io's token format
  isn't documented well enough to filter further; `extension` (120 a minute per IP) for the
  rest; wears count per account.

**Consequences.**

- Most players are connected without doing anything; the rest press one
  button on bonkverse.io.
- A stolen key works until it's signed out in Settings (or sits unused for
  90 days), like a stolen remember-me token works on bonk.io until that
  player logs out there. Someone holding the browser itself can still clear
  the extension and sign in again with bonk.io's remember-me token, as they
  could on bonk.io; logging out on bonk.io ends that token. Keys don't end with other events (a Wear
  disconnect, a group change): they identify the account, nothing more.
- The key can identify the account and wear skins; it can't sign in to the
  site, change groups or read anything private.
- A remember-me token reaches Bonkverse only from the player's own browser,
  through the extension they installed, and is kept encrypted (ADR 0016).
- "Continue as {name}" on the login page (PR 3) will use these keys to sign
  in on the site with one click; that sign-in decides about groups.
