# 🧠 Brain Health Conversational AI System

A robust, modular AI-driven chatbot built with Django and Docker for interactive mental health evaluations and conversations. This system utilizes agents, memory, emotion analysis, and vector-based document querying to deliver an intelligent and empathetic user experience.

---

## 🚀 Features

* **Conversational Flow Engine** powered by multiple intelligent agents.
* **Evaluation Module** that asks predefined health-related questions.
* **Agent Reasoning** using a ReAct-based logic engine.
* **Session & History Tracking** for context continuity.
* **Document Ingestion** via PDF upload to build a vector store (LangChain/OpenAI).
* **Dockerized** for scalable deployment.

---

## 🧩 Project Structure

```
aiflow/
│
├── agent_streaming/              # Contains core streaming agents with tools
│   ├── streaming_agent.py
│   ├── tools.py
│  
│   
│   
│   
│
├── managers/           # Handles session, evaluation, history, etc.
│   ├── evalute_manager.py
│   ├── session_manager.py
│
├── models.py           # UserSession, Question, Answer, etc.
├── views.py            # API logic
├── urls.py
├── routing.py          # websocket endpoint (url)
├── serializers.py
├── templates/
│   └── chat.html       # Frontend UI
```

---

## 🛠 Setup Instructions

### 1. Clone the Repository

```bash
git clone https://github.com/your-username/brain-health-ai.git
cd brain-health-ai
```

### 2. Configure `.env`

Create a `.env` file and define the following variables:

```env
OPENAI_API_KEY=your_openai_key
HF_TOKEN=your_huggingface_token
VECTOR_STORE_ID=
```

### 3. Build and Run with Docker

```bash
docker-compose up --build
```

The app will be available at: [http://localhost:8011/aiflow/chat](http://localhost:8011/aiflow/chat)

---

## 🧠 Agents Overview

| Agent Type                | Description                                  |
| ------------------------- | -------------------------------------------- |
| `AnswerGenerator`         | Generates responses using context and memory |
| `EValuteAgent`            | Handles multiple-choice question logic       |
| `Agent` (ReAct)           | Decision-making reasoning agent              |
| `Summary`                 | Produces summaries for past interactions     |

---

## 📡 API Endpoints

### `/ws`

**Method**: `Wss`
Initiate or continue a conversation.


### `/import-questions/`


## 📁 Sample CSV Format for Import

| Question                   | Option A | Option B | Option C |
| -------------------------- | -------- | -------- | -------- |
| How are you feeling today? | Good     | Okay     | Not well |

---

## 📚 Technologies Used

* **Django** (DRF)
* **PostgreSQL**
* **Docker / Docker Compose**
* **OpenAI (LangChain, Vector Store)**
* **Gunicorn + Uvicorn (ASGI)**
* **Pandas (CSV parsing)**

---
## 🧪 Build
```bash
docker compose -f docker-compose.dev.yml build --no-cache
```

## 🧪 RUN 

```bash
docker compose -f docker-compose.dev.yml up -d
```

## Unified user model data

Entity-memory entries, current mind state, goals/challenges, historical KPI
results, and SmartEvent snapshots are stored in `UserModelData`. Entity memory
is stored as one row per fact, not as one JSON blob per user: a user with three
facts has three `entity_memory` rows. Each row has a unique dotted-path slot
(for example, `identity.preferred_name`), a JSON value, database modification
timestamp, confidence, approval status, and source. Readers rebuild the nested
entity view from those fact rows. SmartEvents remain in their
operational table for scheduling and execution. During realtime conversations,
the `update_user_model` tool can save, correct, or remove explicitly stated
facts while recording confidence, explicit approval, and the conversation
source. See [the user-model data-flow architecture](./docs/user_model_data_flow.md)
for session lifecycle, row formats, write paths, and backfill details.

Realtime instructions include the six database layers once. Their size is
counted in tokens, and when it exceeds `REALTIME_PROMPT_MAX_TOKENS` (default
`16000` in `.env`), layer data is shortened in priority order: Layer 6, Layer 1,
Layer 2, Layer 3, Layer 4, then Layer 5. Per-layer sizes and before/after
instruction totals are logged without logging the data itself. Final,
session-specific prompt files can be optionally enabled; see
[the per-session prompt dump guide](./docs/realtime_prompt_per_session.md).

For an existing database, first create the unified table and run a dry backfill:

```bash
python manage.py migrate --run-syncdb
python manage.py backfill_user_model --dry-run
python manage.py backfill_user_model
```

Review the backfill result before removing the old entity-memory and KPI tables
and the profile's mind-state/goals columns. The following is an explicit,
destructive cleanup step and is only supported on PostgreSQL:

```bash
python manage.py backfill_user_model --drop-legacy
```

Do not combine `--drop-legacy` with `--user-id`; cleanup must follow a complete
backfill. `KpiFeedback` retains its KPI calculation date when the old KPI table
is removed.
