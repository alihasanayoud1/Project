from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0121_userdata_source_meta'),
    ]

    operations = [
        migrations.AddField(
            model_name='usersession',
            name='last_session_mood',
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='Last session mood. Technical labels: start_mood_context, end_mood_context, '
                          'start_mood_evidence_source_quote, end_mood_evidence_source_quote. '
                          'Each label also stores a confidence from 0 to 1.',
                null=True,
            ),
        ),
    ]
