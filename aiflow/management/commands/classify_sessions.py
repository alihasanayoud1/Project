from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from aiflow.core.managers.classification import classify_session_sync
from aiflow.models import UserSession

class Command(BaseCommand):
    help = "Classify stored sessions into the category taxonomy"

    def add_arguments(self, parser):
        parser.add_argument('--since', type=int, default=None, help='Only sessions created in the last N days')
        parser.add_argument('--limit', type=int, default=None, help='Maximum number of sessions to process')
        parser.add_argument('--force', action='store_true', help='Re-classify sessions that already have categories')

    def handle(self, *args, **kwargs):
        sessions = UserSession.objects.order_by('-created_at')

        since_days = kwargs['since']
        if since_days:
            sessions = sessions.filter(created_at__gte=timezone.now() - timedelta(days=since_days))

        limit = kwargs['limit']
        if limit:
            sessions = sessions[:limit]

        classified = 0
        skipped = 0

        for session_key in sessions.values_list('session_key', flat=True):
            if classify_session_sync(session_key, force=kwargs['force']):
                classified += 1
                self.stdout.write(self.style.SUCCESS(f"Classified: {session_key}"))
            else:
                skipped += 1

        self.stdout.write(self.style.SUCCESS(f"\nDone. Classified {classified}, skipped {skipped}"))
