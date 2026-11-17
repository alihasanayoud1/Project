# from django.core.management.base import BaseCommand
# from django.db.models import Count
# from aiflow.models import UserSession

# class Command(BaseCommand):
#     help = "Reset all sessions to False, then mark sessions with >3 history entries as ready"

#     def handle(self, *args, **kwargs):
#         reset_count = UserSession.objects.update(
#             is_ready_for_analysis=False
#         )

#         sessions_to_update = (
#             UserSession.objects.annotate(history_count=Count('history'))
#             .filter(history_count__gt=3)
#         )
#         updated_count = sessions_to_update.update(is_ready_for_analysis=True)

#         self.stdout.write(self.style.SUCCESS(
#             f"Reset {reset_count} sessions to False and updated {updated_count} sessions as ready for analysis"
#         ))