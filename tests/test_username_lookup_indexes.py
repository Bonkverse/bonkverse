"""Name lookups must use an index, not read every player.

Profile tabs and skin avatars look players and accounts up by name with
`username__iexact` (UPPER) and core.db.folded() (lower COLLATE "C"). Without
the expression indexes from players 0012 / accounts 0020 each lookup read the
whole skins_bonkplayer table, millions of times a day (2026-12 DB CPU spike).
"""

import pytest
from django.contrib.auth import get_user_model

from core.db import folded
from players.models import BonkPlayer


def _plan(queryset):
    # enable_seqscan off: on a near-empty test table the planner would pick a
    # seq scan anyway; this asks only whether an index *can* serve the query.
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL enable_seqscan = off")
    return queryset.explain()


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize("model", [BonkPlayer, get_user_model()])
def test_iexact_name_lookup_uses_an_index(model):
    plan = _plan(model.objects.filter(username__iexact="Someone"))
    assert "username_upper_idx" in plan, plan


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize("model", [BonkPlayer, get_user_model()])
def test_folded_name_lookup_uses_an_index(model):
    qs = model.objects.annotate(fname=folded("username")).filter(fname__in=["someone", "other"])
    plan = _plan(qs)
    assert "username_fold_idx" in plan, plan
