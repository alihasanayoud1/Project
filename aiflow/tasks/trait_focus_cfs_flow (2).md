# Trait Focus & CFS Context — Architecture & Flow

> **Scope:** How the platform selects personality trait focus for each user,
> writes it back to the CFS Context API, persists selected trait keys locally,
> and injects the runtime trait prompt into the GeneralAgent.

---

## Table of Contents

1. [Architecture Overview](#architecture-overview)
2. [Step-by-Step Flow](#step-by-step-flow)
3. [Prompts Used](#prompts-used)
   - [LLM Ranking Prompt (Celery task)](#1-llm-ranking-prompt--celery-task)
   - [Runtime Trait Prompt Block](#2-runtime-trait-prompt-block)
4. [Runtime Enablement](#runtime-enablement)
5. [Graceful Degradation](#graceful-degradation)
6. [Key Files Reference](#key-files-reference)

---

## Architecture Overview

```
Production / Staging: Monday 00:30 UTC — Celery Beat
Local dev: every minute — Celery Beat
  └─► select_trait_focus_for_users  (aiflow/tasks/trait_focus.py)
        ├─ 1. Find users ready for LLM trait focus processing
        ├─ 2. Load latest Goals_Challenges analysis + refresh goal/challenges ( agent for merge the user goals-challenges history)
        ├─ 3. GET /recommendations/context  → full trait map + KPI results
        ├─ 4. LLM ranks top-5 traits vs goals/challenges
        ├─ 5. PUT /recommendations/context/focus  (top-5 keys → primaryTraitFocus)
        ├─ 6. Persist selected keys in UserProfile.trait_focus
        └─ 7. Save a recommendation record

Chat session start
  └─► get_user_profile_trait_focus_data(user_id)
        ├─ 1. Build `full_trait_map` from stored profile trait keys
        ├─ 2. If `ENABLE_RECOMMENDATION=true`, call `build_trait_focus_prompt()`
        └─ 3. Inject returned block into GeneralAgent prompt
```

---

## Step-by-Step Flow

### 🕛 Trait Focus Task Trigger

1. **Celery task runs** `select_trait_focus_for_users()`.
   - In `chatbot/prod.py` and `chatbot/stg.py`, this is scheduled for Monday 00:30 UTC.
   - In `chatbot/local.py`, the task is currently scheduled every minute for development.
2. **Filters users** by `profile.primary_trait_focus_complete=True` and `profile.llm_trait_focus_complete=False`.
3. **Loads Goals_Challenges analysis** using `get_latest_analysis(..., return_all=True)`.
4. **Normalises and refreshes** the profiling JSON with `refresh_goal_challenges()`.
5. **Skips the user** if no profiling data is available.

---

### 🔁 Trait Focus Orchestration

6. **Calls** `select_and_apply_trait_focus(user_id, profiling_json)` in `aiflow/core/managers/trait_focus.py`.
7. **GET** `https://.../recommendations/context` via `aiflow/core/external/cfs_context.py`.
   - Expects `secondaryTraitFocus`, `primaryTraitFocus`, `kpiResults`, and `shouldGetPrimaryTraitFocus`.
8. **Determines partial profile** using `shouldGetPrimaryTraitFocus`.
   - `false` → `isPartialProfile = True`
9. **Builds `full_trait_map`** by merging `secondaryTraitFocus` and `primaryTraitFocus`.
10. **Ranks traits** via the LLM with profiling data and the full trait map.
11. **Writes back** top 5 keys to CFS with `PUT /recommendations/context/focus`.
12. **Updates local profile** with the selected trait keys:
    - `UserProfile.trait_focus = top_keys`
    - `llm_trait_focus_complete = True`
13. **Saves a recommendation record** for audit / review.

---

## Runtime Trait Focus Flow

14. When a user session starts, `SessionManager.create_session()` loads:
    - latest session summaries
    - current user entities
    - `trait_focus_data = get_user_profile_trait_focus_data(user_id)`
15. `get_user_profile_trait_focus_data` returns:
    - `trait_focus`: selected trait keys
    - `full_trait_map`: `{ key: "selected" }` for each stored trait
    - `ready_for_prompt`: `True` when data is available
16. `aiflow/workflow/agent_logic.py` checks `ENABLE_RECOMMENDATION`.
17. If enabled, it calls `build_trait_focus_prompt(trait_focus_data["full_trait_map"])`.
18. The returned block is passed into `GeneralAgent(..., trait_focus_data=trait_focus_block)`.
19. The agent uses that block as part of its system prompt.

> Note: this runtime path currently does not read from Redis. The active trait focus is sourced from `UserProfile.trait_focus`.

---

### 🤖 Agent Behaviour in Conversation

19. Agent reads the trait prompt block in its system instructions (not shown to the user).
20. It uses the selected trait keys to adjust its response style, pacing, and framing.
21. If live conversation signals conflict with historic trait signals, the runtime policy preserves natural and safe dialogue.

---

## Prompts Used

### 1. LLM Ranking Prompt — Celery task

**File:** `aiflow/core/managers/trait_focus.py`

This prompt is sent to AzureChatOpenAI via LangChain `.with_structured_output(TraitRanking)`
and selects the top 5 traits most relevant to the user's goals and challenges.

#### System Message

```
You are an expert personality coach and psychologist.
Your task: given a user's profiling data (their goals and challenges) and a set of
personality trait measurements, identify the top 5 traits that are most relevant
to helping this user succeed in their goals and overcome their challenges.

Rules:
- Select EXACTLY 5 keys (or fewer only if the trait map has fewer than 5 entries).
- Keys must come from the supplied trait map — do not invent new keys.
- Prioritise traits whose current value (HIGH/MEDIUM/LOW for HEXACO, % for MBTI/AGENT)
  can be meaningfully leveraged or developed to address the user's specific situation.
- HIGH traits → leverage as strengths; LOW traits → gentle growth opportunities.
- Return a valid JSON object matching the requested schema.
```

#### Expected Structured Output

```python
class TraitRanking(BaseModel):
    topTraitKeys: List[str]
    reasoning: str
    traitInsights: Dict[str, str]
```

---

### 2. Runtime Trait Prompt Block

**File:** `aiflow/workflow/prompts/realtime/trait_focus.py`

This builder renders the selected trait context and the behavioral rules that the
agent should follow when responding.

#### Rendered template

```
CONTEXT (PREVIOUSLY LEARNED USER TRAITS)
========================================
These traits represent the user's stable behavioral tendencies:

- {trait_key}
  value: selected
  meaning: {description}

BEHAVIORAL INSTRUCTIONS
========================

Use the traits ONLY to adjust how you respond:

- If traits indicate high emotionality → respond with empathy and reassurance
- If traits indicate high conscientiousness → be structured and goal-oriented
- If traits indicate openness → introduce new ideas and perspectives
- If traits indicate anxiety → reduce pressure and avoid overwhelming language

IMPORTANT RULES
===============

- Do NOT mention traits explicitly to the user
- Do NOT explain psychology or profiling
- Do NOT output analysis or JSON
- Only use traits to shape response style
- Keep conversation natural and human-like

YOUR TASK
=========
When responding to the user:
- adapt tone, style, and reasoning based on traits above
- maintain continuity with previous behavior
- ensure responses feel personalized but not explicitly labeled

OUTPUT
======
Return a natural assistant response only.
```

> Current runtime trait injection is trait-only. KPI details and partial-profile warnings are not included in the prompt block today.

---

## Runtime Enablement

- `ENABLE_RECOMMENDATION` must be `true` for the trait prompt block to be injected.
- If `ENABLE_RECOMMENDATION` is `false`, the trait block is skipped.
- If `trait_focus_data.full_trait_map` is empty, no block is generated.

---

## Graceful Degradation

| Situation | What happens |
|-----------|--------------|
| No stored `UserProfile.trait_focus` | `get_user_profile_trait_focus_data` returns empty keys → no trait block |
| `ENABLE_RECOMMENDATION=false` | Trait prompt injection is disabled |
| CFS GET fails | `select_and_apply_trait_focus` returns `None`; user is skipped this cycle |
| LLM ranking fails | No PUT, no profile update occurs |
| CFS PUT fails | Agent may still have local trait data, but CFS updates are not confirmed |
| No Goals_Challenges Analysis found | Celery skips the user silently |

---

## Key Files Reference

| File | Role |
|------|------|
| `aiflow/tasks/trait_focus.py` | Celery shared task — cron entry point, iterates users |
| `aiflow/core/external/cfs_context.py` | CFS Context API client wrappers |
| `aiflow/core/managers/trait_focus.py` | Orchestration, ranking, and local persistence |
| `aiflow/core/database/profile.py` | Stores selected trait focus in `UserProfile` and builds prompt-ready data |
| `aiflow/workflow/prompts/realtime/trait_focus.py` | Builds the runtime trait prompt block |
| `aiflow/workflow/agent_logic.py` | Checks `ENABLE_RECOMMENDATION` and injects the prompt block |
| `aiflow/core/managers/session.py` | Loads profile trait focus during session initialization |
| `chatbot/local.py` | Local dev Celery beat schedule (every minute currently) |
| `chatbot/prod.py` | Production Celery beat schedule (Monday 00:30 UTC) |
| `chatbot/stg.py` | Staging Celery beat schedule (Monday 00:30 UTC) |

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `CFS_CONTEXT_BASE_URL` | parsed from `RECOMMENDATION_URL` | Base URL for CFS Context API |
| `RECOMMENDATION_URL` | Azure dev URL | Used when `CFS_CONTEXT_BASE_URL` is unset |
| `ENABLE_RECOMMENDATION` | `false` | Runtime toggle for trait focus prompt injection |

