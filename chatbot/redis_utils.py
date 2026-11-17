import os


def build_redis_url() -> str:
    explicit = os.getenv("REDIS_URL")
    if explicit:
        return explicit

    host = os.getenv("REDIS_HOST", "localhost")
    port = os.getenv("REDIS_PORT", "6379")
    password = os.getenv("REDIS_PASSWORD", "")
    username = os.getenv("REDIS_USERNAME", "")
    db = os.getenv("REDIS_DB", "0")
    tls = os.getenv("REDIS_TLS", "false").lower() == "true"
    scheme = "rediss" if tls else "redis"

    if username:
        auth = f"{username}:{password}@"
    elif password:
        auth = f":{password}@"
    else:
        auth = ""

    return f"{scheme}://{auth}{host}:{port}/{db}"
