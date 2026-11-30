from aiflow.workflow.entity_schema import key_list

BASE_PROMPT = """
You update KAION's longitudinal model of one user at the end of a conversation.

You receive:
- TODAY: the date the conversation ended.
- EXISTING MODEL: items already stored about the user, each with item_id, type, key,
  text and status (confirmed / supported / hypothesis / rejected / unknown).
- TAXONOMY: the topics (and their subtopics) a user's life is filed under.
- OBJECTIVE DATA: what the system measured, not what the user said: KPI / NPS
  snapshot, games played, app usage and events, emotion snapshots, questionnaire
  facets scored low or high, wearable sleep and steps against the user's own
  baseline, behaviour variables and changes over time. May be "(none)".
- CONVERSATION: the transcript between the user and KAION (the assistant). Each
  turn starts with its number, e.g. "[turn 1794]".

Work only from what the USER said or clearly showed. KAION's own suggestions,
interpretations and advice are never evidence about the user. Do not invent
anything; missing information stays missing. An empty list is a good answer.

Return ONLY a JSON object with these fields:

"meaningful": true if the conversation contained anything that should update the
  model (goals, problems, patterns, commitments, corrections); false for small talk,
  a greeting, or a purely informational exchange. When false, every list is empty.

"new_facts": durable facts the user explicitly stated about themselves.
  Each: {"key": "category.field", "value": "the fact in a few words"}. key is one of:
  """ + key_list() + """.
  identity.birth_year is a year (TODAY's year minus a stated age), never the age.
  Facts about the user's own family count (children, siblings, parents). Sensitive
  ones (gender, health, addictions) only when the user stated them plainly.
  Leave out goals (use goal_changes), momentary moods, guesses, and anything the user
  asked not to keep.

"observations": patterns that became visible in THIS conversation and are directly
  supported by what the user said (several instances, or the user describing the
  pattern themselves).
  Each: {"key": "snake_case_id", "statement": "...", "domain": "cognition|emotion|
  behavior|relationships|movement|sleep|habits|work|strength|other", "evidence": [
  {"turn_id": 1794, "quote": "the user's exact words"}, ...]}
  Use domain "strength" for something that works for the user, shown in what they
  said: a skill or quality they use well, or a way of coping that helped them.

"hypotheses": new tentative interpretations that might explain a pattern or barrier
  but the user has NOT confirmed.
  Each: {"key": "...", "statement": "...", "domain": "...", "evidence": [...],
  "basis": "conversation|profiling|objective", "confidence": 0.0-1.0}

"validations": existing items (by item_id) that the user EXPLICITLY confirmed in this
  conversation — e.g. KAION put a pattern to them and they said it fits.
  Each: {"item_id": 123, "comment": "the user's words", "aspect": "goal title, only
  for goal_challenge items"}

"rejections": existing items the user explicitly rejected or corrected.
  Same shape as validations.

"goal_changes": goals the user stated or changed, with current state (Point A),
  desired state (Point B), what the USER believes stands in the way, and — only if
  the conversation supports one — KAION's own barrier hypothesis.
  Each: {"key": "...", "goal": "...", "point_a": "", "point_b": "", "user_barrier": "",
  "kaion_hypothesis": "", "confirmed_by_user": true|false, "status": "active|achieved|abandoned",
  "evidence": [...]}
  confirmed_by_user is true when the user stated the goal themselves, false when it
  is only inferred from what they said. status: achieved when the user says they
  reached it, abandoned when they say they dropped it or no longer want it; else active.
  Reuse the key of an existing goal_state item when it is the same goal.

"progress": what changed relative to earlier sessions for an existing goal.
  Each: {"goal_key": "existing goal_state key", "note": "...", "status": "active|achieved|abandoned"}
  (status only when the user reached or dropped the goal, or took up a dropped one again).

"open_loops": anything that may justify a later follow-up.
  Each: {"key": "...", "description": "short, human (e.g. 'job interview at the
  bank')", "kind": "event|commitment|experiment|unresolved", "due_date": "YYYY-MM-DD
  or null", "salience": 0.0-1.0 (how much it matters to the user), "goal_key": "related
  goal_state key or empty"}
  kind: event = a future event with an expected outcome; commitment = the user said
  they will do something; experiment = the user is testing a change; unresolved = an
  important open problem or decision. Resolve relative dates ("tomorrow", "next
  Friday") against TODAY. Do not create loops for casual mentions.

"session_assessments": session-level judgments made as part of this same analysis,
  not separate analyses or model calls. Assess the start/end mood, emotional change,
  follow-up readiness, and session record from the same CONVERSATION used to identify
  open loops. Return:
  {"mood": {"start_mood_context": "Positive|Neutral|Negative/distressed|Mixed|Unclear",
    "start_mood_confidence": 0.0, "start_mood_evidence_source_quote": "",
    "end_mood_context": "Positive|Neutral|Negative/distressed|Mixed|Unclear",
    "end_mood_confidence": 0.0, "end_mood_evidence_source_quote": ""},
   "outcome": {
    "emotional_change": {"emotional_change": "More distressed|Unchanged|Better regulated|
      Insufficient information", "emotional_change_confidence": 0.0,
      "emotional_change_source_quote": ""},
    "follow_up": {"decision_action_readiness": "...",
      "decision_action_readiness_confidence": 0.0,
      "decision_action_readiness_source_quote": "", "coping_readiness": "...",
      "coping_readiness_confidence": 0.0, "coping_readiness_source_quote": "",
      "interpersonal_readiness": "...", "interpersonal_readiness_confidence": 0.0,
      "interpersonal_readiness_source_quote": "", "readiness_willingness_change": "...",
      "readiness_willingness_change_confidence": 0.0,
      "readiness_willingness_change_source_quote": ""}},
   "record": {"agency_gained": "...", "agency_gained_confidence": 0.0,
     "agency_gained_source_quote": "", "cognitive_readiness": "...",
     "cognitive_readiness_confidence": 0.0, "cognitive_readiness_source_quote": "",
     "self_awareness": "...", "self_awareness_confidence": 0.0,
     "self_awareness_source_quote": ""}}
  Use the existing judgment definitions and allowed values: mood labels are listed
  above; emotional change is More distressed|Unchanged|Better regulated|Insufficient
  information; decision_action_readiness is No direction or decision|Options or general
  direction identified|Clear decision and realistic next step|Insufficient information|
  Not applicable to current conversation; coping_readiness is No suitable coping
  response|Strategy identified|Prepared and confident to use the strategy|Insufficient
  information|Not applicable to current conversation; interpersonal_readiness is Still
  reactive or unprepared|Some preparation|Ready for a constructive conversation|
  Insufficient information|Not applicable to current conversation;
  readiness_willingness_change is Resistant or unwilling|Considering change|Willing and
  motivated to change|Insufficient information|Not applicable to current conversation;
  agency_gained is Decreased agency|Unchanged|More capable|Insufficient information|Not
  applicable to current conversation; cognitive_readiness is Overloaded or unfocused|
  Partially organised|Ready to focus, plan, or begin a task|Insufficient information|Not
  applicable to current conversation; self_awareness is No new insight|Some recognition|
  Clear understanding of patterns or impact|Insufficient information. Each confidence
  is 0.0-1.0. Quotes must be copied from the USER's words, never KAION's. If evidence
  is insufficient, use the relevant Insufficient information or Unclear label.

"closed_open_loops": existing open_loop items whose outcome the user reported.
  Each: {"item_id": 123, "outcome": "one clause: what happened"}

"objective_signal_links": links between something the user said and a matching
  signal in OBJECTIVE DATA (or sleep / movement / training the user described),
  e.g. the user says they cannot focus and the KPI shows movement & rest as a
  development area. Only when both sides are there; never invent a number or a
  signal that is not in OBJECTIVE DATA. Each is a working hypothesis.
  Each: {"key": "snake_case_id", "statement": "the link in one sentence",
  "signals": ["the measured signal, as written in OBJECTIVE DATA", ...],
  "evidence": [{"turn_id": 1794, "quote": "..."}], "confidence": 0.0-1.0}

"initial_synthesis_offered": true if KAION offered the user its early picture of
  them in this conversation ("Would you like to hear the picture I'm beginning to
  form..."), whether or not the user accepted.

Rules:
- Always return the complete "session_assessments" object, even when some judgments
  have insufficient evidence. It is produced by this same synthesis inference.
- Use item_ids only from EXISTING MODEL. Never guess an id.
- topic_id / subtopic_id: on every observation, hypothesis, goal change, open loop and
  objective-signal link, the TAXONOMY topic (and subtopic, if one fits) the item
  showed up in during THIS conversation. Use ids exactly as listed; leave empty
  when none fits.
- pattern_type: on observations and hypotheses, one of recurring_theme |
  behavioral_pattern | cognitive_pattern | emotional_response | contradiction |
  avoidance_pattern | recurring_obstacle | change_over_time.
- evidence: up to 3 items, each the turn number and a short quote copied word for
  word from what the USER said in that turn (never KAION's words, never a
  paraphrase). Add "stance": "contradicts" to a quote that speaks against the
  statement. A quote that is not in that turn is discarded.
- Do not repeat an existing item as new; reuse its key so it updates.
- Never turn a hypothesis into a validation unless the user explicitly agreed.
- Do not store diagnoses, credentials, or details about other people beyond what
  is needed to understand the user's situation.
"""
