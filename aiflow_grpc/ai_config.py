"""AI provider settings, read once from the environment (.env).

Every provider-dependent part of the app (chat, agents, embeddings, analysis
batches) reads its settings from here. AI_PROVIDER alone picks the provider
for all of them: "openai" or "bedrock" (AWS Bedrock).

    AI_PROVIDER         openai | bedrock   (required)
    TEXT_MODEL          model id on AI_PROVIDER
    EMBEDDING_MODEL     default text-embedding-3-small / global.cohere.embed-v4:0
    BATCH_ENABLED       true: analysis as provider batch jobs (OpenAI Batch API /
                        Bedrock batch inference); false: direct calls (default true)
    BATCH_MODEL         default TEXT_MODEL

    OPENAI_API_KEY      AI_PROVIDER=openai

    BEDROCK_REGION      AI_PROVIDER=bedrock. Text models run on the Converse API
                        (through LiteLLM), embeddings on InvokeModel.
    BEDROCK_API_KEY     optional: without it, the AWS credential chain
    BEDROCK_BATCH_ROLE_ARN, BEDROCK_BATCH_S3_BUCKET, BEDROCK_BATCH_MIN_RECORDS
                        Bedrock batch jobs only (BATCH_ENABLED=true)
"""
import os

OPENAI = "openai"
BEDROCK = "bedrock"

# Must match the VectorField(dimensions=...) columns in models.py.
EMBEDDING_DIMENSIONS = 1536
# Both return EMBEDDING_DIMENSIONS-long vectors (Titan V2 on Bedrock stops at 1024).
# Cohere Embed v4 can't be invoked on demand by its model ID in some regions
# (e.g. ap-southeast-1); its global inference profile works everywhere.
_DEFAULT_EMBEDDING_MODELS = {
    OPENAI: "text-embedding-3-small",
    BEDROCK: "global.cohere.embed-v4:0",
}


# Replaced by AI_PROVIDER / BATCH_ENABLED / EMBEDDING_MODEL / BATCH_MODEL.
_LEGACY_KEYS = (
    "USE_AZURE", "USE_BEDROCK", "USE_BEDROCK_EMBEDDINGS", "USE_BEDROCK_BATCH",
    "BEDROCK_EMBEDDING_MODEL", "BEDROCK_BATCH_MODEL",
)


def _provider():
    # No default: a .env without AI_PROVIDER (e.g. one still using
    # USE_BEDROCK) would otherwise send its Bedrock model ids to OpenAI.
    legacy = [key for key in _LEGACY_KEYS if key in os.environ]
    if legacy:
        raise RuntimeError(f"Remove {', '.join(legacy)} from .env; set AI_PROVIDER=openai|bedrock instead")
    value = (os.getenv("AI_PROVIDER") or "").strip().lower()
    if value not in (OPENAI, BEDROCK):
        raise RuntimeError(f"AI_PROVIDER must be '{OPENAI}' or '{BEDROCK}', got {value!r}")
    return value


AI_PROVIDER = _provider()
TEXT_MODEL = os.getenv("TEXT_MODEL")

# Vectors from different models cannot be compared, so changing AI_PROVIDER or
# EMBEDDING_MODEL means re-embedding the stored rows (see backfill_history_embeddings).
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL") or _DEFAULT_EMBEDDING_MODELS[AI_PROVIDER]

BATCH_ENABLED = os.getenv("BATCH_ENABLED", "true").strip().lower() == "true"
BATCH_MODEL = os.getenv("BATCH_MODEL") or TEXT_MODEL

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

BEDROCK_REGION = os.getenv("BEDROCK_REGION")
BEDROCK_API_KEY = os.getenv("BEDROCK_API_KEY")
BEDROCK_BATCH_ROLE_ARN = os.getenv("BEDROCK_BATCH_ROLE_ARN")
# Accepts "bucket" or "s3://bucket".
BEDROCK_BATCH_S3_BUCKET = (os.getenv("BEDROCK_BATCH_S3_BUCKET") or "").removeprefix("s3://").strip("/")
# Bedrock's "Minimum number of records per batch inference job" quota.
BEDROCK_BATCH_MIN_RECORDS = int(os.getenv("BEDROCK_BATCH_MIN_RECORDS") or "100")

USE_BEDROCK = AI_PROVIDER == BEDROCK


def use_bedrock_api_key_for_boto3():
    """boto3 >= 1.39 authenticates with a Bedrock API key read from
    AWS_BEARER_TOKEN_BEDROCK; without one it falls back to IAM credentials."""
    if BEDROCK_API_KEY:
        os.environ.setdefault("AWS_BEARER_TOKEN_BEDROCK", BEDROCK_API_KEY)
