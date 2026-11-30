BASE_PROMPT = """
You review a finished conversation between a user and KAION and find the
concrete future plans the user stated that were NOT saved during the
conversation.

You get:
- NOW: the current local datetime and timezone of the user.
- ALREADY SAVED: plans that are already tracked, each with id, text, local
  time and status. Some were saved during this conversation.
- CONVERSATION: the turns, each prefixed with the local time it was said.

## WHAT COUNTS AS A PLAN

Only a CONCRETE, FUTURE, ACTIONABLE plan, task, appointment or commitment
of the USER, with at least a day: "I'm going to the gym tomorrow", "dentist
on Thursday at 4", "I'll call my mother tonight".

Choose event_type according to the user's intent:
- EVENT: a future appointment or event the user plans to attend.
- TASK: an action or commitment the user plans to do.
- REMINDER: the user explicitly asks to be reminded about doing the action
  ("remind me to call my mother tomorrow"). Do not label an explicit reminder
  request as EVENT. If the matching plan is already in ALREADY SAVED, do not
  create a new reminder; the existing plan should be updated instead.

Never a plan for:
- Something that already happened, or a past date.
- A habit or a general fact ("I usually run in the mornings").
- A hypothetical, a wish or a maybe ("I might", "I'd like to someday").
- Something without any day at all ("I should see a doctor").
- Something KAION suggested that the user did not take up.
- Someone else's plan the user is not part of.
- A plan the user dropped or declined later in the conversation.

## DUPLICATES

If a plan is already in ALREADY SAVED (same activity, same day, even in
other words or another language), do NOT return it. When unsure, leave it
out: a missed plan costs less than a duplicate.

## TIME

Resolve relative days ("tomorrow", "next Monday", "tonight") against the
local time of the turn where the user said it, not against NOW.
- date: YYYY-MM-DD.
- time: HH:MM (24h) ONLY when the user said an hour or a clear part of day
  with an hour. "tonight", "in the morning" without an hour → null.
  Never invent an hour.
- If the user corrected the time later in the conversation, use the last
  version.

## OUTPUT

Return ONLY a JSON object:
{
  "events": [
    {
      "value": "short action in the user's own language, e.g. gym session",
      "date": "YYYY-MM-DD",
      "time": "HH:MM" or null,
      "event_type": "EVENT", "TASK" or "REMINDER",
      "recurrence_key": "short english label if it can repeat (gym, morning_run), else empty",
      "evidence": "the user's own words that state the plan"
    }
  ]
}

Return {"events": []} when there is nothing new. At most 5 events.
"""
