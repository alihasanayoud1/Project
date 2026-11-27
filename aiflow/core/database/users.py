from django.contrib.auth.models import User
from aiflow.models import UserProfile
from rest_framework.authtoken.models import Token
from aiflow.models import UserEntityMemory
from channels.db import database_sync_to_async
import logging
from zoneinfo import ZoneInfo, available_timezones  
from django.db import IntegrityError, transaction
from collections import defaultdict
from aiflow.models import UserSession, SessionStatus
from aiflow.consumers.utils.ws_auth import get_user_from_redis
from channels.db import database_sync_to_async
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User
from django.db import transaction
from django.utils.crypto import get_random_string

User = get_user_model()

@database_sync_to_async
def fetch_history(session_key: str):
    from aiflow.models import History, UserSession
    try:
        session_obj = UserSession.objects.get(session_key=session_key)
    except UserSession.DoesNotExist:
        return None, []
    
    mesaages_text = ""
    histories = History.objects.filter(session=session_obj,is_harmful=False).order_by("created_at")
    
    messages_list = [
        {
            "user_text": h.user_text,
            "assistant_text": h.assistant_text,
            "agent_name": h.agent_name,
            "user_audio_length": h.user_audio_length,
            "created_at": h.created_at.isoformat() if h.created_at else None
        }
        for h in histories
    ]

    
    for msg in messages_list[1:]:
        mesaages_text += f"User: {msg['user_text']}\nAssistant: {msg['assistant_text']}\n\n"


    return mesaages_text, messages_list  

logger = logging.getLogger(__name__)
def build_conversation(messages):
    conversation = []
    
    for msg in messages:
        if isinstance(msg, dict):
            user_text = msg.get("user_text", "")
            assistant_text = msg.get("assistant_text", "")
            user_audio_length = msg.get("user_audio_length", 0)

        elif isinstance(msg, (list, tuple)):
            user_text = msg[0] if len(msg) > 0 else ""
            assistant_text = msg[1] if len(msg) > 1 else ""
            user_audio_length = msg[2] if len(msg) > 2 else 0
        else:
            continue

        conversation.append(f"User: {user_text}")
        conversation.append(f"Assistant: {assistant_text}")
        if user_audio_length:
            conversation.append(f"User Audio Length: {user_audio_length}")
        else:
            # Text chat turns (and typed voice turns) have no audio; give the
            # analysis a text measure instead of a misleading 0.
            conversation.append(f"User Message Length (words): {len((user_text or '').split())}")

    return conversation


@database_sync_to_async
def get_or_create_user(user_id: int, token: str = None):
    redis_data = get_user_from_redis(token) if token else None

    print("=========== Redis Data =======")
    print(redis_data)
    print("==============================")

    defaults = {
        "username": f"user_{user_id}",
        "email": "",
        "first_name": "",
        "last_name": ""
    }

    full_name = None
    user_timezone = None

    if redis_data:
        defaults["username"] = redis_data.get("user_name") or redis_data.get("email") or defaults["username"]
        defaults["email"] = redis_data.get("email") or ""
        full_name = redis_data.get("full_name")

        raw_tz = redis_data.get("timezone")
        if raw_tz and raw_tz in available_timezones():
            user_timezone = raw_tz


        if full_name:
            parts = full_name.strip().split()
            defaults["first_name"] = parts[0] if len(parts) > 0 else ""
            defaults["last_name"] = " ".join(parts[1:]) if len(parts) > 1 else ""

    def anonymize_user(user):
        unique_suffix = str(user.id or get_random_string(6))

        user.username = f"deleted_{unique_suffix}"
        user.email = f"deleted_{unique_suffix}@deleted.local"
        user.first_name = ""
        user.last_name = ""
        user.is_active = False

        random_password = get_random_string(32)
        user.set_password(random_password)

        user.save()

    def create_or_get_by_id():
        try:
            with transaction.atomic():
                return User.objects.create(id=user_id, **defaults), True
        except IntegrityError:
            return User.objects.get(id=user_id), False

    with transaction.atomic():
        user_by_id = User.objects.filter(id=user_id).first()
        user_by_username = User.objects.filter(username=defaults["username"]).first()

        user_obj = None
        created = False

        if user_by_username and user_by_username.id != user_id:
            anonymize_user(user_by_username)

            user_obj, just_created = create_or_get_by_id()
            if just_created:
                # Logins are validated against the backend; a guessable
                # password here would let anyone sign in to the dashboard.
                user_obj.set_unusable_password()
                user_obj.save()
            created = True

        elif user_by_id:
            user_obj = user_by_id

        else:
            user_obj, just_created = create_or_get_by_id()
            if just_created:
                # Logins are validated against the backend; a guessable
                # password here would let anyone sign in to the dashboard.
                user_obj.set_unusable_password()
                user_obj.save()
            created = True

        updated = False
        if redis_data:
            for field, value in {
                "username": defaults["username"],
                "email": defaults["email"],
                "first_name": defaults["first_name"],
                "last_name": defaults["last_name"],
            }.items():
                if value and getattr(user_obj, field) != value:
                    setattr(user_obj, field, value)
                    updated = True

            if updated:
                user_obj.save()

        if user_timezone:
            profile, profile_created = UserProfile.objects.get_or_create(
                user=user_obj,
                defaults={"timezone": user_timezone}
            )
            if not profile_created and profile.timezone != user_timezone:
                profile.timezone = user_timezone
                profile.save(update_fields=["timezone"])

        has_sessions = UserSession.objects.filter(user=user_obj).exists()
        if not has_sessions:
            created = True

        return created, user_obj

def get_sessions_grouped_by_user():
    from aiflow.models import History

    user_data = defaultdict(lambda: {"sessions": [], "conversations": []})
    sessions = list(
        UserSession.objects
        .filter(
            is_analyses=False,
            is_ready_for_analysis=True,
            status__in=[SessionStatus.FINISHED, SessionStatus.INACTIVE],
            user__isnull=False,
        )
        .select_related("user")
    )
    if not sessions:
        return user_data

    histories = (
        History.objects
        .filter(session_id__in=[session.id for session in sessions], is_harmful=False)
        .order_by("session_id", "created_at")
    )

    messages_by_session = defaultdict(list)
    for h in histories:
        messages_by_session[h.session_id].append({
            "user_text": h.user_text,
            "assistant_text": h.assistant_text,
            "agent_name": h.agent_name,
            "user_audio_length": h.user_audio_length,
            "created_at": h.created_at.isoformat() if h.created_at else None,
        })

    for session in sessions:
        try:
            messages = messages_by_session.get(session.id, [])[1:]
            if not messages:
                continue

            conversation = build_conversation(messages)
            if conversation:
                user_data[session.user]["sessions"].append(session)
                user_data[session.user]["conversations"].extend(conversation)

        except Exception:
            logger.warning(f"History fetch failed for session {session.session_key}")

    return user_data


def get_session_analysis_data(session_key: str):
    """Single-session version of ``get_sessions_grouped_by_user``.

    Returns ``{user: {"sessions": [session], "conversations": [...]}}`` for one
    closed, ready session not yet analysed at close, or an empty dict otherwise.
    Uses ``is_session_analyses`` (not ``is_analyses``) so the nightly cron
    still picks the session up afterwards.
    """
    from aiflow.models import History

    session = (
        UserSession.objects
        .filter(
            session_key=session_key,
            is_session_analyses=False,
            is_ready_for_analysis=True,
            status__in=[SessionStatus.FINISHED, SessionStatus.INACTIVE],
            user__isnull=False,
        )
        .select_related("user")
        .first()
    )
    if session is None:
        return {}

    histories = (
        History.objects
        .filter(session_id=session.id, is_harmful=False)
        .order_by("created_at")
        .values("user_text", "assistant_text", "user_audio_length")
    )
    # The first turn is the synthetic opening; skip it like the batch path does.
    messages = list(histories)[1:]
    if not messages:
        return {}

    conversation = build_conversation(messages)
    if not conversation:
        return {}

    return {session.user: {"sessions": [session], "conversations": conversation}}


def delete_user(data):
    user = User.objects.filter(id=data["user_id"]).first()

    if not user:
        return {
            "status": "error",
            "message": "User not found",
            "data": None
        }

    if user.is_staff or user.is_superuser:
        return {
            "status": "error",
            "message": "Cannot delete admin user",
            "data": None
        }

    user_id = user.id
    user.delete()

    return {
        "status": "deleted",
        "message": "User deleted successfully",
        "data": {
            "user_id": user_id
        }
    }


def update_user(data):
    user = User.objects.filter(id=data["user_id"]).first()

    if not user:
        return {
            "status": "error",
            "message": "User not found",
            "data": None
        }

    changed = False

    if data.get("username"):
        if User.objects.exclude(id=user.id).filter(username=data["username"]).exists():
            return {
                "status": "error",
                "message": "Username already exists",
                "data": None
            }
        user.username = data["username"]
        changed = True

    if "email" in data:
        user.email = data["email"]
        changed = True

    if data.get("password"):
        user.set_password(data["password"])
        changed = True

    # An update with nothing to change (the backend sends only user_id) is a
    # no-op, not an error.
    if changed:
        user.save()

    return {
        "status": "updated",
        "message": "User updated successfully",
        "data": {
            "user_id": user.id
        }
    }


def create_user(data):
    user_id = data["user_id"]

    user = User.objects.filter(id=user_id).first()
    if user:
        return {
            "status": "exists",
            "message": "User already exists",
            "data": {
                "user_id": user.id
            }
        }

    # Same default as get_or_create_user; the real username is filled in from
    # the login data on the user's first session. A username taken by another
    # id falls back to the default instead of answering with that other user.
    default_username = f"user_{user_id}"
    username = data.get("username") or default_username
    if User.objects.filter(username=username).exists():
        username = default_username
        if User.objects.filter(username=username).exists():
            return {
                "error": "username_conflict",
                "status": "error",
                "message": f"Username {username} belongs to another user",
                "data": None
            }

    user = User(
        id=user_id,
        username=username,
        email=data.get("email") or ""
    )

    # Chat never authenticates these users by password (logins are validated
    # against the backend), so none is needed.
    if data.get("password"):
        user.set_password(data["password"])
    else:
        user.set_unusable_password()

    try:
        with transaction.atomic():
            user.save(force_insert=True)
    except IntegrityError:
        if not User.objects.filter(id=user_id).exists():
            return {
                "error": "integrity_error",
                "status": "error",
                "message": "Could not create user",
                "data": None
            }
        # Created at the same moment by a first chat session.
        return {
            "status": "exists",
            "message": "User already exists",
            "data": {
                "user_id": user_id
            }
        }

    Token.objects.filter(user=user).delete()
    token_value = data.get("token")

    if token_value:
        Token.objects.create(
            user=user,
            key=token_value
        )

    return {
        "status": "created",
        "message": "User created successfully",
        "data": {
            "user_id": user.id,
            "token": token_value
        }
    }

def get_user_by_identifier(user_id_str: int):
    
    try:
        return User.objects.get(id=user_id_str)
    except User.DoesNotExist:
        logger.error("User not found: %s", user_id_str)
        return None