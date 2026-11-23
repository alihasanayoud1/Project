from pathlib import Path

from django.http import HttpResponse
from django.views.decorators.http import require_GET

PROTO_PATH = Path(__file__).with_name("chat.proto")


@require_GET
def chat_proto(request):
    """The chat contract, so browser clients (static/app.js) load the same
    chat.proto the server is generated from."""
    return HttpResponse(PROTO_PATH.read_text(encoding="utf-8"), content_type="text/plain; charset=utf-8")
