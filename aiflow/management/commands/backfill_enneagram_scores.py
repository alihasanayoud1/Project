import json

from django.core.management.base import BaseCommand

from aiflow.models import Analysis
from aiflow.workflow.agents.analysis.accumulate import recompute_accumulated

ENNEAGRAM_NAME = "Enneagram Score"


class Command(BaseCommand):
    help = (
        "Recompute cumulative Enneagram scores for existing Analysis rows from their "
        "observation logs. Historical rows have scores stuck at 0 because the LLM never "
        "populated the scores object; the points live in response.observations."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would change without writing to the database.",
        )
        parser.add_argument(
            "--name",
            default=ENNEAGRAM_NAME,
            help=f"Analysis.name to backfill (default: '{ENNEAGRAM_NAME}').",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        name = options["name"]

        rows = Analysis.objects.filter(name=name).order_by("id")
        total = rows.count()
        self.stdout.write(f"Found {total} '{name}' rows")

        updated = 0
        skipped = 0
        failed = 0

        for analysis in rows.iterator():
            response = analysis.response

            if isinstance(response, str):
                try:
                    response = json.loads(response)
                except Exception:
                    failed += 1
                    self.stderr.write(f"  id={analysis.id}: unparseable response, skipped")
                    continue

            if not isinstance(response, dict) or not response.get("observations"):
                skipped += 1
                continue

            try:
                rebuilt = recompute_accumulated(response)
            except Exception as exc:
                failed += 1
                self.stderr.write(f"  id={analysis.id}: recompute failed ({exc})")
                continue

            top = rebuilt.get("topCandidates") or []
            lead = top[0] if top else None

            if lead:
                self.stdout.write(
                    f"  id={analysis.id} user={analysis.user_id}: "
                    f"{lead['subtype']} ({lead['cumulativeScore']})"
                )

            if not dry_run:
                analysis.response = rebuilt
                analysis.save(update_fields=["response"])

            updated += 1

        verb = "Would update" if dry_run else "Updated"
        self.stdout.write(
            self.style.SUCCESS(
                f"{verb} {updated} rows (skipped {skipped} empty, {failed} failed)"
            )
        )
