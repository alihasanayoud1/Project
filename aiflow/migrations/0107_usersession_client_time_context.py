from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("aiflow", "0106_smartevent_outcome_smartevent_recurrence_key"),
    ]

    operations = [
        migrations.AddField(
            model_name="usersession",
            name="client_time_context",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
