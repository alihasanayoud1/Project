#!/usr/bin/env python
import os
import sys
import warnings
from pathlib import Path
from dotenv import load_dotenv
import django

# ------------------ Ignore Warnings ------------------
warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", category=ResourceWarning)

# ------------------ Load Environment ------------------
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(".env")

DEPLOY = os.getenv("DEPLOY")

def main():
    if DEPLOY in ["dev", "stg", "prod"]:
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "chatbot.stg")
    else:
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "chatbot.local")
    django.setup()
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django."
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()