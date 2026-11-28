"""Bring BonxBot's Discord links onto the site, once (accounts/discord_import.py,
ADR 0028). Run on the bonkverse service:

    python manage.py import_bonxbot_links --dry-run   # counts only, writes nothing
    python manage.py import_bonxbot_links

Links never go into a site account its owner proved on the site; those, and
any other link it leaves alone, are listed for staff in the admin ("Discord
import conflicts"). The BonxBot database URL comes from BONXBOT_DATABASE_URL
(the Bonx DB service's connection URL; --database-url also works but puts it
in your shell history). The connection is read-only.
Safe to run again. Prints counts, never names.
"""

import os

from django.core.management.base import BaseCommand, CommandError

from accounts.discord_import import import_links
from integrations.bonxbot_db import BonxBotDB


class Command(BaseCommand):
    help = "Import BonxBot's Discord links into site groups (RFC-0003 phase 7)."

    def add_arguments(self, parser):
        parser.add_argument("--database-url", default=os.getenv("BONXBOT_DATABASE_URL", ""))
        parser.add_argument("--dry-run", action="store_true", help="Count only; write nothing.")

    def handle(self, *args, database_url, dry_run, **options):
        if not database_url:
            raise CommandError("Pass --database-url or set BONXBOT_DATABASE_URL.")
        db = BonxBotDB(database_url).read_only()
        try:
            rows = db.links()
        finally:
            db.close()
        counts = import_links(rows, dry_run=dry_run)
        self.stdout.write(f"bonxbot links read: {len(rows)}")
        for key in sorted(counts):
            self.stdout.write(f"{key}: {counts[key]}")
        if dry_run:
            self.stdout.write("dry run: nothing was written")
