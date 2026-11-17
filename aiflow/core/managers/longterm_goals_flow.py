from django.utils import timezone
from aiflow.models import UserProfile, Analysis
from aiflow.workflow.agents.recommendation.longterm_goals_agent import InsightConsolidationAgent

def refresh_goal_challenges(user_id: int, profiling_json: dict) -> dict | None:
    agent = InsightConsolidationAgent()
    profile = UserProfile.objects.select_related("user").get(
        user_id=user_id
    )


    result = agent.run(profiling_json)

    profile.goal_challenges = result
    profile.goal_challenges_updated_at = timezone.now()

    profile.save(
        update_fields=[
            "goal_challenges",
            "goal_challenges_updated_at",
        ]
    )

    return result