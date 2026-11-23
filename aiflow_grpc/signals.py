from django.db.models.signals import post_save, post_delete, pre_save
from django.dispatch import receiver
from django.utils import timezone  
from aiflow.models import History  
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.contrib.auth.models import User
from django.utils.timezone import now
from django.db import transaction
import logging
from .models import (
    UserProfile, UserActivity, Activity, UserEntityMemory, KpiResult, SmartEvent, UserDataType, UserDataSource,
    RagDocument,
)

logger = logging.getLogger(__name__)

def _sync_user_data(fn, *args, **kwargs):
    # Mirroring into UserData must never break the source write: run it in a
    # savepoint and log failures. sync_user / the sync_user_data command
    # reconcile anything missed.
    from aiflow.core.database import user_data
    try:
        with transaction.atomic():
            getattr(user_data, fn)(*args, **kwargs)
    except Exception:
        logger.exception("UserData sync failed (%s)", fn)

@receiver(post_save, sender=UserEntityMemory)
def sync_entity_memory_user_data(sender, instance, **kwargs):
    _sync_user_data("sync_entity_memory", instance.user_id, instance.entities, updated_at=instance.updated_at)

@receiver(post_save, sender=KpiResult)
def sync_kpi_result_user_data(sender, instance, **kwargs):
    _sync_user_data("sync_kpi_result", instance)

@receiver(post_save, sender=SmartEvent)
def sync_smart_event_user_data(sender, instance, **kwargs):
    _sync_user_data("sync_smart_event", instance)

@receiver(post_save, sender=UserProfile)
def sync_goal_challenges_user_data(sender, instance, update_fields=None, **kwargs):
    if update_fields is not None and "goal_challenges" not in update_fields:
        return
    _sync_user_data("sync_goal_challenges", instance.user_id, instance.goal_challenges)

# Deletes archive after commit: during a user delete the UserData rows are
# cascaded away too, and by then there is nothing left to archive.
@receiver(post_delete, sender=KpiResult)
def archive_kpi_result_user_data(sender, instance, **kwargs):
    user_id, key = instance.user_id, instance.calculation_date.isoformat()
    transaction.on_commit(lambda: _sync_user_data(
        "archive_item", user_id, UserDataType.KPI_RESULT, key, source=UserDataSource.KPI_BACKEND,
    ))

@receiver(post_delete, sender=SmartEvent)
def archive_smart_event_user_data(sender, instance, **kwargs):
    user_id, key = instance.user_id, str(instance.pk)
    transaction.on_commit(lambda: _sync_user_data(
        "archive_item", user_id, UserDataType.SMART_EVENT, key, source=UserDataSource.SMART_EVENT,
    ))

@receiver(post_delete, sender=UserEntityMemory)
def archive_entity_memory_user_data(sender, instance, **kwargs):
    user_id = instance.user_id
    transaction.on_commit(lambda: _sync_user_data("sync_entity_memory", user_id, {}))

@receiver(post_save, sender=History)
def update_last_interaction(sender, instance, **kwargs):
    if hasattr(instance, 'session') and instance.session:
        instance.session.last_interaction = timezone.now()
        instance.session.save(update_fields=['last_interaction'])

@receiver(post_save, sender=User)
def create_or_update_user_related_data(sender, instance, created, **kwargs):
    profile, _ = UserProfile.objects.get_or_create(user=instance)

    activities = Activity.objects.all().order_by("priority")

    existing_activity_ids = set(
        UserActivity.objects.filter(profile=profile)
        .values_list("activity_id", flat=True)
    )

    new_entries = [
        UserActivity(
            profile=profile,
            activity=activity,
            priority=activity.priority
        )
        for activity in activities
        if activity.pk not in existing_activity_ids   
    ]

    if new_entries:
        UserActivity.objects.bulk_create(new_entries, ignore_conflicts=True)

@receiver(post_save, sender=Activity)
def create_user_activities(sender, instance, created, **kwargs):
    if created:
        profiles = UserProfile.objects.all()

        user_activities = []
        for profile in profiles:
            user_activities.append(
                UserActivity(
                    profile=profile,
                    activity=instance,
                    priority=instance.priority if hasattr(instance, "priority") else 0,
                    created_at=now()
                )
            )

        UserActivity.objects.bulk_create(user_activities, ignore_conflicts=True)

@receiver(post_delete, sender=RagDocument)
def delete_rag_document_file(sender, instance, **kwargs):
    # Chunks and their vectors are removed with the row (on_delete=CASCADE);
    # the PDF lives in storage, so remove it once the delete is committed.
    if instance.file:
        transaction.on_commit(lambda: instance.file.delete(save=False))
