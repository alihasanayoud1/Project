import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0117_userdata_source_profiling'),
    ]

    operations = [
        migrations.AddField(
            model_name='userdata',
            name='priority',
            field=models.PositiveSmallIntegerField(
                blank=True, null=True,
                validators=[django.core.validators.MaxValueValidator(100)],
                help_text='0–100. When the realtime prompt is over its token limit, the lowest priority items '
                          'are left out first. Empty: a default from the item\'s type, status, certainty and age '
                          '(core/managers/prompt_priority.py).',
            ),
        ),
    ]
