import json
from collections import defaultdict
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from aiflow.core.database.users import build_conversation
from aiflow.models import Analysis, History, SessionStatus, UserSession
from aiflow.tasks.analysis import AGENTS_NEW, _extract_numeric_score
from aiflow.utils.engagement_cache import bump_kpi_version
from aiflow.workflow.agents.analysis.accumulate import accumulate_enneagram
from aiflow.workflow.agents.analysis.base_keys import BatchMultiAgentRunner

ENNEAGRAM_NAME = "Enneagram Score"


def _parses(raw):
    try:
        return isinstance(json.loads(raw), dict)
    except (TypeError, ValueError):
        return False


class Command(BaseCommand):
    help = (
        "Re-run the Enneagram agent over the last N days of already-analysed sessions, "
        "one run per user per day (all of that day's sessions together). The user's "
        "Enneagram rows from those days are deleted and rebuilt in day order, continuing "
        "the running total from the last row before the window. Nothing is sent to the "
        "profiling service."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=30,
            help="How many days back to rebuild, today included (default: 30).",
        )
        parser.add_argument(
            "--user",
            type=int,
            help="Only rebuild this user id.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show the day groups and rows to delete without calling the LLM or writing.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        start_day = timezone.localdate() - timedelta(days=options["days"] - 1)

        groups = self._day_groups(start_day, options.get("user"))
        if not groups:
            self.stdout.write(f"No analysed sessions since {start_day}")
            return

        keys = sorted(groups)
        users = sorted({user_id for user_id, _ in keys})
        self.stdout.write(
            f"{len(keys)} day groups for {len(users)} users since {start_day} (UTC days)"
        )

        if dry_run:
            for user_id, day in keys:
                group = groups[(user_id, day)]
                self.stdout.write(
                    f"  user={user_id} day={day}: {len(group['sessions'])} sessions, "
                    f"{len(group['text'])} chars"
                )
            for user_id in users:
                existing = self._window_rows(user_id, start_day).count()
                self.stdout.write(f"  user={user_id}: would delete {existing} Enneagram rows")
            return

        agent = next(a for a in AGENTS_NEW if a.name == ENNEAGRAM_NAME)
        results = BatchMultiAgentRunner([agent]).run([groups[k]["text"] for k in keys])[ENNEAGRAM_NAME]
        raws = {key: (results[i] or {}).get("raw") for i, key in enumerate(keys)}

        rebuilt = 0
        skipped = 0
        for user_id in users:
            user_keys = [k for k in keys if k[0] == user_id]
            missing = [day for _, day in user_keys if not _parses(raws.get((user_id, day)))]
            if missing:
                # Rebuilding with a day missing would drop that day from the running total.
                skipped += 1
                self.stderr.write(
                    f"  user={user_id}: no usable LLM result for {missing}, left unchanged"
                )
                continue

            try:
                self._rebuild_user(user_id, start_day, user_keys, groups, raws)
                rebuilt += 1
            except Exception as exc:
                skipped += 1
                self.stderr.write(f"  user={user_id}: rebuild failed ({exc}), left unchanged")

        if rebuilt:
            bump_kpi_version()

        self.stdout.write(
            self.style.SUCCESS(f"Rebuilt {rebuilt} users (skipped {skipped})")
        )

    def _day_groups(self, start_day, user_id=None):
        """{(user_id, day): {"sessions": [...], "text": str}} in session order."""
        sessions = (
            UserSession.objects
            .filter(
                is_analyses=True,
                status__in=[SessionStatus.FINISHED, SessionStatus.INACTIVE],
                user__isnull=False,
                created_at__date__gte=start_day,
            )
            .order_by("created_at")
        )
        if user_id:
            sessions = sessions.filter(user_id=user_id)
        sessions = list(sessions)

        messages_by_session = defaultdict(list)
        histories = (
            History.objects
            .filter(session_id__in=[s.id for s in sessions], is_harmful=False)
            .order_by("session_id", "created_at")
        )
        for h in histories:
            messages_by_session[h.session_id].append({
                "user_text": h.user_text,
                "assistant_text": h.assistant_text,
                "user_audio_length": h.user_audio_length,
            })

        groups = {}
        for session in sessions:
            # Same as the nightly cron: the first message is skipped.
            conversation = build_conversation(messages_by_session.get(session.id, [])[1:])
            if not conversation:
                continue

            key = (session.user_id, timezone.localtime(session.created_at).date())
            group = groups.setdefault(key, {"sessions": [], "lines": []})
            group["sessions"].append(session)
            group["lines"].extend(conversation)

        for group in groups.values():
            group["text"] = "\n".join(group.pop("lines"))
        return groups

    def _window_rows(self, user_id, start_day):
        return Analysis.objects.filter(
            user_id=user_id, name=ENNEAGRAM_NAME, created_at__date__gte=start_day
        )

    @transaction.atomic
    def _rebuild_user(self, user_id, start_day, user_keys, groups, raws):
        window_rows = self._window_rows(user_id, start_day)
        deleted = window_rows.count()
        window_rows.delete()

        previous = (
            Analysis.objects
            .filter(user_id=user_id, name=ENNEAGRAM_NAME, created_at__date__lt=start_day)
            .order_by("-created_at")
            .first()
        )
        running = previous.response if previous else None
        if isinstance(running, str):
            running = json.loads(running)

        for key in user_keys:
            raw = raws[key]
            sessions = groups[key]["sessions"]
            running = accumulate_enneagram(running or None, json.loads(raw))

            analysis = Analysis.objects.create(
                user_id=user_id,
                name=ENNEAGRAM_NAME,
                response=running,
                response2=raw,
                numeric_score=_extract_numeric_score(raw),
            )
            # created_at is auto_now_add; date the row by its day so the running total
            # (latest row first) stays in day order.
            Analysis.objects.filter(pk=analysis.pk).update(
                created_at=max(s.created_at for s in sessions)
            )
            analysis.sessions.add(*sessions)

        lead = (running.get("result") or {}).get("dominantSubtype") or "-"
        self.stdout.write(
            f"  user={user_id}: deleted {deleted}, created {len(user_keys)} rows, lead={lead}"
        )
