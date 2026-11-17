from django.shortcuts import get_object_or_404
from django.contrib.auth.models import User
from aiflow.models import UserProfile
from channels.db import database_sync_to_async
from django.utils.timezone import now
import json
import logging
logger = logging.getLogger(__name__)

def get_user_conclusion(user_id: int) -> str:
    user = get_object_or_404(User, id=user_id)
    profile = getattr(user, "profile", None)

    friendly_message = ("There’s nothing available for you at the moment, but I'm here whenever you need anything")
    if not profile:
        return friendly_message

    if not profile.conclusion:
        return friendly_message

    return profile.conclusion

@database_sync_to_async
def get_user_profile(user: User):
    try:
        return UserProfile.objects.get(user=user)
    except UserProfile.DoesNotExist:
        return None

@database_sync_to_async
def save_user_mind_state(
    user: User,
    mind_state: str,
    evidence: str,
    history_item: dict
):
    profile, _ = UserProfile.objects.get_or_create(user=user)

    profile.user_mind_state = mind_state
    profile.user_mind_evidence = evidence

    history = profile.user_mind_history or []

    history.append(history_item)
    profile.user_mind_history = history[-50:]

    profile.save()

    return {
        "user_mind_state": profile.user_mind_state,
        "user_mind_evidence": profile.user_mind_evidence,
        "user_mind_history_count": len(profile.user_mind_history)
    }

@database_sync_to_async
def get_user_mind_state(user_id):
    try:
        profile = UserProfile.objects.get(user_id=user_id)

        return {
            "user_mind_state": profile.user_mind_state,
            "user_mind_evidence": profile.user_mind_evidence
        }

    except UserProfile.DoesNotExist:
        return {
            "user_mind_state": None,
            "user_mind_evidence": None
        }

@database_sync_to_async
def clear_user_mind_history(user: User):
    try:
        profile = UserProfile.objects.get(user=user)

        profile.user_mind_history = []
        profile.user_mind_evidence = None
        profile.user_mind_state = None

        profile.save()

        return True

    except UserProfile.DoesNotExist:
        return False
    
def update_user_profile_from_tonemind(user, response_data):
    """
    Sync Tone Mind analysis into UserProfile
    """
    response_data = json.loads(response_data) if isinstance(response_data, str) else response_data


    if not isinstance(response_data, dict):
        logger.info("Invalid Tone Mind response format")
        return

    result = response_data.get("result", {})
    percentages = response_data.get("percentage", {})

    dominant_style = result.get("dominant_style")
    confidence = result.get("confidence")

    if not dominant_style:
        return

    dominant_style = dominant_style.lower()

    profile, _ = user.profile.__class__.objects.get_or_create(user=user)

    profile.user_mind_state = dominant_style

    profile.user_mind_evidence = (
        f"Detected as {dominant_style} "
        f"with confidence {confidence}%"
    )

    history_item = {
        "state": dominant_style,
        "confidence": confidence,
        "scores": percentages,
        "created_at": now().isoformat(),
    }

    history = profile.user_mind_history or []
    history.append(history_item)

    profile.user_mind_history = history[-20:]

    profile.save(
        update_fields=[
            "user_mind_state",
            "user_mind_evidence",
            "user_mind_history",
        ]
    )

from aiflow.models import UserProfile
from asgiref.sync import sync_to_async

@sync_to_async
def update_user_profile_trait_focus(
    user: User,
    trait_keys: list[str],
) -> bool:
    """
    Update user profile with latest trait focus.
    """
    try:
        profile, _ = UserProfile.objects.get_or_create(user=user)

        profile.trait_focus = trait_keys
        profile.llm_trait_focus_complete = True
        profile.save()
        return True

    except Exception as e:
        logger.error("update_user_profile_trait_focus failed: %s", e)
        return False
    
@sync_to_async
def update_user_profile_missing_trait_focus(
    user: User,
    trait_keys: list[str],
) -> bool:
    """
    Update user profile with latest trait focus.
    """
    try:
        profile, _ = UserProfile.objects.get_or_create(user=user)

        profile.missing_trait_focus = trait_keys
        profile.save()
        return True

    except Exception as e:
        logger.error("update_user_profile_trait_focus failed: %s", e)
        return False
    
@sync_to_async
def get_user_profile_trait_focus_data(user_id) -> dict:
    try:
        user =User.objects.get(id=user_id)
        profile, _ = UserProfile.objects.get_or_create(user=user)

        return {
            "trait_focus": profile.trait_focus or [],
            "full_trait_map": {
                key: "selected"
                for key in (profile.trait_focus or [])
            },
            "ready_for_prompt": True
        }

    except Exception as e:
        logger.error(
            "get_user_profile_trait_focus_data failed: %s",
            e
        )
        return {
            "trait_focus": [],
            "full_trait_map": {},
            "ready_for_prompt": False
        }
    
@sync_to_async
def get_user_profile_missing_trait_focus_data(user_id) -> dict:
    try:
        user =User.objects.get(id=user_id)
        profile, _ = UserProfile.objects.get_or_create(user=user)

        return {"missing_trait_focus": profile.missing_trait_focus or [],}

    except Exception as e:
        logger.error("get_user_profile_trait_focus_data failed: %s",e)
        
        return {"missing_trait_focus": [],}