from django.db.models.signals import post_save, post_delete, pre_save
from django.dispatch import receiver
from django.utils import timezone  
from aiflow.models import History  
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.contrib.auth.models import User
from django.utils.timezone import now
from .models import UserProfile, UserActivity, Activity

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