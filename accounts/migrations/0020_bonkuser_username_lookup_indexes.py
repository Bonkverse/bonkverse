"""Indexes for looking site accounts up by name (see
players/migrations/0012_bonkplayer_username_lookup_indexes.py)."""

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models
from django.db.models.functions import Upper


class Migration(migrations.Migration):
    # CREATE INDEX CONCURRENTLY can't run inside a transaction.
    atomic = False

    dependencies = [
        ("accounts", "0019_link_slot_codes"),
    ]

    operations = [
        AddIndexConcurrently(
            model_name="bonkuser",
            index=models.Index(Upper("username"), name="bonkuser_username_upper_idx"),
        ),
        # core.db.folded() compares lower(username COLLATE "C"). Django can't
        # declare this one (Collate must be outermost in an index), so it is
        # plain SQL and not in Meta.indexes.
        migrations.RunSQL(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS bonkuser_username_fold_idx "
            'ON skins_bonkuser (lower(username COLLATE "C"))',
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS bonkuser_username_fold_idx",
        ),
    ]
