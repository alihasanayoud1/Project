from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0120_user_data_definition'),
    ]

    operations = [
        migrations.AddField(
            model_name='userdata',
            name='source_meta',
            field=models.JSONField(
                blank=True, default=dict,
                help_text="Bookkeeping copied from the source row (a smart event's priority, retries, last error, "
                          "metadata and own timestamps), so the APIs can answer from UserData. Not versioned."),
        ),
    ]
