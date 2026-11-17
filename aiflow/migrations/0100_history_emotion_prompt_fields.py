# Generated migration for emotion prompt tracking

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0099_emotion_model'),
    ]

    operations = [
        migrations.AddField(
            model_name='history',
            name='is_emotion_prompt',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='history',
            name='emotion_class_prompted',
            field=models.CharField(blank=True, max_length=20, null=True),
        ),
    ]
