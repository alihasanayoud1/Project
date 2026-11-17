from django.apps import AppConfig

class AiflowConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'aiflow'

    def ready(self):
        import aiflow.signals