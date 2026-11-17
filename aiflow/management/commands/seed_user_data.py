import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from aiflow.core.database.entitys import save_user_entities
from aiflow.core.database.user_data import sync_user, user_data_change
from aiflow.models import (
    EventStatus,
    KpiResult,
    SmartEvent,
    UserDataActor,
    UserEntityMemory,
    UserProfile,
)

User = get_user_model()

# Fixed namespace so re-running updates the same dummy events instead of adding new ones.
_SEED_NAMESPACE = uuid.UUID("5b0c6a52-3f1e-4c55-9a4e-2d6f1c7e8a90")
_TYPES = ("entity_memory", "kpi_result", "goal_challenge", "smart_event")

DUMMY_ENTITIES = {
    "identity": {"preferred_name": "Sam", "age": 30},
    "professional": {"job": "Product designer", "company": "Acme", "skills": ["Figma", "user research"]},
    "education": {"degree": "BSc", "field_of_study": "Computer science"},
    "location": {"country": "Syria", "city": "Damascus"},
    "personal": {"marital_status": "single", "family": "lives with parents"},
    "lifestyle": {"physical_activity": "walks 30 minutes daily", "sleep": "sleeps around midnight"},
    "goals": {"main": "build a steady evening routine"},
    "interests": {"hobbies": ["reading", "learning languages"]},
    "preferences": {"language": "en", "technical_level": "beginner"},
    "constraints": {"schedule": "busy on weekdays until 6pm"},
}


def _insight(title, trend="STABLE", score=2, confidence=70):
    return {
        "title": title,
        "score": score,
        "evidence": [f"Dummy evidence for: {title}"],
        "frequency": "MODERATE",
        "confidence": confidence,
        "trend": trend,
        "summary": f"Dummy summary for: {title}",
    }


DUMMY_GOAL_CHALLENGES = {
    "goals": {
        "explicitGoals": [_insight("Build a steady evening routine", "NEW")],
        "shortTermGoals": [_insight("Sleep before 11pm this week", "INCREASING")],
        "longTermGoals": [_insight("Become a senior designer")],
    },
    "challenges": {
        "internalBarriers": [_insight("Procrastinates on hard tasks")],
        "externalConstraints": [_insight("Long working hours", "INCREASING")],
    },
    "signals": {
        "motivations": [_insight("Wants more energy for family")],
        "emotions": [_insight("Feels stressed at the end of the day", "DECLINING")],
    },
}


def _dummy_kpi():
    return {
        "bilateral_brain_functioning": {"status": "bilateral_functioning", "inDesiredRange": True},
        "integrative_reasoning": {"status": "rational_dominant", "inDesiredRange": False},
        "grounded_mindset": {"status": "grounded", "inDesiredRange": True},
        "evolving_awareness": {"status": "low_self_awareness", "inDesiredRange": False},
        "movement_rest": {"status": "balanced", "inDesiredRange": True},
        "neuroplasticity_score": {"status": "developing", "score": 55},
    }


def _dummy_events(now):
    return [
        {
            "event_type": "TASK",
            "status": EventStatus.PENDING,
            "execute_at": now + timedelta(hours=2),
            "payload": {"raw": "Review the evening routine"},
            "recurrence_key": "evening_routine",
        },
        {
            "event_type": "EVENT",
            "status": EventStatus.SCHEDULED,
            "execute_at": now + timedelta(days=1),
            "payload": {"raw": "Morning walk"},
            "recurrence_key": "morning_walk",
        },
        {
            "event_type": "EVENT",
            "status": EventStatus.COMPLETED,
            "execute_at": now - timedelta(days=1),
            "payload": {"raw": "Call the clinic"},
            "outcome": "Booked an appointment for next week.",
        },
    ]


class Command(BaseCommand):
    help = (
        "Fallback test data: fill one user's entity memory, KPI result, goals/challenges "
        "and smart events with dummy values. By default only empty types are filled; "
        "use --force to write them anyway. UserData is synced through the usual signals."
    )

    def add_arguments(self, parser):
        parser.add_argument("--user-id", required=True, type=int, help="Target user ID.")
        parser.add_argument(
            "--types", nargs="+", choices=_TYPES, default=list(_TYPES),
            help="Types to seed (default: all).",
        )
        parser.add_argument(
            "--force", action="store_true",
            help="Seed a type even if the user already has data for it. Entity facts are "
                 "merged, goals/challenges are replaced, today's KPI result is overwritten.",
        )

    def handle(self, *args, **options):
        user = User.objects.filter(pk=options["user_id"]).first()
        if user is None:
            raise CommandError(f"User {options['user_id']} does not exist.")

        force = options["force"]
        seeded, skipped = [], []
        with transaction.atomic(), user_data_change(
            changed_by=UserDataActor.ADMIN, reason="seed_user_data command",
        ):
            for data_type in options["types"]:
                done = getattr(self, f"_seed_{data_type}")(user, force)
                (seeded if done else skipped).append(data_type)
            sync_user(user.pk)

        self.stdout.write(self.style.SUCCESS(
            f"User {user.pk} ({user.get_username()}): seeded {', '.join(seeded) or 'nothing'}."
        ))
        if skipped:
            self.stdout.write(self.style.WARNING(
                f"Skipped (already has data, use --force): {', '.join(skipped)}."
            ))

    def _seed_entity_memory(self, user, force):
        memory = UserEntityMemory.objects.select_for_update().filter(user=user).first()
        current = memory.entities if memory else {}
        if current and not force:
            return False
        save_user_entities.func(user.pk, current, DUMMY_ENTITIES)
        return True

    def _seed_kpi_result(self, user, force):
        if not force and KpiResult.objects.filter(user=user).exists():
            return False
        kpi, _ = KpiResult.objects.get_or_create(user=user, calculation_date=timezone.localdate())
        for field, value in _dummy_kpi().items():
            setattr(kpi, field, value)
        kpi.save()
        return True

    def _seed_goal_challenge(self, user, force):
        profile, _ = UserProfile.objects.get_or_create(user=user)
        if profile.goal_challenges and not force:
            return False
        profile.goal_challenges = DUMMY_GOAL_CHALLENGES
        profile.goal_challenges_updated_at = timezone.now()
        profile.save(update_fields=["goal_challenges", "goal_challenges_updated_at"])
        return True

    def _seed_smart_event(self, user, force):
        if not force and SmartEvent.objects.filter(user=user).exists():
            return False
        for index, event in enumerate(_dummy_events(timezone.now())):
            SmartEvent.objects.update_or_create(
                id=uuid.uuid5(_SEED_NAMESPACE, f"{user.pk}:event:{index}"),
                defaults={"user": user, "metadata": {"fixture": True}, **event},
            )
        return True
