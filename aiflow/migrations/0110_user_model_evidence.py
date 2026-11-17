# Conversation Orchestration & User-Model Logic: evidence status, model
# layers and session-end synthesis on top of UserData.

from django.db import migrations, models

DATA_TYPE_CHOICES = [
    ('entity_memory', 'Entity memory'),
    ('kpi_result', 'KPI result'),
    ('goal_challenge', 'Goal / challenge'),
    ('smart_event', 'Smart event'),
    ('goal_state', 'Goal (Point A → Point B)'),
    ('observation', 'Observed pattern'),
    ('hypothesis', 'Working hypothesis'),
    ('open_loop', 'Open loop'),
]
SOURCE_CHOICES = [
    ('memory_extractor', 'Memory extractor (conversation)'),
    ('kpi_backend', 'KPI backend API'),
    ('goals_agent', 'Long-term goals agent'),
    ('smart_event', 'Smart event system'),
    ('user_edit', 'User edit'),
    ('session_synthesis', 'Session-end synthesis'),
]
LAYER_CHOICES = [
    ('self_reported', 'Self-reported'),
    ('contextual', 'Contextual'),
    ('profiling', 'Profiling'),
    ('objective', 'Objective / behavioral'),
]
STATUS_CHOICES = [
    ('confirmed', 'Confirmed by the user'),
    ('supported', 'Supported by several signals'),
    ('hypothesis', 'Working hypothesis'),
    ('rejected', 'Contradicted / rejected'),
    ('unknown', 'Unknown / insufficient data'),
]

# Same defaults as aiflow.core.database.user_data.TYPE_DEFAULTS for the types
# that already have rows.
EXISTING_DEFAULTS = {
    'entity_memory': ('self_reported', 'confirmed'),
    'smart_event': ('self_reported', 'confirmed'),
    'kpi_result': ('objective', 'supported'),
    'goal_challenge': ('contextual', 'hypothesis'),
}


def backfill_layer_and_status(apps, schema_editor):
    UserData = apps.get_model('aiflow', 'UserData')
    UserDataFeedback = apps.get_model('aiflow', 'UserDataFeedback')
    for data_type, (layer, status) in EXISTING_DEFAULTS.items():
        UserData.objects.filter(data_type=data_type).update(layer=layer, evidence_status=status)

    # Feedback given before this migration: apply the latest whole-item
    # reaction, as record_feedback now does.
    status_by_feedback = {
        'agree': 'confirmed',
        'partially_agree': 'supported',
        'unsure': 'hypothesis',
        'disagree': 'rejected',
        'correction': 'rejected',
        'remove': 'rejected',
    }
    latest = {}
    for fb in (
        UserDataFeedback.objects.filter(aspect='')
        .exclude(user_data__data_type='kpi_result')
        .exclude(status='applied')
        .order_by('created_at')
        .values('user_data_id', 'feedback_type', 'created_at')
    ):
        latest[fb['user_data_id']] = fb
    for user_data_id, fb in latest.items():
        status = status_by_feedback.get(fb['feedback_type'])
        if status:
            UserData.objects.filter(pk=user_data_id).update(
                evidence_status=status, status_changed_at=fb['created_at'],
            )


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0109_chat_message'),
    ]

    operations = [
        migrations.AlterField(
            model_name='userdata',
            name='data_type',
            field=models.CharField(choices=DATA_TYPE_CHOICES, db_index=True, max_length=30),
        ),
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
        migrations.AddField(
            model_name='userdata',
            name='layer',
            field=models.CharField(blank=True, choices=LAYER_CHOICES, default='', max_length=20),
        ),
        migrations.AddField(
            model_name='userdata',
            name='evidence_status',
            field=models.CharField(choices=STATUS_CHOICES, db_index=True, default='unknown', max_length=20),
        ),
        migrations.AddField(
            model_name='userdata',
            name='confidence',
            field=models.FloatField(blank=True, help_text='0–1. How sure we are that the value is true.', null=True),
        ),
        migrations.AddField(
            model_name='userdata',
            name='half_life_days',
            field=models.FloatField(
                blank=True, null=True,
                help_text='How fast the item loses relevance (a meeting tomorrow decays fast, a life goal slowly). '
                          'Empty means no decay.',
            ),
        ),
        migrations.AddField(
            model_name='userdata',
            name='aspect_status',
            field=models.JSONField(
                blank=True, default=dict,
                help_text='Evidence status per part of a list value, e.g. one goal title inside goals.explicitGoals.',
            ),
        ),
        migrations.AddField(
            model_name='userdata',
            name='status_changed_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='userdataversion',
            name='evidence_status',
            field=models.CharField(blank=True, choices=STATUS_CHOICES, default='', max_length=20),
        ),
        migrations.AddField(
            model_name='usersession',
            name='session_synthesis',
            field=models.JSONField(
                blank=True, default=dict, null=True,
                help_text='Session-end user-model update: facts, observations, hypotheses, validations, '
                          'rejections, goal changes, progress, open loops.',
            ),
        ),
        migrations.AddField(
            model_name='userprofile',
            name='initial_synthesis_offered_at',
            field=models.DateTimeField(
                blank=True, null=True,
                help_text='When KAION first offered the user its early picture of them (Orchestration §6).',
            ),
        ),
        migrations.RunPython(backfill_layer_and_status, migrations.RunPython.noop),
    ]
