import json

import pandas as pd
from django.core.management.base import BaseCommand

from aiflow.models import Game
from aiflow.utils.embeddings import get_embedding


class Command(BaseCommand):
    help = "Import games from Excel and JSON files"

    def add_arguments(self, parser):
        parser.add_argument(
            "excel_file",
            type=str,
            help="Path to Excel file",
        )
        parser.add_argument(
            "json_file",
            type=str,
            help="Path to JSON file",
        )

    def handle(self, *args, **kwargs):
        excel_file = kwargs["excel_file"]
        json_file = kwargs["json_file"]

        df = pd.read_excel(
            excel_file,
            sheet_name="Games",
        )

        with open(
            json_file,
            "r",
            encoding="utf-8",
        ) as f:
            json_data = json.load(f)

        json_games = json_data.get("data", [])

        games_by_title = {}

        for item in json_games:
            assets = item.get("assets") or {}
            titles = assets.get("titles") or {}

            title_en = self.clean_value(
                titles.get("en")
            )

            if title_en:
                games_by_title[
                    self.normalize_text(title_en)
                ] = item

        count = 0

        for index, row in df.iterrows():
            try:
                title = self.clean_value(
                    row.get("Game Title")
                )

                if not title:
                    continue

                json_game = games_by_title.get(
                    self.normalize_text(title),
                    {},
                )

                assets = json_game.get("assets") or {}
                titles = assets.get("titles") or {}
                descriptions = assets.get("descriptions") or {}
                images = assets.get("images") or {}

                game_data = {
                    "title": title,
                    "description": self.clean_value(
                        row.get("Description")
                    ),
                    "link": self.clean_value(
                        row.get("Link")
                    ),
                    "platforms": self.clean_value(
                        row.get("Platforms")
                    ),
                    "recommended_for": self.clean_value(
                        row.get("Recommended for")
                    ),
                    "may_help_with": self.clean_value(
                        row.get("May help with")
                    ),
                    "cognitive_skills": self.clean_value(
                        row.get("Cognitive Skills")
                    ),

                    "game_key": self.clean_value(
                        json_game.get("key")
                    ),
                    "json_skills": (
                        json_game.get("skills") or []
                    ),
                    "image_icon": self.clean_value(
                        images.get("icon")
                    ),
                    "title_en": self.clean_value(
                        titles.get("en")
                    ),
                    "title_es": self.clean_value(
                        titles.get("es")
                    ),
                    "description_en": self.clean_value(
                        descriptions.get("en")
                    ),
                    "description_es": self.clean_value(
                        descriptions.get("es")
                    ),
                }

                embedding_text = "\n".join(
                    f"{key}: {value}"
                    for key, value in game_data.items()
                    if value is not None
                    and value != ""
                    and value != []
                )

                embedding = get_embedding(
                    embedding_text
                )

                defaults = {
                    **game_data,
                    "embedding": embedding,
                }

                print(
                    "\n========== GAME DATA BEFORE INSERT =========="
                )
                print(
                    json.dumps(
                        game_data,
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                print(
                    f"embedding dimensions: "
                    f"{len(embedding) if embedding else 0}"
                )
                print(
                    "==============================================\n"
                )

                obj, created = Game.objects.update_or_create(
                    game_index=index + 1,
                    defaults=defaults,
                )

                count += 1

                message = (
                    f"Created: [{index + 1}] {title}"
                    if created
                    else f"Updated: [{index + 1}] {title}"
                )

                self.stdout.write(
                    self.style.SUCCESS(message)
                    if created
                    else self.style.WARNING(message)
                )

            except Exception as e:
                self.stderr.write(
                    f"Error at index {index}: {e}"
                )

        self.stdout.write(
            self.style.SUCCESS(
                f"\nDone. Imported {count} games"
            )
        )

    @staticmethod
    def normalize_text(value):
        return " ".join(
            str(value)
            .strip()
            .lower()
            .split()
        )

    @staticmethod
    def clean_value(value):
        if value is None:
            return None

        try:
            if pd.isna(value):
                return None
        except (TypeError, ValueError):
            pass

        if isinstance(value, float) and value.is_integer():
            return int(value)

        return str(value).strip()