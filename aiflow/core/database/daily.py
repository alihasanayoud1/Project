from django.utils.timezone import now
from aiflow.models import DailySummary

def save_daily_summary(user, summary_text: str):
    if not summary_text:
        return  

    today = now().date()
    DailySummary.objects.update_or_create(
        user=user,
        date=today,
        defaults={"summary_text": summary_text}
    )