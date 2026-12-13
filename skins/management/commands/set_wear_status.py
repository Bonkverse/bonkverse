"""Fill in each skin's wear status and shape count (RFC-0005 2D).

Usage:
    python manage.py set_wear_status --dry-run   # count what would change
    python manage.py set_wear_status             # fill in skins that have none
    python manage.py set_wear_status --all       # work every skin out again

Skins saved since these fields were added have them already (Skin.save);
this fills in the ones from before, in batches, so it's safe to stop and
re-run. A code that isn't a skin stays empty.
"""

from collections import Counter

from django.core.management.base import BaseCommand

from skins.models import Skin, wear_fields

BATCH = 1000


class Command(BaseCommand):
    help = "Fill Skin.wear_status and Skin.layer_count from each skin's code."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="count, write nothing")
        parser.add_argument("--all", action="store_true", help="redo skins that have a status too")

    def handle(self, *args, dry_run, all, **options):
        qs = Skin.objects.exclude(skin_code__isnull=True).exclude(skin_code="")
        if not all:
            qs = qs.filter(wear_status__isnull=True)
        counts = Counter()
        last = 0
        while True:
            batch = list(qs.filter(id__gt=last).order_by("id").only("id", "skin_code")[:BATCH])
            if not batch:
                break
            last = batch[-1].id
            for skin in batch:
                skin.wear_status, skin.layer_count = wear_fields(skin.skin_code)
                counts[skin.wear_status or "not a skin"] += 1
            if not dry_run:
                Skin.objects.bulk_update(batch, ["wear_status", "layer_count"])
            self.stdout.write(f"  …up to skin {last}")
        verb = "Would set" if dry_run else "Set"
        self.stdout.write(f"{verb} {sum(counts.values())} skin(s).")
        for key, count in sorted(counts.items()):
            self.stdout.write(f"  {key}: {count}")
        if dry_run:
            self.stdout.write("Dry run: nothing changed. Re-run without --dry-run to write.")
