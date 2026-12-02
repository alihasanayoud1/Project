import os
from celery import Celery

from chatbot.otel import init_telemetry

DEPLOY = os.getenv("DEPLOY")
if DEPLOY in ["prod", "stg"]:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "chatbot.stg")
else:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "chatbot.local")

init_telemetry()

app = Celery(
    "project",
    include=[
        "aiflow.tasks.analysis",
        "aiflow.tasks.daily_summary",
        "aiflow.tasks.deactive_idle",
        "aiflow.tasks.trait_focus",
        "aiflow.tasks.profile_snapshot",
        "aiflow.tasks.session_close",
    ],
)
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks(lambda: ['aiflow'])
