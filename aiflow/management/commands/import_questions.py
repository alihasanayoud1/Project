import json
from django.core.management.base import BaseCommand
from aiflow.models import Question
from aiflow.utils.embeddings import get_embedding 

class Command(BaseCommand):
    help = "Import questions from JSON file"

    def add_arguments(self, parser):
        parser.add_argument('file_path', type=str, help='Path to JSON file')

    def handle(self, *args, **kwargs):
        file_path = kwargs['file_path']

        with open(file_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        count = 0

        for item in data:
            try:
                main_question = item.get("mainQuestion", "").strip()
                if not main_question:
                    continue

                answers = item.get("subquestions", [])
                dimension = item.get("dimension")
                facet = item.get("facet")
                test_type = item.get("testType")

                data = f"""
                Dimension: {dimension}
                Facet: {facet}
                Main Question: {main_question}
                """.strip()
                
                embedding = get_embedding(data)

                if test_type =="ENNEAGRAM":
                    dimension= facet = None
                
                obj, created = Question.objects.update_or_create(
                    question_id=item["id"],
                    defaults={
                        "question_text": main_question,
                        "answers": answers,
                        "test_type":test_type,
                        "embedding": embedding,
                        "dimension": dimension,
                        "facet": facet,
                    }
                )
                    
                count += 1
                if created:
                    self.stdout.write(self.style.SUCCESS(f"Created: {obj.question_id}"))
                else:
                    self.stdout.write(self.style.WARNING(f"Updated: {obj.question_id}"))

            except Exception as e:
                self.stderr.write(f"Error with ID {item.get('id')}: {e}")

        self.stdout.write(self.style.SUCCESS(f"\nDone. Imported {count} questions"))