"""What a refused Wear looks like in the token APIs (BonxBot's /equip,
the Bonkverse extension's wear): one place, so both answer alike.

Owns: turning a skins.wearing refusal into the API's error envelope.
Does not own: the wear itself (skins/wearing.py).
"""

import math

from integrations.bonk_api import AVATAR_UPDATE_SCRIPT, BonkError, rate_limit_cooldowns
from skins.services import wearing

from ..responses import fail


def wear_refused(refusal, account) -> object:
    """A wear that didn't happen, as the API's error."""
    if refusal.kind == wearing.RECONNECT or (
        refusal.kind == wearing.BONK and refusal.result.error == BonkError.TOKEN_REJECTED
    ):
        return fail("not_connected", 409, account=account.username)
    if refusal.kind == wearing.NOT_WEARABLE:
        return fail("not_wearable", 422, detail=refusal.reason)
    if refusal.kind == wearing.IN_PROGRESS:
        return fail("wear_in_progress", 429)
    if refusal.kind == wearing.PAUSED:
        return fail("rate_limited", 503, retry_after=refusal.seconds)
    if refusal.kind == wearing.UNAVAILABLE:
        return fail("unavailable", 502)
    error = refusal.result.error
    if error == BonkError.AVATAR_TOO_BIG:
        return fail("avatar_too_big", 422)
    if error == BonkError.RATE_LIMITED:
        wait = math.ceil(rate_limit_cooldowns.remaining(AVATAR_UPDATE_SCRIPT)) or None
        return fail("rate_limited", 503, retry_after=wait)
    if error == BonkError.UNAVAILABLE:
        return fail("unavailable", 502)
    return fail("rejected", 502)
