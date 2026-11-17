from django.core.management.base import BaseCommand
from aiflow.models import UserSession, SessionStatus
from datetime import datetime

class Command(BaseCommand):
    help = "Archive all UserSessions before spesific time"

    def handle(self, *args, **kwargs):
        start_of = datetime(2025, 12, 1)

        sessions_to_archive = UserSession.objects.filter(
            created_at__lt=start_of
        ).exclude(status=SessionStatus.ARCHIVE)

        count = sessions_to_archive.update(status=SessionStatus.ARCHIVE)

        self.stdout.write(
            self.style.SUCCESS(f"Archived {count} sessions before {start_of.date()}")
        )