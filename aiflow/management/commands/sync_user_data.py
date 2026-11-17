from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from aiflow.core.database.user_data import sync_user, user_data_change
from aiflow.models import UserDataActor

User = get_user_model()


class Command(BaseCommand):
    help = (
        "Mirror entity memory, KPI results, goals/challenges and smart events into "
        "UserData. Safe to re-run: unchanged items write nothing, changed ones add a version."
    )

    def add_arguments(self, parser):
        parser.add_argument("--user-id", type=int, help="Sync one user ID.")

    def handle(self, *args, **options):
        users = User.objects.order_by("pk")
        if options["user_id"] is not None:
            users = users.filter(pk=options["user_id"])
            if not users.exists():
                raise CommandError(f"User {options['user_id']} does not exist.")

        synced = failed = 0
        for user_id in users.values_list("pk", flat=True).iterator():
            try:
                with user_data_change(changed_by=UserDataActor.SYSTEM, reason="sync_user_data command"):
                    sync_user(user_id)
                synced += 1
            except Exception as exc:
                failed += 1
                self.stderr.write(f"user {user_id}: {exc}")

        self.stdout.write(self.style.SUCCESS(f"Synced {synced} user(s), {failed} failed."))
