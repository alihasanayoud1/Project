from django.db import transaction
from django.utils.timezone import now
import logging

from aiflow.models import User, UserActivity, UserProfile
logger = logging.getLogger(__name__)

def get_and_shift_activity(user_id: int):
    user = User.objects.get(id=user_id)
    profile = user.profile

    user_activities = list(UserActivity.objects.filter(profile=profile, active=True).order_by("priority"))
    if not user_activities:
        return None

    first = user_activities[0]
    name = first.activity.name
    description = first.activity.description

    for idx, ua in enumerate(user_activities[1:]):
        ua.priority = idx

    first.priority = len(user_activities) - 1

    UserActivity.objects.bulk_update(user_activities, ["priority"])

    return name, description

def get_user_activities_today(user):
    today = now().date()
    try:
        profile = user.profile
        activities = UserActivity.objects.filter(
            profile=profile,
            created_at__date=today
        )
        if activities.exists():
            names = [ua.activity.name for ua in activities]
            return "Today's activities: " + ", ".join(names)
        
        return ""
    except UserProfile.DoesNotExist:
        return ""
    

def finish_user_assessment(user_id: int):
    try:
        with transaction.atomic():
            logger.info(f"[finish_user_assessment] Starting for user_id={user_id}")

            profile = UserProfile.objects.select_for_update().get(user_id=user_id)

            profile.finished_assessment = True
            profile.save(update_fields=["finished_assessment"])

            updated_count = UserActivity.objects.filter(
                profile=profile,
                activity__name="get to know you",
                active=True
            ).update(active=False)
            
            logger.info(
                f"[finish_user_assessment] Completed for user_id={user_id}, "
                f"deactivated_activities={updated_count}"
            )

            return {
                "status": "success",
                "message": "Assessment finished"
            }

    except UserProfile.DoesNotExist:
        logger.error(f"[finish_user_assessment] UserProfile not found user_id={user_id}")
        return {
            "status": "error",
            "message": "UserProfile not found"
        }

    except Exception as e:
        logger.exception(f"[finish_user_assessment] Unexpected error user_id={user_id}: {str(e)}")
        return {
            "status": "error",
            "message": str(e)
        }