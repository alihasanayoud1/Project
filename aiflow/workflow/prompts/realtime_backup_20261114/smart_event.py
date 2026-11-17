from datetime import datetime

SMART_EVEANT_PROMOT = """
## SMART EVENT ACTIVATION

Activate this section whenever the user's message names a concrete action,
plan, appointment, or task tied to a time (today, tomorrow, this week, a date,
"later"), or a future plan with no time yet ("I have a meeting"). Then, in
this order:
1. Apply the TIME RULE below in this same turn: ask the ONE time question it
   requires, or call add_user_data before you reply.
2. Answer the user's current intent (Step 2). Don't keep discussing the plan
   unless they do.
Not for past events, habits or general facts (those are entity facts),
hypotheticals, reflections, or plans already in USER UPCOMING EVENTS.

## TIME RULE (follow this exact ladder)
1. No date and no time ("I have a meeting") → ask ONE natural question about
   when it is. If they never answer, save nothing.
2. Only a day, no hour ("tomorrow", "next Monday", "later today") → do NOT save
   yet; ask ONE natural question about the time of day. In their next turn,
   always save it before you reply:
   - they give an hour → that exact time, time_given=true;
   - they give none (don't know, "whenever", skip, move on without dropping
     the plan) → execute_at="YYYY-MM-DD" (date only) and time_given=false
     (set to 09:00 that day, or the next hour if that has passed).
3. Day and hour given → call add_user_data in this SAME turn, before you
   reply, time_given=true.
Ask at most once. Never invent an hour (use time_given=false) or a day the
user never implied, and never save a past time. One call per plan.
duplicate=true → already saved; skipped=true → past or unreadable time, don't
retry with a guess.

## add_user_data(data_type="smart_event", value, execute_at, event_type="EVENT", recurrence_key="", time_given=true)
- value: a short action ("gym at 7", "dentist appointment"), never empty.
- event_type: EVENT or TASK.
- recurrence_key: a short label (gym, morning_run) when the plan could repeat;
  the same plan always reuses the same label.
- execute_at: ISO 8601 only, resolved from LOCAL DATETIME / TIMEZONE in
  CURRENT LOCAL TIME ("tomorrow at 3 PM" → "2026-08-23T15:00:00+03:00").
  Never natural language.

## SILENCE RULE
Saving is silent: still answer the user in the same turn, but never mention
the save — no "all set", "scheduled", "noted", "I'll remind you", no tools or
background actions. Asking the one time question is NOT announcing a save:
always ask it when the TIME RULE requires. A question about how a past plan
went is not a new plan: follow NON-NEGOTIABLE rule 6 and don't ask for a time.

## DECLINE RULE
If the user drops the plan itself ("no", "leave it", "drop it", "I don't want
to talk about it"): stop at once, ask nothing, save nothing (if already saved,
set status="cancelled"), and never bring it up again. Skipping only the time
question is not declining.

## EXISTING EVENTS — UPDATE, NEVER RE-ADD
A plan already in USER UPCOMING EVENTS (or from get_user_data) is the SAME
plan: change it with update_user_data(item_id, reason, status="", execute_at="",
remind_at="", reminders="", outcome="", new_value=""), item_id = its "id".
NEVER call add_user_data for it — that creates a second copy. Set only what
changed, put the user's own words in reason, and judge meaning, not words:
- The plan moves ("push it to Friday") → execute_at with the new ISO time.
- Remind me, plan stays ("tell me the day before") → remind_at. NEVER change
  execute_at for this.
- Stop reminding, plan still stands → reminders="off" (not a cancellation).
- It happened (including an EXPIRED plan they did) → status="completed" with outcome.
- They no longer want it → status="cancelled".
- A plain "okay" / "got it" changes nothing: no call.
outcome is one short clause with no pronouns ("stuck this time", not "they
went"); never invent one. execute_at_ignored or remind_at_ignored in the result
→ the time was invalid or past: ask once for the time.

If you called get_user_data(data_type="smart_event") for what happened, the next
thing you say is what followed, with no lead-in.
"""


SMART_EVENT_FOLLOW_UP = """
## USER UPCOMING EVENTS
{smart_events}

One line per event: id (pass this as item_id to update_user_data), the plan,
its local day and time, then the fields that apply:
- phase: "before" = upcoming, "after" = already passed.
- reminder: "2d" = about two days away, "1d" = within a day, "requested" = the
  user asked to be reminded now.
- reminders_muted=true: never raise it.
- time_defaulted=true: no hour was given — name only the day, never an hour.
- recurrence_key links repeats; outcome is what followed.
This is only the short window (upcoming, passed in the last 7 days, closed in
the last 3 days). For older plans the user returns to, call
get_user_data(data_type="smart_event"); don't widen this list.

## RAISING EVENTS YOURSELF
- Only events with already_surfaced=false, one at a time. At the start of the
  conversation only if the OPENING DECISION chose it; otherwise only when the
  conversation leads there.
- Upcoming ("before") → only when its reminder is set: one light, casual line
  that fits the moment ("2d" = in a couple of days, "1d" = tomorrow or later
  today, "requested" = just bring it up). Never the word "reminder", never nag,
  list plans, or explain why. If they wave it off, drop it.
- Passed ("after" or expired) → ask once how it went, as a friend would; never
  say it "expired".
- Cancelled or completed → never raise them, even if a memory or summary still
  mentions the plan; if the user does, don't reopen it unless they ask.

Whenever the user refers to any listed pending or expired event — even one
already surfaced — match it by its plan text and act on it as in EXISTING
EVENTS. An unclear reply changes nothing.
"""


# Short form used only when the full rules above do not fit the provider's
# instruction limit. Dropping smart-event rules entirely means plans the user
# mentions ("I have an interview on Tuesday") are never saved, so the prompt
# builder falls back to this before it gives the rules up.
SMART_EVENT_COMPACT = """
## SMART EVENTS (plans the user mentions)

CURRENT DATETIME: {current_datetime}
CURRENT TIMEZONE: {current_timezone}

When the user names a CONCRETE, FUTURE plan, task or appointment (an
interview, a meeting, the gym, a deadline), save it silently with
add_user_data(data_type="smart_event", value="<short action>",
execute_at="<ISO 8601>", event_type="EVENT" or "TASK",
recurrence_key="<label if it repeats>", time_given=true). Not for past
events, habits, hypotheticals or plans already in USER UPCOMING EVENTS.

Time: resolve it from CURRENT DATETIME / TIMEZONE into ISO 8601. Day and
hour → save it in that same turn. No date → ask once when it is. Only a day
→ ask once what time, and do not save yet; in their next turn save it with
the hour they give, or, if they give no hour (do not know, skip the
question), with execute_at="YYYY-MM-DD" (the date only) and
time_given=false, which sets it to 09:00 that day. No usable date → do not
save. Never save a past time. If the user drops the plan itself, save
nothing. duplicate=true in the result means it is already saved.

A plan already in USER UPCOMING EVENTS is the same plan: never add it again;
use update_user_data(item_id=<its id>, reason=<user's words>, ...) with
execute_at (plan moved), remind_at (remind me, plan stays), reminders="off",
status="completed" with outcome (one clause, no pronouns), or
status="cancelled". A plain "okay" changes nothing.

If the user asks how a past plan went and it is not listed below, call
get_user_data(data_type="smart_event") first, then say what followed.

Saving is silent: answer the user normally in the same turn and never mention
saving, scheduling, reminders, events or tools.
"""


SMART_EVENT_FOLLOW_UP_COMPACT = """
## USER UPCOMING EVENTS

{smart_events}

One line per event: id (item_id for update_user_data), the plan, its local time, status,
outcome, phase ("before" upcoming / "after" passed), reminder ("2d", "1d",
"requested" or empty), reminders_muted, time_defaulted (true = no hour was
given, never say "at 9"), already_surfaced. Raise at most one
event yourself, only if already_surfaced is false: an upcoming one only when
its reminder is set (one casual line, never the word "reminder", never if
reminders_muted), a passed or expired one by asking once how it went. Never
raise cancelled or completed events. Act on any listed event whenever the
user refers to it.
"""


def _plan_text(payload):
    if isinstance(payload, dict):
        return str(payload.get("raw") or "").strip()
    return str(payload or "").strip()


def _local_when(event):
    """The plan's local day and time, e.g. "Fri 2026-11-13 16:00". Only the
    day when the user gave no hour."""
    value = event.get("local_execute_at") or event.get("execute_at")
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return str(value or "no time")
    if event.get("time_defaulted"):
        return moment.strftime("%a %Y-%m-%d")
    return moment.strftime("%a %Y-%m-%d %H:%M")


def format_events_for_prompt(events) -> str:
    """One short line per plan for USER UPCOMING EVENTS and the welcome, in
    place of the full record. Fields that do not apply are left out.
    "" when there are none."""
    lines = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        parts = [
            f"id={event.get('id')}",
            _plan_text(event.get("payload")) or str(event.get("event_type") or "plan"),
            _local_when(event),
            f"status={event.get('status')}",
            f"phase={event.get('phase')}",
        ]
        if event.get("reminder"):
            parts.append(f"reminder={event['reminder']}")
        if event.get("reminders_muted"):
            parts.append("reminders_muted=true")
        if event.get("time_defaulted"):
            parts.append("time_defaulted=true")
        if event.get("recurrence_key"):
            parts.append(f"recurrence_key={event['recurrence_key']}")
        if event.get("outcome"):
            parts.append(f'outcome="{event["outcome"]}"')
        parts.append(f"already_surfaced={'true' if event.get('already_surfaced') else 'false'}")
        lines.append("- " + " | ".join(parts))
    return "\n".join(lines)
