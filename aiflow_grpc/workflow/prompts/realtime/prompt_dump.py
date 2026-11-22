import hashlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path


logger = logging.getLogger(__name__)
_PROMPT_FILE_PREFIX = "realtime_prompt_"
_MODEL_DATA_FILE_PREFIX = "realtime_model_data_"


def _prompt_dump_enabled():
    return _boolean_setting("REALTIME_PROMPT_DUMP_ENABLED")


def _boolean_setting(name):
    value = os.getenv(name, "false").strip().lower()
    if value in {"true", "1", "yes", "on"}:
        return True
    if value in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean value")


def _retention_days():
    raw_days = os.getenv("REALTIME_PROMPT_DUMP_RETENTION_DAYS", "7")
    try:
        days = int(raw_days)
    except ValueError as exc:
        raise ValueError(
            "REALTIME_PROMPT_DUMP_RETENTION_DAYS must be an integer"
        ) from exc
    if days <= 0:
        raise ValueError(
            "REALTIME_PROMPT_DUMP_RETENTION_DAYS must be greater than zero"
        )
    return days


def _prompt_dump_directory():
    project_root = Path(__file__).resolve().parents[4]
    configured_directory = os.getenv("REALTIME_PROMPT_DUMP_DIR")
    if configured_directory:
        directory = Path(configured_directory).expanduser()
        if not directory.is_absolute():
            directory = project_root / directory
        return directory.resolve()
    return project_root / "logs" / "realtime_prompts"


def _session_filename(session_key):
    session_value = str(session_key)
    session_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", session_value).strip("_-")
    session_slug = session_slug[:48] or "session"
    session_digest = hashlib.sha256(session_value.encode("utf-8")).hexdigest()[:12]
    return f"{_PROMPT_FILE_PREFIX}{session_slug}_{session_digest}.txt"


def _remove_expired_prompt_files(directory, retention_days, now=None):
    cutoff = (time.time() if now is None else now) - retention_days * 86400
    for path in directory.glob(f"{_PROMPT_FILE_PREFIX}*.txt"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except FileNotFoundError:
            continue


def dump_final_realtime_prompt(session_key, prompt):
    """Persist the final prompt for one session when explicitly enabled."""
    if not _prompt_dump_enabled():
        return None

    directory = _prompt_dump_directory()
    retention_days = _retention_days()
    temporary_path = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        _remove_expired_prompt_files(directory, retention_days)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=directory,
            prefix=".realtime_prompt_",
            suffix=".tmp",
            delete=False,
        ) as prompt_file:
            temporary_path = Path(prompt_file.name)
            prompt_file.write(prompt)
            prompt_file.write("\n")

        prompt_path = directory / _session_filename(session_key)
        os.replace(temporary_path, prompt_path)
        logger.info(
            "Saved final realtime prompt snapshot for session digest=%s "
            "characters=%d path=%s",
            hashlib.sha256(str(session_key).encode("utf-8")).hexdigest()[:12],
            len(prompt),
            prompt_path,
        )
        return prompt_path
    except OSError:
        logger.exception(
            "Could not save final realtime prompt snapshot for session digest=%s",
            hashlib.sha256(str(session_key).encode("utf-8")).hexdigest()[:12],
        )
        raise
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def dump_realtime_model_data(session_key, model_data):
    """Persist the structured data supplied to a realtime agent when enabled."""
    if not _boolean_setting("REALTIME_MODEL_DATA_DUMP_ENABLED"):
        return None

    project_root = Path(__file__).resolve().parents[4]
    configured_directory = os.getenv("REALTIME_MODEL_DATA_DUMP_DIR")
    directory = Path(configured_directory).expanduser() if configured_directory else (
        project_root / "logs" / "realtime_model_data"
    )
    if not directory.is_absolute():
        directory = project_root / directory
    directory = directory.resolve()
    retention_days = _retention_days()
    temporary_path = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - retention_days * 86400
        for path in directory.glob(f"{_MODEL_DATA_FILE_PREFIX}*.json"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except FileNotFoundError:
                continue

        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=directory,
            prefix=f".{_MODEL_DATA_FILE_PREFIX}",
            suffix=".tmp",
            delete=False,
        ) as data_file:
            temporary_path = Path(data_file.name)
            json.dump(model_data, data_file, ensure_ascii=False, indent=2, default=str)
            data_file.write("\n")

        session_value = str(session_key)
        session_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", session_value).strip("_-")
        session_slug = session_slug[:48] or "session"
        session_digest = hashlib.sha256(session_value.encode("utf-8")).hexdigest()[:12]
        data_path = directory / (
            f"{_MODEL_DATA_FILE_PREFIX}{session_slug}_{session_digest}.json"
        )
        os.replace(temporary_path, data_path)
        logger.info(
            "Saved realtime model data snapshot for session digest=%s path=%s",
            session_digest,
            data_path,
        )
        return data_path
    except OSError:
        logger.exception(
            "Could not save realtime model data snapshot for session digest=%s",
            hashlib.sha256(str(session_key).encode("utf-8")).hexdigest()[:12],
        )
        raise
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
