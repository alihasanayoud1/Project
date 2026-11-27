from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0122_usersession_last_session_mood'),
    ]

    operations = [
        migrations.AddField(
            model_name='usersession',
            name='session_emotional_change',
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='Emotional change from the start of the session to the end. '
                          'Technical labels: emotional_change, emotional_change_source_quote. '
                          'The label also stores emotional_change_confidence from 0 to 1.',
                null=True,
            ),
        ),
        migrations.AddField(
            model_name='usersession',
            name='session_follow_up',
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='Follow-up judgments at session end. Technical labels: '
                          'decision_action_readiness, decision_action_readiness_source_quote, '
                          'coping_readiness, coping_readiness_source_quote, '
                          'interpersonal_readiness, interpersonal_readiness_source_quote, '
                          'readiness_willingness_change, readiness_willingness_change_source_quote. '
                          'Each label also stores a confidence from 0 to 1.',
                null=True,
            ),
        ),
    ]
