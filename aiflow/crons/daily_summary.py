import logging

from django.contrib.auth import get_user_model
from django.db import connections

from aiflow.core.database import (
    create_log,
    get_user_activities_today,
    get_user_summary_today,
    save_daily_summary,
)
from aiflow.workflow.agents.base.summary import Summary

logger = logging.getLogger(__name__)
User = get_user_model()


def daily_summary_job():
    try:
        logger.info("CRON daily_summary_job started")
        users = list(User.objects.all())
        summarizer = Summary()

        for user in users:
            try:
                activities_text = get_user_activities_today(user)
                sessions_text = get_user_summary_today(user)

                if activities_text:
                    sessions_text = activities_text + "\n\n" + sessions_text

                summary_text = summarizer.create_summary(sessions_text) if sessions_text else None
                if summary_text:
                    save_daily_summary(user, summary_text)
                    logger.info("Daily summary generated for user %s", user.id)

            except Exception as exc:
                logger.warning("Daily summary failed for user %s: %s", user.id, exc)

        logger.info("CRON daily_summary_job finished")
        create_log(
            session_key=None,
            input_data=None,
            output_data={"output": "Daily summary Finished "},
            log_type="CRON",
            name="Daily Summary",
        )

    except Exception as exc:
        logger.warning("Daily summary CRON failed: %s", exc)
        create_log(
            session_key=None,
            input_data=None,
            output_data={"error": str(exc)},
            log_type="CRON_ERROR",
            name="Daily Summary",
        )
        
    finally:
        connections.close_all()
