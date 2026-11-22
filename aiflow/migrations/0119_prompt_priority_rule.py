import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    """Prompt priority moves from each user's rows to rules for all users."""

    dependencies = [
        ('aiflow', '0118_userdata_priority'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='userdata',
            name='priority',
        ),
        migrations.CreateModel(
            name='PromptPriorityRule',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.CharField(
                    choices=[('entity', 'Entity fact'), ('item', 'User model item'), ('block', 'Profile block')],
                    max_length=10)),
                ('section', models.CharField(
                    blank=True, default='', max_length=20,
                    choices=[('', 'Any section'), ('validated', 'Validated'), ('provisional', 'Provisional'),
                             ('profile', 'Profile tendencies'), ('open_loops', 'Open loops'),
                             ('unknown', 'Unknown (gaps)')],
                    help_text='User model items only: limit the rule to one section.')),
                ('match', models.CharField(
                    max_length=120,
                    help_text='Entity: a path or its category (professional.job, current, health.*). '
                              'Item: a type (goal_state, observation, hypothesis, open_loop, goal_challenge, gap), '
                              'a domain (strength, objective_link, profile_trait) or a key (profile_*). '
                              'Block: measured_profile, enneagram or insight_guidance. '
                              'A trailing * matches any continuation; the most specific rule wins.')),
                ('priority', models.PositiveSmallIntegerField(
                    help_text='0–100. Higher stays longer in the prompt.',
                    validators=[django.core.validators.MaxValueValidator(100)])),
                ('is_active', models.BooleanField(default=True)),
                ('note', models.CharField(blank=True, default='', max_length=255)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={'ordering': ['kind', 'section', 'match']},
        ),
        migrations.AddConstraint(
            model_name='promptpriorityrule',
            constraint=models.UniqueConstraint(fields=('kind', 'section', 'match'), name='prompt_priority_rule_unique'),
        ),
    ]
