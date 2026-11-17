from typing import List, Dict, Optional
from aiflow.models import Guardrail
from channels.db import database_sync_to_async

def load_guardrails_from_db(
    category: str,
    subcategory: Optional[str] = None
) -> List[Dict]:
    queryset = Guardrail.objects.filter(
        category=category, is_active=True
    ).order_by("index")
    if subcategory:
        queryset = queryset.filter( subcategory=subcategory)

    return [_guardrail_to_dict(guardrail) for guardrail in queryset]


def load_guardrail_by_id(guardrail_id: str) -> Optional[Dict]:
    guardrail = Guardrail.objects.filter(
        guardrail_id=guardrail_id, is_active=True
    ).first()
    return _guardrail_to_dict(guardrail) if guardrail else None


def _guardrail_to_dict(guardrail: Guardrail) -> Dict:
    return {
        "id": guardrail.guardrail_id,
        "category": guardrail.category,
        "subcategory": guardrail.subcategory,
        "rule": guardrail.rule,
        "scope": guardrail.scope,
        "action": guardrail.action,
        "risk_score": guardrail.risk_score,
        "example": guardrail.example,
    }

@database_sync_to_async
def get_guardrail_taxonomy() -> str:
    guardrails = (
        Guardrail.objects
        .filter(is_active=True)
        .values_list("category", "subcategory")
        .order_by("category", "subcategory")
    )

    categories = {}

    for category, subcategory in guardrails:
        if not category or not subcategory:
            continue

        categories.setdefault(category, set()).add(subcategory)

    if not categories:
        return "(no active guardrail categories)"

    lines = []

    for category in sorted(categories):
        lines.append(f"- {category}")
        for subcategory in sorted(categories[category]):
            lines.append(f"    - {subcategory}")

    return "\n".join(lines)