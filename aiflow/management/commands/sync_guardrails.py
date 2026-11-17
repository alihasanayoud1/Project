import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from aiflow.models import Guardrail

# Fields on the incoming record that map straight onto the model.
NBSP = " "


def clean(value):
    """Trim, drop non-breaking spaces, normalize whitespace. Never returns None."""
    if value is None:
        return ""
    s = str(value).replace(NBSP, " ")
    return " ".join(s.split())


def to_int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


class Command(BaseCommand):
    help = (
        "Convergently sync the Guardrail table to a JSON file: update rules whose "
        "guardrail_id matches, create new ids, and SOFT-DELETE (is_active=False) any "
        "active id missing from the file. Never hard-deletes. Use --dry-run first."
    )

    def add_arguments(self, parser):
        parser.add_argument("json_file", type=str, help="Path to the source-of-truth JSON")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would change, then roll everything back.",
        )

    def handle(self, *args, **opts):
        path = opts["json_file"]
        dry_run = opts["dry_run"]

        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            raise CommandError(f"Could not read/parse {path}: {e}")

        if not isinstance(data, list):
            raise CommandError("Top-level JSON must be a list of guardrail objects.")

        created, updated, reactivated = 0, 0, 0
        seen_ids = set()
        problems = []

        with transaction.atomic():
            for i, item in enumerate(data):
                # accept either "id" or "guardrail_id" as the key column
                gid = clean(item.get("id") or item.get("guardrail_id"))
                if not gid:
                    problems.append(f"row {i}: missing id — skipped")
                    continue
                if gid in seen_ids:
                    problems.append(f"row {i}: duplicate id {gid} in file — last wins")
                seen_ids.add(gid)

                defaults = {
                    "index": to_int(item.get("index")),
                    "category": clean(item.get("category")),
                    "subcategory": clean(item.get("subcategory")),
                    "rule": clean(item.get("rule")),
                    "scope": clean(item.get("scope")),
                    "action": clean(item.get("action")),
                    # accept either "risk_score" or "risk"
                    "risk_score": to_int(
                        item.get("risk_score", item.get("risk", 0))
                    ),
                    "example": clean(item.get("example")),
                    "is_active": True,
                }

                existing = Guardrail.objects.filter(guardrail_id=gid).first()
                if existing is None:
                    Guardrail.objects.create(guardrail_id=gid, **defaults)
                    created += 1
                else:
                    was_inactive = not existing.is_active
                    for k, v in defaults.items():
                        setattr(existing, k, v)
                    existing.save()
                    updated += 1
                    if was_inactive:
                        reactivated += 1

            # Soft-delete: any currently-active id not present in the file.
            soft_deleted_qs = Guardrail.objects.filter(is_active=True).exclude(
                guardrail_id__in=seen_ids
            )
            soft_deleted_ids = list(
                soft_deleted_qs.values_list("guardrail_id", flat=True)
            )
            soft_deleted = soft_deleted_qs.update(is_active=False)

            if dry_run:
                transaction.set_rollback(True)

        # ---- report ----
        w = self.stdout.write
        w("")
        w(self.style.MIGRATE_HEADING("Guardrail sync summary"))
        w(f"  file rows          : {len(data)}")
        w(f"  unique ids in file : {len(seen_ids)}")
        w(self.style.SUCCESS(f"  created            : {created}"))
        w(self.style.WARNING(f"  updated            : {updated}  (reactivated: {reactivated})"))
        w(self.style.ERROR(f"  soft-deleted       : {soft_deleted}"))
        if soft_deleted_ids:
            w("    -> " + ", ".join(sorted(soft_deleted_ids)))
        if problems:
            w(self.style.WARNING("  warnings:"))
            for p in problems:
                w(f"    - {p}")
        total_active = Guardrail.objects.filter(is_active=True).count() if not dry_run else "N/A (rolled back)"
        w(f"  active rows after  : {total_active}")
        if dry_run:
            w(self.style.NOTICE("\nDRY RUN — all changes rolled back. Re-run without --dry-run to apply."))
        else:
            w(self.style.SUCCESS("\nApplied."))
