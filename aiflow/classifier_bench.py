"""Local page that classifies a chat the same way a closed session does.

The posted rows are the history list. The first row is the opening turn and
is dropped inside classify_conversation, which is what session close calls.
"""

import json

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from aiflow.core.managers.classification import (
    build_classification_text,
    classify_conversation,
)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def classifier_bench(request):
    if request.method == "GET":
        return render(request, "classifier_bench.html")

    try:
        body = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON"}, status=400)

    turns = body.get("messages")
    if not isinstance(turns, list) or not turns:
        return JsonResponse({"error": "messages must be a non-empty list"}, status=400)

    messages = []
    for turn in turns:
        if not isinstance(turn, dict):
            return JsonResponse({"error": "each message must be an object"}, status=400)
        messages.append(
            {
                "user_text": turn.get("user_text") or "",
                "assistant_text": turn.get("assistant_text") or "",
                "is_harmful": bool(turn.get("is_harmful")),
                "is_gettoknowyou": bool(turn.get("is_gettoknowyou")),
            }
        )

    # session_close passes the prebuilt string and the full row list.
    # classify_conversation rebuilds the string from the rows.
    conversation_text = build_classification_text(messages)
    payload, classification = classify_conversation(conversation_text, messages)
    return JsonResponse(
        {
            "conversation_text": conversation_text,
            "session_analyze": payload,
            "classification": classification.as_dict() if classification else None,
        }
    )
