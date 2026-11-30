"""python manage.py opt_out_player NAME [NAME ...] — hide players who asked.

Opts each named bonk.io player out (players/opt_out.py): their profile shows
as unavailable, they leave search, friend lists and the public API, and
their friend data and worn skin are deleted. Replays are untouched.

Check the person asking owns the account before running this.

    python manage.py opt_out_player "Ycreamster" "Obvious Cream"
    python manage.py opt_out_player --dbid 13134362
    python manage.py opt_out_player --undo "Ycreamster"
    python manage.py opt_out_player --list
"""

from django.core.management.base import BaseCommand, CommandError

from players import opt_out
from players.models import BonkPlayer


class Command(BaseCommand):
    help = "Opt bonk.io players out of Bonkverse profiles (or --undo)."

    def add_arguments(self, parser):
        parser.add_argument("names", nargs="*", help="bonk.io usernames, exactly as spelled.")
        parser.add_argument("--dbid", type=int, action="append", default=[], help="A bonk.io DBID.")
        parser.add_argument("--undo", action="store_true", help="Opt them back in.")
        parser.add_argument("--list", action="store_true", help="List opted-out players.")

    def handle(self, *args, **opts):
        if opts["list"]:
            for p in BonkPlayer.objects.filter(opted_out_at__isnull=False).order_by("username"):
                self.stdout.write(f"{p.username}\t{p.bonk_id or '-'}\t{p.opted_out_at:%Y-%m-%d}")
            return
        if not opts["names"] and not opts["dbid"]:
            raise CommandError("Give at least one name or --dbid.")

        players = []
        for dbid in opts["dbid"]:
            player = BonkPlayer.objects.filter(bonk_id=dbid).first()
            if player is None:
                raise CommandError(f"No player with DBID {dbid}.")
            players.append(player)
        for name in opts["names"]:
            if opts["undo"]:
                found = opt_out.players_named(name)
                if not found:
                    raise CommandError(f"No player named {name!r}.")
                players.extend(found)
            else:
                # Every row with the name (replay copies share it), or a new
                # one for a name only seen in replays.
                players.extend(opt_out.players_named(name) or [opt_out.find_or_create(name)])

        for player in players:
            label = f"{player.username} ({player.bonk_id or 'no DBID'})"
            if opts["undo"]:
                opt_out.opt_in(player)
                self.stdout.write(f"{label}: opted back in.")
            else:
                deleted = opt_out.opt_out(player)
                self.stdout.write(
                    f"{label}: opted out; deleted {deleted['friendships']} friendships "
                    f"and {deleted['friend_count_history']} friend-count rows."
                )
