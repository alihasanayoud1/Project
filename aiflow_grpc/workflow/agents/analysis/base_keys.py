import json
import logging
import time
import tempfile
from concurrent.futures import ThreadPoolExecutor
from typing import List, Dict, Any

from aiflow.ai_config import BATCH_ENABLED, BATCH_MODEL as MODEL, USE_BEDROCK
logger = logging.getLogger(__name__)

# BATCH_ENABLED: OpenAI Batch API / Bedrock batch jobs (bedrock_batch.py).
# Otherwise every request is a direct call, DIRECT_CONCURRENCY at a time.
DIRECT_CONCURRENCY = 4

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
        self.agents = agents
        if USE_BEDROCK:
            self.client = None
        else:
            from aiflow.workflow.agents.llm_clients import OPENAI_CLIENT
            self.client = OPENAI_CLIENT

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

                requests.append({
                    "custom_id": custom_id,
                    "method": "POST",
                    "url": "/v1/chat/completions",
                    "body": {
                        "model": agent.model_name,
                        "temperature": agent.temperature,
                        "messages": [
                            {"role": "system", "content": agent.prompt_text},
                            {"role": "user", "content": history}
                        ],
                        "response_format": agent.response_format
                    }
                })

                job_map[custom_id] = {
                    "agent_name": agent.name,
                    "history_index": h_idx
                }

        logger.info(f"Prepared {len(requests)} batch requests")

        if USE_BEDROCK:
            return self._run_bedrock(requests, job_map, results)
        if not BATCH_ENABLED:
            return self._run_openai_direct(requests, job_map, results)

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

    def _run_bedrock(self, requests, job_map, results):
        from aiflow.workflow.agents.analysis.bedrock_batch import converse_input, run_bedrock_batch

        inputs = {}
        for request in requests:
            body = request["body"]
            schema = body["response_format"]["json_schema"]["schema"]
            inputs[request["custom_id"]] = converse_input(
                system_prompt=body["messages"][0]["content"],
                user_text=body["messages"][1]["content"],
                temperature=body["temperature"],
                json_schema=schema,
            )

        return self._fill_results(run_bedrock_batch(inputs, use_job=BATCH_ENABLED), job_map, results)

    def _run_openai_direct(self, requests, job_map, results):
        def call(request):
            try:
                response = self.client.chat.completions.create(**request["body"])
                return request["custom_id"], response.choices[0].message.content
            except Exception as e:
                logger.warning("Direct analysis call failed (request=%s): %s", request["custom_id"], e)
                return request["custom_id"], None

        with ThreadPoolExecutor(max_workers=DIRECT_CONCURRENCY) as pool:
            texts = {custom_id: text for custom_id, text in pool.map(call, requests) if text}
        return self._fill_results(texts, job_map, results)

    @staticmethod
    def _fill_results(texts, job_map, results):
        for custom_id, text in texts.items():
            job_info = job_map[custom_id]
            results[job_info["agent_name"]][job_info["history_index"]] = {
                "profile": None,
                "raw": text,
            }
        return results
