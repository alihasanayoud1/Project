# Merge the user-model branch (0108_user_data → 0110_user_model_evidence) with
# the session branch (0108_history_turn_key → 0112_session_resume_end_state).

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0110_user_model_evidence'),
        ('aiflow', '0112_session_resume_end_state'),
    ]

    operations = []
