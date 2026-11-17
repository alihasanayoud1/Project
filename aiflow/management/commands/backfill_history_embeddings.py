from django.core.management.base import BaseCommand

from aiflow.models import History
from aiflow.utils.embeddings import get_embedding


class Command(BaseCommand):
    help = "Embed History rows that have no embedding so search can find them."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=500,
            help="Maximum rows to embed this run (default 500).",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Clear every History embedding first, e.g. after changing the "
                 "embedding model. Then run again without --reset until all rows are embedded.",
        )

    def handle(self, *args, **options):
        if options["reset"]:
            cleared = History.objects.filter(embedding__isnull=False).update(embedding=None)
            self.stdout.write(self.style.WARNING(f"Cleared {cleared} History embeddings."))
        limit = options["limit"]
        rows = list(
            History.objects.filter(embedding__isnull=True)
            .order_by("id")[:limit]
        )
        updated = 0
        failed = 0
        for history in rows:
            text = f"{history.user_text or ''} {history.assistant_text or ''}".strip()
            if not text:
                failed += 1
                continue
            vector = get_embedding(text)
            if vector is None:
                failed += 1
                continue
            history.embedding = vector
            history.save(update_fields=["embedding"])
            updated += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Embedded {updated} History rows ({failed} skipped or failed, "
                f"{len(rows)} scanned)."
            )
        )
