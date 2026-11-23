"""Analysis on AWS Bedrock (AI_PROVIDER=bedrock).

Records use the Converse format, so any Bedrock text model works. With
BATCH_ENABLED=true a run with at least BEDROCK_BATCH_MIN_RECORDS records
becomes a Bedrock batch inference job (S3 in/out, run by
BEDROCK_BATCH_ROLE_ARN); otherwise, or for a smaller run, which Bedrock would
reject, the records are sent as direct Converse calls.
"""
import json
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from aiflow.ai_config import (
    BATCH_MODEL,
    BEDROCK_BATCH_MIN_RECORDS as MIN_RECORDS,
    BEDROCK_BATCH_ROLE_ARN as ROLE_ARN,
    BEDROCK_BATCH_S3_BUCKET as S3_BUCKET,
    BEDROCK_REGION as REGION,
    use_bedrock_api_key_for_boto3,
)

logger = logging.getLogger(__name__)

S3_PREFIX = "kaion-batch"
MAX_TOKENS = 4096
CONCURRENCY = 4
POLL_SECONDS = 60

DONE_STATUSES = {"Completed", "PartiallyCompleted"}
FAILED_STATUSES = {"Failed", "Stopped", "Expired"}


def converse_input(system_prompt, user_text, temperature, json_schema=None):
    """One Converse request body. Converse has no response_format, so the
    JSON schema the OpenAI path enforces is given as an instruction."""
    if json_schema:
        system_prompt = (
            f"{system_prompt}\n\nRespond with a single JSON object only, no other text, "
            f"matching this JSON schema:\n{json.dumps(json_schema, ensure_ascii=False)}"
        )
    return {
        "system": [{"text": system_prompt}],
        "messages": [{"role": "user", "content": [{"text": user_text}]}],
        "inferenceConfig": {"temperature": temperature, "maxTokens": MAX_TOKENS},
    }


def run_bedrock_batch(inputs: dict, use_job: bool = True) -> dict:
    """inputs: {request_id: converse_input(...)}. Returns {request_id: text};
    failed requests are left out. use_job=False always calls directly."""
    if not inputs:
        return {}
    if not BATCH_MODEL:
        raise RuntimeError("Set BATCH_MODEL (or TEXT_MODEL) when AI_PROVIDER=bedrock")
    if not use_job:
        return _run_direct(inputs)
    if len(inputs) < MIN_RECORDS:
        logger.info(
            "Bedrock batch: %s requests is below the %s-record job minimum; calling directly",
            len(inputs), MIN_RECORDS,
        )
        return _run_direct(inputs)
    return _run_job(inputs)


def _client(service):
    use_bedrock_api_key_for_boto3()

    import boto3

    return boto3.client(service, region_name=REGION)


def _output_text(converse_output) -> str | None:
    blocks = converse_output.get("output", {}).get("message", {}).get("content", [])
    text = "".join(block["text"] for block in blocks if "text" in block).strip()
    if text.startswith("```"):
        # ```json ... ``` around the object: keep the object only.
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    return text or None


def _run_direct(inputs):
    runtime = _client("bedrock-runtime")

    def call(item):
        request_id, body = item
        try:
            return request_id, _output_text(runtime.converse(modelId=BATCH_MODEL, **body))
        except Exception as e:
            logger.warning("Bedrock converse failed (request=%s): %s", request_id, e)
            return request_id, None

    with ThreadPoolExecutor(max_workers=max(1, CONCURRENCY)) as pool:
        results = dict(pool.map(call, inputs.items()))
    return {request_id: text for request_id, text in results.items() if text}


def _run_job(inputs):
    if not (ROLE_ARN and S3_BUCKET):
        raise RuntimeError(
            "Set BEDROCK_BATCH_ROLE_ARN and BEDROCK_BATCH_S3_BUCKET for Bedrock batch jobs"
        )
    s3 = _client("s3")
    bedrock = _client("bedrock")

    job_name = f"kaion-analysis-{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"
    job_prefix = f"{S3_PREFIX}/{job_name}"
    input_key = f"{job_prefix}/input.jsonl"
    output_prefix = f"{job_prefix}/output/"

    # Record ids are kept short and plain; the caller's ids may contain spaces.
    record_ids = {f"r{index:06d}": request_id for index, request_id in enumerate(inputs)}
    lines = [
        json.dumps({"recordId": record_id, "modelInput": inputs[request_id]}, ensure_ascii=False)
        for record_id, request_id in record_ids.items()
    ]
    s3.put_object(Bucket=S3_BUCKET, Key=input_key, Body="\n".join(lines).encode("utf-8"))

    job_arn = bedrock.create_model_invocation_job(
        jobName=job_name,
        roleArn=ROLE_ARN,
        modelId=BATCH_MODEL,
        modelInvocationType="Converse",
        inputDataConfig={"s3InputDataConfig": {"s3Uri": f"s3://{S3_BUCKET}/{input_key}"}},
        outputDataConfig={"s3OutputDataConfig": {"s3Uri": f"s3://{S3_BUCKET}/{output_prefix}"}},
    )["jobArn"]
    logger.info("Bedrock batch job created %s (%s records)", job_arn, len(lines))

    try:
        while True:
            try:
                job = bedrock.get_model_invocation_job(jobIdentifier=job_arn)
            except Exception as e:
                # A throttled status check must not end the run: the finally
                # below would delete the input of a job that is still running.
                logger.warning("Bedrock batch status check failed (%s): %s", job_arn, e)
                time.sleep(POLL_SECONDS)
                continue
            status = job["status"]
            if status in DONE_STATUSES:
                logger.info("Bedrock batch finished: %s", status)
                break
            if status in FAILED_STATUSES:
                logger.error("Bedrock batch %s: %s (%s)", status, job.get("message"), job_arn)
                return {}
            time.sleep(POLL_SECONDS)

        results = {}
        for key in _list_keys(s3, output_prefix):
            if not key.endswith(".jsonl.out"):
                continue  # manifest.json.out holds counts only
            body = s3.get_object(Bucket=S3_BUCKET, Key=key)["Body"].read().decode("utf-8")
            for line in body.splitlines():
                if not line.strip():
                    continue
                record = json.loads(line)
                request_id = record_ids.get(record.get("recordId"))
                if request_id is None:
                    continue
                if "modelOutput" not in record:
                    logger.warning("Bedrock batch record failed (%s): %s", request_id, record.get("error"))
                    continue
                text = _output_text(record["modelOutput"])
                if text:
                    results[request_id] = text
        logger.info("Bedrock batch: %s/%s records returned text", len(results), len(lines))
        return results
    finally:
        # The files hold users' conversations; nothing needs them once read.
        _delete_prefix(s3, job_prefix)


def _list_keys(s3, prefix):
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=S3_BUCKET, Prefix=prefix):
        for obj in page.get("Contents", []):
            yield obj["Key"]


def _delete_prefix(s3, prefix):
    try:
        keys = [{"Key": key} for key in _list_keys(s3, prefix + "/")]
        for start in range(0, len(keys), 1000):
            s3.delete_objects(Bucket=S3_BUCKET, Delete={"Objects": keys[start:start + 1000]})
    except Exception:
        logger.warning("Failed to delete Bedrock batch files under %s", prefix, exc_info=True)
