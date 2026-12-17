"""Indexes for looking players up by name, built without locking the table.

Before these, `username__iexact` and core.db.folded() lookups on
skins_bonkplayer read every row: ~50-170 ms each, millions of times a day
from profile pages and skin avatars (2026-12 BonkverseDB CPU spike).
"""

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models
from django.db.models.functions import Upper


class Migration(migrations.Migration):
    # CREATE INDEX CONCURRENTLY can't run inside a transaction.
    atomic = False

    dependencies = [
        ("players", "0011_profile_skin_slots"),
    ]

    operations = [
        AddIndexConcurrently(
            model_name="bonkplayer",
            index=models.Index(Upper("username"), name="bonkplayer_username_upper_idx"),
        ),
        # core.db.folded() compares lower(username COLLATE "C"). Django can't
        # declare this one (Collate must be outermost in an index), so it is
        # plain SQL and not in Meta.indexes.
        migrations.RunSQL(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS bonkplayer_username_fold_idx "
            'ON skins_bonkplayer (lower(username COLLATE "C"))',
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS bonkplayer_username_fold_idx",
        ),
    ]
