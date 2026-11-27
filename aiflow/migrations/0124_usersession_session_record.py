from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0123_usersession_emotional_change_and_follow_up'),
    ]

    operations = [
        migrations.AddField(
            model_name='usersession',
            name='session_record',
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='Session record for the closed session. Technical labels: '
                          'agency_gained, agency_gained_source_quote, '
                          'cognitive_readiness, cognitive_readiness_source_quote, '
                          'self_awareness, self_awareness_source_quote. '
                          'Each label also stores a confidence from 0 to 1.',
                null=True,
            ),
        ),
    ]
