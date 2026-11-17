from django.core.management.base import BaseCommand
from aiflow.models import UserSession
from datetime import timedelta

class Command(BaseCommand):
    help = "Backfill real_duration for sessions"

    def handle(self, *args, **kwargs):
        sessions = UserSession.objects.all()

        updated = 0

        for session in sessions:
            if not session.last_interaction or not session.created_at:
                continue

            last_act = session.last_interaction or session.created_at
            dis_act = session.disactivate_at or session.created_at

            delta = last_act - session.created_at
            delta_new = dis_act - session.created_at
            
            session.real_duration = timedelta(seconds=round(delta.total_seconds(), 2))
            session.duration = timedelta(seconds=round(delta_new.total_seconds(), 2))
            session.save(update_fields=['real_duration','duration'])
            updated += 1

        self.stdout.write(self.style.SUCCESS(f"Updated {updated} sessions"))