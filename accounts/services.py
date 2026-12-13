"""What other apps may call in accounts.

- `attempt_login(request, username, password, via=...)`: the one way to try a
  bonk.io login, with Bonkverse's limit on wrong passwords (login_attempts.py).
- `bot_check_site_key(request)`: the Turnstile site key when this visitor's
  next login must pass the "not a bot" check, else None (bot_check.py).
- `login_failure_message(error, retry_after)`: the sentence a player sees
  when that login is turned down (login_messages.py).
- `sign_in(request, result)`: everything a successful login does on our side
  (sign_in.py).
- `log_event(user, event_type, skin=None, **metadata)`: write to the event log
  (events.py); every app records what people do through it.
- `account_rows(request)`: the signed-in person's bonk.io accounts (their
  group), for the settings page (groups.py).
- `group_member_ids(user)`, `bonk_level(user)`, `voting_standing(user)`, `main_signed_in_here(request)`,
  `shown_alongside(user)`, `set_group_shown_on_profiles(request, show)`: what
  other apps need from groups (one vote per group, level 5 to vote, privacy
  "apply to all", "Also plays as…").
- `connect_from_wear(user, result)`: after the Wear popup's
  login, link that bonk.io account with its new tokens (sign_in.py).
- The token broker (bonk_tokens.py), the only way to get a stored bonk.io
  token: `active_link(request)`, `usable_bonk_token(link, force_refresh=...)`,
  `remember_bonk_slot(link, slot, code)` (a Wear's code in its slot)
  raising `ReconnectNeeded`, `TokensPaused` or `TokensUnavailable`;
  `forget_wear_token(link)` / `keep_wear_token_again(link)` (Settings);
  `bonk_connection(link)` for display.
- `site_account_for(username, bonk_id=None)` (raises `ProtectedSiteAccount`
  for a staff/admin site account not linked to that bonk.io account): the
  site account for a bonk.io name, made if
  it doesn't exist yet, exactly as first sign-in makes it (sign_in.py). For
  BonxBot, which verifies players itself (public_api/views/bot.py).
- The Discord link (discord_link.py, ADR 0028): `discord_settings(request)`
  for Settings; for BonxBot's API `connect_discord(discord_id, code, name)`,
  `discord_whois(discord_id, viewer_discord_id=...)`,
  `discord_whois_account(username)`, `switch_discord_account(discord_id,
  username)`, `disconnect_discord(discord_id)`, raising `DiscordLinkProblem`;
  `discord_account(discord_id)`, the account Discord actions use (/equip).

The in-page login on wear (skins/views/wear.py) uses the first two; it only
refreshes the bonk.io token for a player who is already signed in.
"""

from .bot_check import site_key_if_wanted as bot_check_site_key
from .groups import accounts_for as account_rows
from .groups import NotAllowed as GroupActionNotAllowed
from .groups import bonk_level, main_signed_in_here, shown_alongside, voting_standing
from .groups import member_ids as group_member_ids
from .signals import account_joined_group
from .groups import show_on_profiles as set_group_shown_on_profiles
from .groups import one_click_browsers, trusted_browsers
from .events import log_event
from .login_attempts import attempt_login
from .login_messages import login_failure_message
from .bonk_tokens import Paused as TokensPaused
from .bonk_tokens import ReconnectNeeded
from .bonk_tokens import Unavailable as TokensUnavailable
from .bonk_tokens import active_link
from .bonk_tokens import link_for_account as bonk_link_for_account
from .bonk_tokens import connection as bonk_connection
from .bonk_tokens import forget_wear_token, keep_wear_token_again
from .bonk_tokens import usable_token as usable_bonk_token
from .bonk_tokens import remember_slot as remember_bonk_slot
from .sign_in import ProtectedSiteAccount, connect_from_wear, sign_in, site_account_for
from .used_here import rows as used_here_rows

# The Bonkverse extension's sign-in (RFC-0007 phase 3, ADR 0029).
from .extension import ExtensionProblem
from .extension import authenticate as authenticate_extension
from .extension import open_to as extension_open_to
from .extension import exchange_remember_token, exchange_session_token
from .extension import key_for_alt as extension_key_for_alt
from .extension import store_tokens as store_extension_tokens
from .extension import make_connect_code as make_extension_code
from .extension import me as extension_me
from .extension import redeem_connect_code as redeem_extension_code
from .extension import revoke as revoke_extension
from .extension import revoke_from_settings as remove_extension
from .extension import settings_card as extension_settings

# Discord link (RFC-0003 phase 7, ADR 0028): Settings and BonxBot's API.
from .discord_link import LinkProblem as DiscordLinkProblem
from .discord_link import connect as connect_discord
from .discord_link import discord_account
from .discord_link import disconnect as disconnect_discord
from .discord_link import linked_accounts as discord_linked_accounts
from .discord_link import settings_card as discord_settings
from .discord_link import switch as switch_discord_account
from .discord_link import whois as discord_whois
from .discord_link import whois_account as discord_whois_account

__all__ = [
    "attempt_login",
    "bot_check_site_key",
    "log_event",
    "login_failure_message",
    "ReconnectNeeded",
    "TokensPaused",
    "TokensUnavailable",
    "active_link",
    "bonk_connection",
    "GroupActionNotAllowed",
    "account_joined_group",
    "account_rows",
    "bonk_level",
    "group_member_ids",
    "main_signed_in_here",
    "voting_standing",
    "set_group_shown_on_profiles",
    "shown_alongside",
    "trusted_browsers",
    "one_click_browsers",
    "used_here_rows",
    "connect_from_wear",
    "forget_wear_token",
    "keep_wear_token_again",
    "usable_bonk_token",
    "remember_bonk_slot",
    "sign_in",
    "site_account_for",
    "ProtectedSiteAccount",
    "DiscordLinkProblem",
    "connect_discord",
    "discord_account",
    "bonk_link_for_account",
    "disconnect_discord",
    "discord_settings",
    "discord_linked_accounts",
    "switch_discord_account",
    "discord_whois",
    "discord_whois_account",
    "ExtensionProblem",
    "authenticate_extension",
    "extension_open_to",
    "exchange_remember_token",
    "exchange_session_token",
    "extension_key_for_alt",
    "store_extension_tokens",
    "make_extension_code",
    "extension_me",
    "redeem_extension_code",
    "revoke_extension",
    "remove_extension",
    "extension_settings",
]
