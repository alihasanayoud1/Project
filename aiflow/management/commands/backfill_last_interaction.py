from django.core.management.base import BaseCommand
from django.db.models import Max
from aiflow.models import UserSession, History
from django.utils import timezone
from datetime import timedelta

class Command(BaseCommand):
    help = "Backfill last_interaction for old sessions"

    def handle(self, *args, **kwargs):
        sessions = UserSession.objects.all()

        history_map = (History.objects.values('session').annotate(last_history=Max('created_at')))
        history_dict = {h['session']: h['last_history'] for h in history_map}
        updated = 0

        for session in sessions:
            last_interaction = history_dict.get(session.id) or session.created_at
            session.last_interaction = last_interaction
            delta_old= session.last_interaction - session.created_at
            delta = session.last_interaction - session.created_at
            
            session.real_duration = timedelta(seconds=round(delta.total_seconds(), 2))
            session.duration = timedelta(seconds=round(delta_old.total_seconds(), 2))
            session.save(update_fields=['last_interaction','duration','real_duration'])
            updated += 1

        self.stdout.write(self.style.SUCCESS(f"Updated {updated} sessions"))