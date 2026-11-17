# aiflow/tasks/trait_focus.py

import asyncio
import json
import logging
import os

from celery import shared_task
from django.db import connections
from django.db.models import Max

logger = logging.getLogger(__name__)

def _get_latest_analysis_per_user(analysis_name= "Goals_Challenges"):
    """
    Return a queryset of the single most-recent "Goals_Challenges" Analysis per user.
    Uses the existing index on (user, name, -created_at).
    """
    from aiflow.models import Analysis

    latest_ids = (
        Analysis.objects
        .filter(name=analysis_name, user__isnull=False, response2__isnull=False)
        .values("user")
        .annotate(max_id=Max("id"))
        .values_list("max_id", flat=True)
    )
    return (
        Analysis.objects
        .filter(id__in=latest_ids)
        .select_related("user")
    )