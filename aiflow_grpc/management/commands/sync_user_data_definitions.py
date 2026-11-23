from django.core.management.base import BaseCommand

from aiflow.core.database.user_data_definitions import sync_user_data_definitions


class Command(BaseCommand):
    help = ("Add the missing user data definitions (entity schema fields, user-model types, profile blocks) "
            "and refresh their metadata. Edited descriptions and priorities are kept.")

    def handle(self, *args, **options):
        counts = sync_user_data_definitions()
        self.stdout.write(self.style.SUCCESS(f"Created {counts['created']}, updated {counts['updated']}."))
