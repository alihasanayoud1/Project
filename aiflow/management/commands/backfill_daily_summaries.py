import logging
from collections import defaultdict
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.contrib.auth import get_user_model
from django.db import connections
from django.db.models.functions import TruncDate
from django.utils.timezone import localdate

from aiflow.models import (
    DailySummary,
    History,
)

from aiflow.core.database import (
    create_log,
)

from aiflow.workflow.agents.base.summary import Summary

logger = logging.getLogger(__name__)
User = get_user_model()


class Command(BaseCommand):
    help = "Generate missing daily summaries for historical days"

    def handle(self, *args, **kwargs):
        try:
            logger.info("BACKFILL daily summaries started")
            summarizer = Summary()
            users = User.objects.all()

            for user in users:
                try:
                    self.stdout.write(f"Processing user {user.id}")
                    history_dates = (
                        History.objects
                        .filter(user=user)
                        .annotate(day=TruncDate("created_at"))
                        .values_list("day", flat=True)
                        .distinct()
                    )

                    for day in history_dates:
                        exists = DailySummary.objects.filter(
                            user=user,
                            date=day
                        ).exists()

                        if exists:
                            continue

                        histories = (
                            History.objects
                            .filter(
                                user=user,
                                created_at__date=day
                            )
                            .order_by("created_at")
                        )

                        sessions_text = []

                        for h in histories:
                            if h.user_text:
                                sessions_text.append(
                                    f"User: {h.user_text}"
                                )

                            if h.assistant_text:
                                sessions_text.append(
                                    f"Assistant: {h.assistant_text}"
                                )

                        final_text = "\n".join(sessions_text)

                        if not final_text.strip():
                            continue

                        try:
                            summary_text = summarizer.create_summary(final_text)

                            if summary_text:
                                DailySummary.objects.create(
                                    user=user,
                                    date=day,
                                    summary_text=summary_text
                                )

                                logger.info(
                                    "Summary created user=%s day=%s",
                                    user.id,
                                    day
                                )

                        except Exception as exc:
                            logger.warning(
                                "Failed summary user=%s day=%s error=%s",
                                user.id,
                                day,
                                exc
                            )

                except Exception as exc:
                    logger.warning(
                        "Failed processing user %s: %s",
                        user.id,
                        exc
                    )

            logger.info("BACKFILL daily summaries finished")

            create_log(
                session_key=None,
                input_data=None,
                output_data={"output": "Backfill Daily Summary Finished"},
                log_type="COMMAND_DAILY_SUMMARY",
                name="Backfill Daily Summary",
            )

        except Exception as exc:
            logger.warning("Backfill daily summaries failed: %s", exc)

            create_log(
                session_key=None,
                input_data=None,
                output_data={"error": str(exc)},
                log_type="COMMAND_ERROR",
                name="Backfill Daily Summary",
            )

        finally:
            connections.close_all()
