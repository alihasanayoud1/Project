from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0112_analysis_source_session_analyses'),
    ]

    operations = [
        migrations.AddField(
            model_name='usersession',
            name='session_metadata',
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='Per-session decisions kept for later review, such as the opening decision and its scores.',
                null=True,
            ),
        ),
    ]
