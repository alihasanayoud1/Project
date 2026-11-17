from aiflow.models import UserSession, Analysis
from django.contrib.auth.models import User
from typing import  Union
from asgiref.sync import sync_to_async
from aiflow.models import Analysis

def save_analysis_for_user(user, agent_name, response_new, sessions):
    if not response_new or not sessions:
        return

    analysis = Analysis.objects.create(
        user=user,
        name=agent_name,
        response2=response_new
    )
    
    for session in sessions:
        session.analyses.add(analysis)

    UserSession.objects.filter(id__in=[s.id for s in sessions]).update(is_analyses=True)

def get_latest_analysis(
    user_id: int,
    analysis_name: Union[str, list[str]],
    from_date=None,
    return_all: bool = False,
):
    queryset = Analysis.objects.filter(user_id=user_id)
    if isinstance(analysis_name, list):
        queryset = queryset.filter(name__in=analysis_name)
    else:
        queryset = queryset.filter(name=analysis_name)

    if from_date:
        queryset = queryset.filter(created_at__gte=from_date)

    queryset = queryset.order_by("-created_at")
    if return_all:
        return queryset
    return queryset.first()

@sync_to_async
def save_trait_focus_analysis(
    user: User,
    agent_name: str,
    result: dict,
) -> Analysis | None:
    try:
        analysis = Analysis.objects.create(
            user=user,
            name=agent_name,
            response2=result
        )

        return analysis

    except Exception as e:
        return None