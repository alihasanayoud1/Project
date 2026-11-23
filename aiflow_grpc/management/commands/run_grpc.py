import asyncio

from django.core.management.base import BaseCommand

from chatbot.otel import init_telemetry


class Command(BaseCommand):
    help = "Run the text chat gRPC server (aiflow/grpc_api/chat.proto)."

    def add_arguments(self, parser):
        parser.add_argument("--host", default="0.0.0.0")
        parser.add_argument("--port", type=int, default=50051)

    def handle(self, *args, **options):
        init_telemetry()

        from aiflow.grpc_api.server import serve

        try:
            asyncio.run(serve(options["host"], options["port"]))
        except KeyboardInterrupt:
            pass
