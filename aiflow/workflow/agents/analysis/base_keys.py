import json
import logging
import os
import time
import tempfile
from typing import List, Dict, Any

from openai import OpenAI, AzureOpenAI
logger = logging.getLogger(__name__)

USE_AZURE = os.getenv("USE_AZURE", "false").lower() == "true"
MODEL = os.getenv("BATCHING_MODEL") if USE_AZURE else os.getenv("MODEL")


def _supports_temperature(model_name: str | None) -> bool:
    """Reasoning models like gpt-6-luna reject custom temperature (only default 1 is supported)."""
    return "luna" not in (model_name or "").lower()


class AgentConfig:
    def __init__(self, name: str, pydantic_model: Any, prompt_text: str, model_name= MODEL, temperature=0.3, use_previous_analysis=False):
        self.name = name
        self.pydantic_model = pydantic_model
        self.prompt_text = prompt_text
        self.model_name = model_name
        self.temperature = temperature
        self.use_previous_analysis = use_previous_analysis

        schema = pydantic_model.model_json_schema()
        self.response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": pydantic_model.__name__,
                "schema": schema,
                "strict": False
            }
        }



class BatchMultiAgentRunner:

    def __init__(self, agents):
        from aiflow.workflow.agents.llm_batching import BATCH_OPENAI_CLIENT
        self.agents = agents
        self.client = BATCH_OPENAI_CLIENT

    def run(self, histories: List[str]) -> Dict[str, List[Dict[str, Any]]]:

        results: Dict[str, List[Dict[str, Any]]] = {
            agent.name: [{"profile": None, "raw": None} for _ in histories]
            for agent in self.agents
        }

        requests = []
        job_map = {}

        req_counter = 0

        for h_idx, history in enumerate(histories):
            for agent in self.agents:

                custom_id = f"{agent.name}_{h_idx}_{req_counter}"
                req_counter += 1

                body = {
                    "model": agent.model_name,
                    "messages": [
                        {"role": "system", "content": agent.prompt_text},
                        {"role": "user", "content": history}
                    ],
                    "response_format": agent.response_format
                }
                if agent.temperature is not None and _supports_temperature(agent.model_name):
                    body["temperature"] = agent.temperature

                requests.append({
                    "custom_id": custom_id,
                    "method": "POST",
                    "url": "/v1/chat/completions",
                    "body": body
                })

                job_map[custom_id] = {
                    "agent_name": agent.name,
                    "history_index": h_idx
                }

        logger.info(f"Prepared {len(requests)} batch requests")

        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".jsonl") as f:
            for r in requests:
                f.write(json.dumps(r) + "\n")
            temp_path = f.name

        with open(temp_path, "rb") as f:
            batch_file = self.client.files.create(file=f, purpose="batch")

        batch_job = self.client.batches.create(
            input_file_id=batch_file.id,
            endpoint="/v1/chat/completions",
            completion_window="24h"
        )

        logger.info(f"Batch job created {batch_job.id}")

        while True:
            job = self.client.batches.retrieve(batch_job.id)
            if job.status in ["completed", "failed", "cancelled"]:
                logger.info(f"Batch finished: {job.status}")
                break
            time.sleep(5)

        output_file_id = getattr(job, "output_file_id", None)

        if not output_file_id and getattr(job, "result_files", None):
            output_file_id = job.result_files[0].id

        if not output_file_id:
            # A "completed" batch with no output_file_id means every request in
            # it failed (bad model/deployment name, content filtering, schema
            # errors, ...) -- the per-request reasons live in error_file_id,
            # not on the job itself, so pull that instead of failing silently.
            error_file_id = getattr(job, "error_file_id", None)
            error_text = None

            if error_file_id:
                try:
                    error_text = self.client.files.content(error_file_id).text
                except Exception:
                    logger.warning(
                        "Failed to fetch batch error file (batch=%s error_file_id=%s)",
                        batch_job.id, error_file_id,
                    )

            logger.error(
                "No output file found (batch=%s request_counts=%s errors=%s error_file=%s)",
                batch_job.id,
                getattr(job, "request_counts", None),
                getattr(job, "errors", None),
                error_text,
            )
            return results

        output_text = self.client.files.content(output_file_id).text
        lines = [l for l in output_text.splitlines() if l.strip()]

        for line in lines:
            try:
                data = json.loads(line)

                custom_id = data.get("custom_id")
                if custom_id not in job_map:
                    continue

                job_info = job_map[custom_id]
                agent_name = job_info["agent_name"]
                h_idx = job_info["history_index"]

                message = data["response"]["body"]["choices"][0]["message"]

                parsed = message.get("parsed")
                content = message.get("content")

                profile = None

                if parsed:
                    try:
                        agent = next(a for a in self.agents if a.name == agent_name)
                        validated = agent.pydantic_model.model_validate(parsed)
                        profile = validated.model_dump(
                            exclude_defaults=agent.name == "Enneagram Score"
                        )
                    except Exception:
                        logger.warning(f"Pydantic parse failed {agent_name}")

                results[agent_name][h_idx] = {
                    "profile": profile,
                    "raw": content
                }

            except Exception as e:
                logger.warning(f"Line parsing failed, Error {e}")

        with open("batch_results_new.json", "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=4)

        return results


# Direct (non-batch) calls must use the regular deployment: on Azure the
# BATCHING_MODEL deployment is a batch-only (Global-Batch) deployment.
DIRECT_MODEL = os.getenv("MODEL")
DIRECT_TIMEOUT_SECONDS = float(os.getenv("ANALYSIS_DIRECT_TIMEOUT", "180"))
DIRECT_MAX_WORKERS = int(os.getenv("ANALYSIS_DIRECT_MAX_WORKERS", "7"))


class DirectMultiAgentRunner:
    """Run every agent on a single conversation with direct chat-completion
    calls (no Batch API, no polling). Agents run in parallel threads.

    ``run`` returns the same shape as ``BatchMultiAgentRunner.run`` for one
    history: ``{agent_name: [{"profile": ..., "raw": ...}]}``, so the existing
    save logic can consume it unchanged.
    """

    def __init__(self, agents, model_name: str | None = DIRECT_MODEL):
        from aiflow.workflow.agents.llm_batching import OPENAI_CLIENT
        self.agents = agents
        self.model_name = model_name
        self.client = OPENAI_CLIENT.with_options(
            timeout=DIRECT_TIMEOUT_SECONDS, max_retries=2
        )

    def _run_agent(self, agent: AgentConfig, history: str) -> Dict[str, Any]:
        target_model = self.model_name or agent.model_name
        kwargs = {
            "model": target_model,
            "messages": [
                {"role": "system", "content": agent.prompt_text},
                {"role": "user", "content": history},
            ],
            "response_format": agent.response_format,
        }
        if agent.temperature is not None and _supports_temperature(target_model):
            kwargs["temperature"] = agent.temperature

        response = self.client.chat.completions.create(**kwargs)
        content = response.choices[0].message.content

        profile = None
        if content:
            try:
                validated = agent.pydantic_model.model_validate(json.loads(content))
                profile = validated.model_dump(
                    exclude_defaults=agent.name == "Enneagram Score"
                )
            except Exception:
                logger.warning("Pydantic parse failed %s", agent.name)

        return {"profile": profile, "raw": content}

    def run(self, history: str) -> Dict[str, List[Dict[str, Any]]]:
        from concurrent.futures import ThreadPoolExecutor

        results: Dict[str, List[Dict[str, Any]]] = {
            agent.name: [{"profile": None, "raw": None}] for agent in self.agents
        }
        if not history or not history.strip():
            return results

        workers = max(1, min(DIRECT_MAX_WORKERS, len(self.agents)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                agent.name: pool.submit(self._run_agent, agent, history)
                for agent in self.agents
            }
            for agent_name, future in futures.items():
                try:
                    results[agent_name][0] = future.result()
                except Exception:
                    # One failed agent must not drop the others' results.
                    logger.warning(
                        "Direct analysis agent failed | agent=%s", agent_name,
                        exc_info=True,
                    )

        return results

    def run_histories(self, histories: List[str]) -> Dict[str, List[Dict[str, Any]]]:
        """Temporary direct-call fallback for multiple user histories (used by nightly
        cron when the configured model does not yet support Azure Global-Batch, e.g. gpt-6-luna).
        Returns the exact same shape as BatchMultiAgentRunner.run(histories).
        """
        results: Dict[str, List[Dict[str, Any]]] = {
            agent.name: [{"profile": None, "raw": None} for _ in histories]
            for agent in self.agents
        }
        for h_idx, history in enumerate(histories):
            single_result = self.run(history)
            for agent in self.agents:
                results[agent.name][h_idx] = single_result[agent.name][0]
        return results
