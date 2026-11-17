# aiflow/tasks/trait_focus.py
import asyncio
import logging
from celery import shared_task
from django.db import connections
from django.contrib.auth.models import User
from aiflow.core.managers.longterm_goals_flow import refresh_goal_challenges

logger = logging.getLogger(__name__)

def get_users_ready_for_trait_processing():
    return (
        User.objects
        .filter(
            profile__primary_trait_focus_complete=True,
            profile__llm_trait_focus_complete=False,
        )
        .select_related("profile")
    )

def _process_user(user_id: int, profiling_json: dict) -> bool:
    from aiflow.core.managers.trait_focus import select_and_apply_trait_focus
    try:
        result = asyncio.run(select_and_apply_trait_focus(user_id, profiling_json))

    except Exception as e:
        logger.warning("trait_focus failed user=%s: %s", user_id, e)
        return False

    if not result:
        logger.info("trait_focus skipped user=%s", user_id)
        return False

    logger.info("trait_focus success user=%s", user_id)
    return True

@shared_task
def select_trait_focus_for_users():
    logger.info("CRON trait_focus started")

    succeeded = 0
    skipped = 0
    failed = 0

    try:
        users = get_users_ready_for_trait_processing()
        for user in users:
            user_id = user.id

            try:
                from aiflow.core.database import get_latest_analysis
                profiling_json = get_latest_analysis(user_id, "Goals Challenges", from_date=None, return_all=True)
                profiling_json_new=[p.response2 for p in profiling_json if p.response2]
                profiling_json= refresh_goal_challenges(user_id, profiling_json_new[0] if profiling_json_new else {})
                
                if not profiling_json:
                    logger.info("No profiling analysis found for user=%s, skipping trait focus", user_id)
                    skipped += 1
                    continue

            except Exception as e:
                logger.warning("Goals_Challenges analysis retrieval failed user=%s: %s", user_id, e)
                failed += 1
                continue

            ok = _process_user(user_id, profiling_json)
            if ok:
                succeeded += 1
            else:
                skipped += 1

        summary = {
            "succeeded": succeeded,
            "skipped": skipped,
            "failed": failed,
            "total": succeeded + skipped + failed,
        }

        logger.info("CRON trait_focus finished: %s", summary)

    except Exception as exc:
        logger.warning("CRON trait_focus crashed: %s", exc)

    finally:
        connections.close_all()