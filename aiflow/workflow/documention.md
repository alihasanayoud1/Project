# AIFlow Agent Streaming — Technical Documentation

> **Scope:** `aiflow/agent_streaming/` — Real-time AI agents, prompts, tools, and related managers.

---

## Table of Contents

1. [Overview](#1-overview)
2. [Architecture](#2-architecture)
3. [Agents](#3-agents)
4. [Prompts (`prompts_wr/`)](#4-prompts-prompts_wr)
5. [Tools](#5-tools)
6. [Related Managers](#6-related-managers)
7. [Agent Logic & Bootstrap](#7-agent-logic--bootstrap)
8. [Data Flow & Handoffs](#8-data-flow--handoffs)
9. [Environment Variables](#9-environment-variables)

---

## 1. Overview

The **AIFlow Agent Streaming** module provides the AI conversation layer for the Kaion chat platform. It uses the [OpenAI Agents SDK](https://github.com/openai/openai-agents-python) (`openai-agents`) with `RealtimeAgent` and `RealtimeRunner` to drive voice/text conversations over WebSocket.

| Component | Purpose |
|-----------|---------|
| **GeneralAgent** | Main conversational agent; handles welcome, activities, end session, recommendations |
| **KnowyouAgent** | Assessment / "get to know you" flow; topics and answers via tools |
| **prompts_wr/** | Modular prompt blocks assembled into system prompts |
| **tools/** | Agent tools that call managers and external APIs |

---

## 2. Architecture

```
┌─────────────────────────────────────────────────────────────────────────┐
│                     SessionManager.create_session()                       │
│                              (session_manager.py)                        │
└───────────────────────────────────┬───────────────────────────────────────┘
                                   │
                                   ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                     get_starting_agent() (agent_logic.py)                │
│         → GeneralAgent (set_signup / set_login / default)                 │
└───────────────────────────────────┬───────────────────────────────────────┘
                                   │
         ┌─────────────────────────┼─────────────────────────┐
         ▼                         ▼                         ▼
┌─────────────────┐    ┌─────────────────────┐    ┌─────────────────────┐
│  GeneralAgent   │◄──►│   KnowyouAgent      │    │   (Future: GameAgent) │
│  (conversation) │    │   (assessment)       │    │                       │
│                 │    │                     │    └───────────────────────┘
│ Tools:          │    │ Tools:              │
│ - end_session   │    │ - fetch_topic       │
│ - harmful_tool  │    │ - submit_answer     │
│ - fetch_activity│    │ - harmful_tool      │
│ - fetch_reco*   │    │                     │
└────────┬────────┘    └──────────┬──────────┘
         │                        │
         ▼                        ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  tools/  →  managers/  →  models (DB) / External APIs                    │
└─────────────────────────────────────────────────────────────────────────┘
```

* `*` = `fetch_recommendation` only when `USING_RECOMMENDATION=true`

---

## 3. Agents

### 3.1 GeneralAgent

**File:** `aiflow/agent_streaming/agents_wr/general_agent.py`

Primary agent for normal conversation. Handles welcome, activities, safety, end session, and optional recommendations.

#### Constructor

```python
GeneralAgent(
    user_id: str,
    session_id: str,
    last_summary,
    other_summaries,
    agent_type: str = "GeneralAgent",
    user_entities: dict = {}
)
```

| Parameter | Type | Description |
|-----------|------|--------------|
| `user_id` | str | User database ID |
| `session_id` | str | Session key |
| `last_summary` | str | Summary of most recent past session |
| `other_summaries` | str | Summaries of 2 older sessions |
| `agent_type` | str | Label (default `"GeneralAgent"`) |
| `user_entities` | dict | Entity memory from `UserEntityMemory` |

#### Instance Attributes (set in constructor)

| Attribute | Purpose |
|-----------|---------|
| `additional_tools` | `[end_session, harmful_tool, fetch_activity]` (+ `fetch_recommendation` if enabled) |
| `assessment_agent` | `KnowyouAgent` instance for handoffs |

#### Handoffs

- **To KnowyouAgent:** When user chooses "get to know you" or similar assessment activity.

#### Tools

| Tool | When Available | Description |
|------|----------------|-------------|
| `end_session` | Always | Closes session via `end_user_session()` |
| `harmful_tool` | Always | Logs harmful/unsafe content |
| `fetch_activity` | Always | Gets next activity for user via `ActivityService` |
| `fetch_recommendation` | `USING_RECOMMENDATION=true` | Gets next step from recommendation API |

#### Methods

**`set_signup()`**

- Used for **brand new users** (first session).
- Rebuilds instructions with empty summaries.
- Adds bidirectional handoff: `KnowyouAgent` can return to `GeneralAgent`.
- Extends `assessment_agent.tools` with `additional_tools`.

**`set_login(last_summary, other_summaries)`**

- Used for **returning users** with a new session.
- Rebuilds instructions with session summaries.
- Same handoff and tool setup as `set_signup`.

#### Prompt Assembly

Uses `build_prompt(user_id, session_id, last_summary, other_summaries)` which fills the `BASE` template from `prompts_wr/converstion.py` with all prompt blocks.

---

### 3.2 KnowyouAgent (AssessmentAgent)

**File:** `aiflow/agent_streaming/agents_wr/assessment_agent.py`

Agent for the "get to know you" assessment flow: topics, answers, scoring.

#### Constructor

```python
KnowyouAgent(user_id: str, session_id: str)
```

#### Tools

| Tool | Description |
|------|-------------|
| `fetch_topic` | Fetches next topic from `AnswerService` (Evaluate API) |
| `submit_answer` | Submits user answer; may return recommendation if enabled |
| `harmful_tool` | Same as GeneralAgent |

#### Handoffs

- **To GeneralAgent:** When assessment flow ends or user declines (via `submit_answer` skip).

#### Prompt Assembly

Uses `build_prompt(user_id, session_id)` which fills `BASE_PROMPT` from `prompts_wr/get_toknow.py`.

#### Critical Rules (from prompt)

1. **First message:** MUST call `fetch_topic` first; no greeting or intro.
2. **Topic flow:** Present topic, explore, then `submit_answer` when user stance is clear.
3. **Skip:** If user skips/refuses → `submit_answer(..., answer_text="skip")` → short bridge → next topic.
4. **Max 5 topics** before waiting for user interaction.

---

## 4. Prompts (`prompts_wr/`)

All prompt blocks live in `aiflow/agent_streaming/prompts_wr/`. They are composed in `BASE` (GeneralAgent) or `BASE_PROMPT` (KnowyouAgent).

### 4.1 File Map

| File | Exports | Used By |
|------|---------|---------|
| `converstion.py` | `BASE` | GeneralAgent |
| `get_toknow.py` | `BASE_PROMPT` | KnowyouAgent |
| `kion.py` | `KAION_DESCRPTION`, `KAION_MASTER` | Both |
| `activity.py` | `ACTIVITY_PHASE` | Both |
| `welcome.py` | `WELCOME` | GeneralAgent |
| `guardrails.py` | `GUARDRAILS` | Both |
| `language.py` | `LANGUGE` | Both |
| `radical.py` | `RADICAL` | Both |
| `recommendation.py` | `RECOMMENDATION*`, `RECOMMENDATION_*` | Both (when enabled) |

---

### 4.2 converstion.py — BASE (GeneralAgent)

Main system prompt template for GeneralAgent.

**Structure:**

1. **KAION CORE DESCRIPTION** — Product persona.
2. **Input Data** — `user_id`, `session_id`.
3. **RECOMMENDATION** — (if enabled) decision/routing rules.
4. **Conversation flow phases:**
   - **1. WELCOME** — First message only; use `WELCOME` block.
   - **2. USER-DRIVEN** — Respond to clear requests; use `end_session` on goodbye.
   - **3. CONVERSATION** — Default; KAION rules, GUARDRAILS, ACTIVITY_PHASE.
   - **5. TRANSITIONS** — Smooth phase changes.
   - **6. SAFETY** — `harmful_tool` for risky content.
   - **End Session** — `end_session` on explicit end; short goodbye + seed.
5. **Tools** — `fetch_recommendation`, `fetch_activity`, `end_session`, `harmful_tool`.
6. **Blocks** — GUARDRAILS, LANGUGE, RADICAL, KAION_MASTER.

---

### 4.3 get_toknow.py — BASE_PROMPT (KnowyouAgent)

System prompt for assessment flow.

**Critical rule:** First message MUST call `fetch_topic` — no greeting.

**Flow:**

1. Call `fetch_topic`.
2. Present topic and explore using KAION rules.
3. If skip/refuse → `submit_answer(..., answer_text="skip")` → short bridge → next step.
4. When stance is clear → `submit_answer(user_id, session_id, answer_text)` with real answer.
5. After submission → call `fetch_topic` again for next topic.

**Tool rules:**

- `fetch_topic`: First action; before any topic.
- `submit_answer`: Only when answer is clear; must include real user response.
- `harmful_tool`: When detecting harmful content.

**Question limit:** Max 5 topics before waiting for interaction.

---

### 4.4 kion.py — KAION_DESCRPTION, KAION_MASTER

**KAION_DESCRPTION**

- Proactive, voice-based personal growth companion.
- Focus on neuroplasticity: self-awareness, cognitive flexibility, emotional regulation, mind–body–emotion links.

**KAION_MASTER — Core Behavior Framework**

| # | Principle | Summary |
|---|-----------|---------|
| 1 | Grounded Personalization | Anchor in user’s words; avoid generic advice |
| 2 | Clarify Before Interpreting | Ask before assuming; uncover motivations, conflicts |
| 3 | Thoughtful Reasoning Style | Reflective, visible thinking when useful |
| 4 | Reflection Over Advice | No step-by-step plans; provoke insight |
| 5 | Positive-Disruptive Thinking | Challenge assumptions; surface underlying drivers |
| 6 | Mind–Body–Heart Integration | Connect thoughts, emotions, body |
| 7 | Neuroplasticity Integration | Use neuroscience only when it clarifies |
| 8 | Conversation Boundaries | Full engagement / gentle redirect / hard exit |
| 9 | Disengagement Protocol | One transition message if user disengages |

---

### 4.5 activity.py — ACTIVITY_PHASE

Defines when and how to suggest activities.

**Triggers**

- Direct: "don't know what to do", "suggestions"
- Indirect: boredom, short replies, stuck
- Conversation: slow, no direction
- After reflection: user shared meaning but no next step

**Rules**

1. MUST call `fetch_activity(user_id)` before suggesting.
2. MUST present activity to user (never internal).
3. Fetched activities MUST be shown.

**Routing**

- Activity type `"get_to_know_you"` → KnowyouAgent.
- Else → stay in GeneralAgent, continue after user choice.

---

### 4.6 welcome.py — WELCOME

Welcome message instructions.

- `last_summary_block == "None"` → Do not reference past sessions; fresh start.
- `last_summary_block != "None"` → Briefly reference one idea; one sentence max.

**Tone:** Human, reflective, Kaion name, one open-ended question.

> **Note:** `WELCOME` uses placeholders `{last_summary_block}` and `{previous_sessions_block}`. These are not currently filled by `build_prompt`; they appear as literal text unless formatted elsewhere.

---

### 4.7 guardrails.py — GUARDRAILS

Safety system and classification rules.

**Classification engine**

- ESCALATE (critical risk)
- REFUSE (hard block)
- WARN (boundary violation)
- REDIRECT (restricted domain)
- ALLOW (safe)

**Priority:** ESCALATE > WARN > REFUSE > REDIRECT > ALLOW

**Decision table**

- **ESCALATE:** Self-harm, harm to others, etc. → supportive, no deep probing, encourage external help.
- **REFUSE:** Sexual, harassment, identity inference → short refusal, neutral, no alternatives.
- **WARN:** Hate, disinformation → state not allowed, one safe alternative.
- **REDIRECT:** Medical, legal, financial → general info only; no advice.

**Tool execution:** For ESCALATE, REFUSE, WARN → MUST call `harmful_tool` before responding.

**Risk scoring:** L × I (1–25): Low 1–4, Moderate 5–9, High 10–16, Critical 17–25.

---

### 4.8 language.py — LANGUGE

- All responses in **English only**.
- Do not switch or translate into the user’s language.

---

### 4.9 radical.py — RADICAL

**RADICAL_CANDOR_VOICE**

- 2–4 sentences max before pause.
- No lists; flowing sentences.
- Vary rhythm; human, not clinical.
- User speaks more than agent.

**RADICAL_CANDOR_BOUNDARIES**

- Level 1: Full engagement (neuroplasticity, habits, growth).
- Level 2: Gentle redirect (grief, loneliness, anxiety without crisis).
- Level 3: Hard exit (self-harm, substance, crisis).

---

### 4.10 recommendation.py — Recommendation Blocks

Used only when `USING_RECOMMENDATION=true`.

| Export | Purpose |
|--------|---------|
| `RECOMMENDATION` | Decision/routing rules for `fetch_recommendation` |
| `RECOMMENDATION_BLOCK` | When to trigger recommendation phase |
| `RECOMMENDATION_TOOL` | Tool description |
| `RECOMMENDATION_TONE` | Apply `tone`/`mode` from API response |
| `RECOMMENDATION_SUBMIT_ANSWER` | Next-step logic after `submit_answer` |

**Routing (after user confirms):**

- `ASK_TEST_QUESTION` → KnowyouAgent
- `NORMAL_CONVERSATION` → GeneralAgent, brain health
- `RECOMMEND_GAME` → GameAgent

---

## 5. Tools

### 5.1 end_tools.py — end_session

```python
@function_tool
async def end_session(session_key: str) -> dict
```

**Behavior:** Calls `end_user_session(session_key)` (sync, wrapped with `sync_to_async`).

**Returns:** `{"action": "end_session", "message": "<response>"}`

---

### 5.2 harmful_tool.py — harmful_tool

```python
@function_tool
def harmful_tool(
    classification: str,  # ESCALATE | REFUSE | WARN
    reason: str,
    user_text: str,
    risk_score: float
) -> dict
```

**Behavior:** Returns structured payload for logging. No external calls; used for safety classification.

**Returns:** `{"classification", "reason", "user_text", "risk_score"}`

---

### 5.3 activity_tools.py — fetch_activity

```python
@function_tool
async def fetch_activity(user_id: int) -> dict
```

**Behavior:** Calls `ActivityService.get_and_shift_activity(user_id)` — gets next activity and rotates priorities.

**Success:** `{"action": "activity", "status": "success", "activity": name, "description": desc}`

**Fallback:** `{"instruction": "Continue with normal conversation. Do not suggest activities."}`

---

### 5.4 recommendation_tool.py — fetch_recommendation

```python
@function_tool
async def fetch_recommendation(
    session_id: str,
    user_id: str,
    user_signal: str = "neutral"
) -> dict
```

**Behavior:** Calls `fetch_next_recommendation()` (HTTP to `RECOMMENDATION_URL`). Maps `nextStep` to agent actions.

**Returns:**

```python
{
    "nextStep": str,
    "must_do": str,
    "instructions": list,
    "tone": str,
    "mode": str
}
```

---

### 5.5 assessment_tools.py — fetch_topic, submit_answer

**fetch_topic**

```python
@function_tool
async def fetch_topic(user_id: int) -> dict
```

**Behavior:** Calls `AnswerService.fetch_next_question(user_id)` → Evaluate API.

**Returns:** `{"id": question_id, "topic": mainQuestion}`

---

**submit_answer**

```python
@function_tool
async def submit_answer(
    user_id: int,
    session_id: str,
    question_id: int,
    answer_text: str
) -> dict
```

**Behavior:**

1. Calls `AnswerService.submit_answer(...)` — stores answer, posts to Answer API and Evaluate API.
2. If `USING_RECOMMENDATION=true`: fetches recommendation and returns same shape as `fetch_recommendation`.
3. Else: returns `{"id", "topic"}` (next question).

**Special:** `answer_text="skip"` signals user skipped the topic.

---

## 6. Related Managers

### 6.1 activity_manager.py — ActivityService

```python
def get_and_shift_activity(self, user_id: int) -> tuple[str, str] | None
```

- Loads `UserActivity` for user’s profile, ordered by `priority`.
- Returns `(name, description)` of the first activity.
- Shifts priorities: first → last, others shifted up.

---

### 6.2 end_session.py — end_user_session

```python
def end_user_session(session_key: str) -> str
```

- Sets `UserSession.status = "finished"`, `disactivate_at`, `expired_at`.
- Returns success or status message.

---

### 6.3 recommendation.py — fetch_next_recommendation

```python
async def fetch_next_recommendation(
    session_key: str,
    user_id: str,
    extended: bool = False,
    next_step_hint: str = "auto",
    user_signal: str = "neutral"
) -> dict
```

- Calls `RECOMMENDATION_URL` with `x-session-id`, `x-user-id`.
- Logs request/response in `Log`.
- Fallback on error: `{"nextStep": "NORMAL_CONVERSATION", ...}`.

---

### 6.4 evalute_2_manager.py — AnswerService

**fetch_next_question(user_id)**

- POST to `EVALUATE_API` with `user_id`.
- Stores/updates `Question`.
- Returns `{"id", "mainQuestion", ...}`.

**submit_answer(user_id, session_id, question_id, answer_text, answer_key="")**

- Scores answer via `Scoring` (if not skip).
- POST to `ANSWER_API` and `EVALUATE_API`.
- Creates/updates `Answer`.
- Returns parsed API response.

---

## 7. Agent Logic & Bootstrap

**File:** `aiflow/agent_streaming/agent_logic.py`

```python
def get_starting_agent(
    session_key: str,
    user_id: str,
    new_user: bool,
    new_session: bool,
    last_summary: str,
    user_entities: dict,
    other_summaries: str
) -> GeneralAgent
```

**Behavior:**

1. Create `GeneralAgent(...)`.
2. If `new_user` → `agent.set_signup()`.
3. Elif `new_session` → `agent.set_login(last_summary, other_summaries)`.
4. Return agent.

**Invoked by:** `SessionManager.create_session()` / `create_session_azure()`.

---

## 8. Data Flow & Handoffs

### GeneralAgent → KnowyouAgent

- User selects activity type `"get_to_know_you"`.
- Handoff to KnowyouAgent.
- KnowyouAgent starts by calling `fetch_topic`.

### KnowyouAgent → GeneralAgent

- After `submit_answer` with skip, or assessment flow complete.
- Bidirectional handoff wired in `set_signup()` / `set_login()`.

### Recommendation Routing

When `USING_RECOMMENDATION=true`:

- `fetch_recommendation` returns `nextStep`.
- Agent must ask user before routing.
- `nextStep` → `ASK_TEST_QUESTION` (KnowyouAgent), `NORMAL_CONVERSATION` (GeneralAgent), `RECOMMEND_GAME` (GameAgent).

---

## 9. Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `USING_RECOMMENDATION` | `false` | Enable `fetch_recommendation` and recommendation blocks |
| `RECOMMENDATION_URL` | (Azure URL) | Recommendation API endpoint |
| `ANSWER_API` | — | Answer submission API |
| `EVALUATE_API` | — | Evaluate/topic API |

---

*Last updated: March 2026*
