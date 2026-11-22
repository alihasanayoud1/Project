from django.db import migrations, models

SOURCE_CHOICES = [
    ('memory_extractor', 'Memory extractor (conversation)'),
    ('kpi_backend', 'KPI backend API'),
    ('goals_agent', 'Long-term goals agent'),
    ('smart_event', 'Smart event system'),
    ('user_edit', 'User edit'),
    ('session_synthesis', 'Session-end synthesis'),
    ('profiling_service', 'Profiling service'),
]


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0116_userdataevidence_topic'),
    ]

    operations = [
        migrations.AlterField(
            model_name='userdata',
            name='source',
            field=models.CharField(choices=SOURCE_CHOICES, max_length=30),
        ),
        migrations.AlterField(
            model_name='userdataversion',
            name='source',
            field=models.CharField(choices=SOURCE_CHOICES, max_length=30),
        ),
    ]
