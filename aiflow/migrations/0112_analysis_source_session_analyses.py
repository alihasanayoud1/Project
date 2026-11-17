from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0111_history_transcript_status'),
    ]

    operations = [
        migrations.AddField(
            model_name='analysis',
            name='source',
            field=models.CharField(
                choices=[('daily', 'Daily cron (batch)'), ('session', 'Session close')],
                db_index=True,
                default='daily',
                help_text='daily = nightly batch cron over all the day\'s sessions; '
                          'session = run once for a single session when it closes.',
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name='usersession',
            name='is_session_analyses',
            field=models.BooleanField(default=False),
        ),
    ]
