import logging
from django.contrib.auth.models import User
from aiflow.models import Emotion, UserSession, History
from django.utils import timezone

logger = logging.getLogger(__name__)

def classify_emotion(emotion_type: str) -> str:
    positive_emotions = ["Happy", "Surprise"]
    negative_emotions = ["Sad", "Angry", "Fear", "Disgust"]
    neutral_emotions = ["Neutral"]

    if emotion_type in positive_emotions:
        return "positive"
    elif emotion_type in negative_emotions:
        return "negative"
    elif emotion_type in neutral_emotions:
        return "neutral"
    return "neutral"


def detect_emotion_pattern(
    user_id: int,
    session_id: str,
    emotion_class: str,
    threshold: int = 4
    ) -> bool:
    # Neutral streaks aren't an actionable signal — most of a normal
    # conversation is neutral, so treating 4-in-a-row as a trigger would fire
    # constantly for no real reason. There's also no prompt template for it
    # in get_emotion_prompt(), so letting this through used to fail silently
    # downstream in send_emotion_prompt(). Short-circuit here instead.
    # if emotion_class == "neutral":

    #     return False

    try:
        session = UserSession.objects.get(session_key=session_id)

        last_emotions = list(
            Emotion.objects.filter(
                user_id=user_id,
                session=session,
            )
            .order_by("-captured_at")[:threshold]
        )

        # Not enough emotion snapshots yet
        if len(last_emotions) < threshold:
            return False

        # All latest emotions must have the same emotion class
        return all(
            emotion.emotion_class == emotion_class
            for emotion in last_emotions
        )

    except UserSession.DoesNotExist:
        logger.warning(f"Session not found: {session_id}")
        return False

    except Exception as e:
        logger.error(
            f"Error detecting emotion pattern: "
            f"user_id={user_id}, session_id={session_id}, "
            f"error={str(e)}"
        )
        return False



def has_asked_about_emotion_class(user_id: int, session_id: str, emotion_class: str) -> bool:
    try:
        session = UserSession.objects.get(session_key=session_id)
        # Once per session for any class: a positive prompt also blocks a
        # later negative one, and vice versa.
        return History.objects.filter(
            user_id=user_id,
            session=session,
            is_emotion_prompt=True,
        ).exists()
    except UserSession.DoesNotExist:
        return False


def get_emotion_prompt(emotion_class: str) -> str:
    prompts = {
        "positive": "I notice you seem really engaged and positive about this topic. What's making it so interesting to you?",
        "negative": "I'm sensing some frustration or concern. Would you like to talk about what's bothering you?",
    }
    return prompts.get(emotion_class, "")


def link_user_response_to_emotion(user_id: int, session_id: str, feedback_history_id: int) -> bool:
    try:
        session = UserSession.objects.get(session_key=session_id)
        feedback_history = History.objects.get(id=feedback_history_id)

        last_emotion_prompt = History.objects.filter(
            user_id=user_id,
            session=session,
            is_emotion_prompt=True,
        ).order_by("-created_at").first()

        if not last_emotion_prompt:
            return False

        if last_emotion_prompt.created_at >= feedback_history.created_at:
            logger.warning(
                f"Emotion prompt is newer than feedback: user_id={user_id}, "
                f"prompt_id={last_emotion_prompt.id}, feedback_id={feedback_history_id}"
            )
            return False

        emotion_class = last_emotion_prompt.emotion_class_prompted

        emotions_to_link = Emotion.objects.filter(
            user_id=user_id,
            session=session,
            emotion_class=emotion_class,
            user_feedback_message__isnull=True,
        ).order_by("-created_at")[:3]

        for emotion in emotions_to_link:
            emotion.user_feedback_message = feedback_history
            emotion.save()

        logger.info(
            f"Linked {emotions_to_link.count()} emotions to feedback: "
            f"user_id={user_id}, emotion_class={emotion_class}, feedback_id={feedback_history_id}"
        )

        return True

    except UserSession.DoesNotExist:
        logger.warning(f"Session not found: {session_id}")
        return False
    except History.DoesNotExist:
        logger.warning(f"Feedback history not found: {feedback_history_id}")
        return False
    except Exception as e:
        logger.error(f"Error linking emotion feedback: {str(e)}")
        return False


def send_emotion_prompt(user_id: int, session_id: str, emotion_class: str) -> tuple[bool, int, str]:
    try:
        session = UserSession.objects.get(session_key=session_id)
        prompt = get_emotion_prompt(emotion_class)

        if not prompt:
            return False, None, None

        history = History.objects.create(
            user_id=user_id,
            session=session,
            user_text="",
            assistant_text=prompt,
            agent_name="emotion_detector",
            is_emotion_prompt=True,
            emotion_class_prompted=emotion_class,
            created_at=timezone.now(),
        )

        logger.info(
            f"Created emotion prompt message: user_id={user_id}, session_id={session_id}, "
            f"emotion_class={emotion_class}, history_id={history.id}"
        )

        return True, history.id, prompt

    except UserSession.DoesNotExist:
        logger.warning(f"Session not found: {session_id}")
        return False, None, None
    except Exception as e:
        logger.error(f"Error sending emotion prompt: {str(e)}")
        return False, None, None