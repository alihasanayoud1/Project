import json
import tempfile
import time
from openai import OpenAI, AzureOpenAI
import logging
import os
from aiflow.core.database.tokens import save_response_token_usage
logger = logging.getLogger(__name__)

USE_AZURE = os.getenv("USE_AZURE", "false").lower() == "true"
MODEL = os.getenv("BATCHING_MODEL") if USE_AZURE else os.getenv("MODEL")

class BatchAgentRunner:
    def __init__(self, agents):
        if not USE_AZURE: 
            self.client = OpenAI(
                api_key=os.getenv("OPENAI_API_KEY")
            )
        else:
            self.client = AzureOpenAI(
                api_key=os.getenv("AZURE_BATCHING_KEY"),
                azure_endpoint=os.getenv("AZURE_BATCHING_ENDPOINT"),
                api_version=os.getenv("AZURE_BATCHING_VERSION")
            )

        self.agents = agents

    def run(self, payload):
        requests = []
        job_map = []

        for agent in self.agents:
            for item in payload:
                body = {
                    "model": agent["model"],
                    "messages": [
                        {"role": "system", "content": agent["prompt"]},
                        {"role": "user", "content": item["text"]}
                    ],
                    "temperature": 0.3,
                    "max_completion_tokens": 2000
                }

                requests.append({
                    "custom_id": f"{agent['name']}__{item['user'].id}",
                    "method": "POST",
                    "url": "/v1/chat/completions",
                    "body": body
                })

                job_map.append({
                    "agent_name": agent["name"],
                    "user": item["user"],
                    "sessions": item["sessions"]
                })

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

        logger.info(f"Old batch job created with ID {batch_job.id}, waiting for completion...")

        while True:
            job = self.client.batches.retrieve(batch_job.id)
            if job.status in ["completed", "failed", "cancelled"]:
                logger.info(f"Old batch job status: {job.status}")
                break
            time.sleep(5)

        output = self.client.files.content(job.output_file_id).text
        results = []

        for job_item, line in zip(job_map, output.split("\n")):
            if not line.strip():
                continue

            data = json.loads(line)
            try:
                raw = data["response"]["body"]["choices"][0]["message"]["content"]
                logger.debug(f"[Old Agent {job_item['agent_name']}][User {job_item['user'].id}] Raw output: {raw}")

                save_response_token_usage(
                    stage="analysis",
                    model_name=job_item["agent_name"],
                    response=data.get("response", {}).get("body"),
                )

                results.append({
                    "agent_name": job_item["agent_name"],
                    "user": job_item["user"],
                    "sessions": job_item["sessions"],
                    "response": raw
                })

            except Exception as e:
                logger.warning(f"[Old Agent {job_item['agent_name']}][User {job_item['user'].id}] Parsing failed")
                results.append({
                    "agent_name": job_item["agent_name"],
                    "user": job_item["user"],
                    "sessions": job_item["sessions"],
                    "response": None
                })

        def json_serializer(obj):
            try:
                return obj.__dict__
            except AttributeError:
                return str(obj)

        output_path = "batch_results1.json"
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=4, default=json_serializer)

        logger.info(f"Results saved to {output_path}")
        return results