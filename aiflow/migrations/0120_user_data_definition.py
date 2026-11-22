import django.core.validators
from django.db import migrations, models


def fill_catalog(apps, schema_editor):
    from aiflow.core.database.user_data_definitions import sync_user_data_definitions

    sync_user_data_definitions(apps.get_model("aiflow", "UserDataDefinition"))


class Migration(migrations.Migration):
    """Prompt priority rules become the catalog of user data kinds: each with
    a description, metadata and priority, filled from the entity schema."""

    dependencies = [
        ('aiflow', '0119_prompt_priority_rule'),
    ]

    operations = [
        migrations.RemoveConstraint(model_name='promptpriorityrule', name='prompt_priority_rule_unique'),
        migrations.RenameModel(old_name='PromptPriorityRule', new_name='UserDataDefinition'),
        migrations.RemoveField(model_name='userdatadefinition', name='note'),
        migrations.AddField(
            model_name='userdatadefinition',
            name='description',
            field=models.TextField(blank=True, default='', help_text='What this data is and how KAION uses it.'),
        ),
        migrations.AddField(
            model_name='userdatadefinition',
            name='metadata',
            field=models.JSONField(
                blank=True, default=dict,
                help_text='Tier, half-life, layer, sensitivity, where it comes from. Refreshed by the sync.'),
        ),
        migrations.AlterField(
            model_name='userdatadefinition',
            name='section',
            field=models.CharField(
                blank=True, default='', max_length=20,
                choices=[('', 'Any section'), ('validated', 'Validated'), ('provisional', 'Provisional'),
                         ('profile', 'Profile tendencies'), ('open_loops', 'Open loops'),
                         ('unknown', 'Unknown (gaps)')],
                help_text='User model items only: the section the definition applies to (empty: any).'),
        ),
        migrations.AlterField(
            model_name='userdatadefinition',
            name='match',
            field=models.CharField(
                max_length=120,
                help_text='Entity: a path or its category (professional.job, current, health.*). '
                          'Item: a type (goal_state, observation, hypothesis, open_loop, goal_challenge, gap), '
                          'a domain (strength, objective_link, profile_trait) or a key (profile_*). '
                          'Block: measured_profile, enneagram or insight_guidance. '
                          'A trailing * matches any continuation; the most specific definition wins.'),
        ),
        migrations.AlterField(
            model_name='userdatadefinition',
            name='priority',
            field=models.PositiveSmallIntegerField(
                validators=[django.core.validators.MaxValueValidator(100)],
                help_text='0–100, higher stays longer in the prompt. Entities and blocks use it as is; a user '
                          'model item uses it as its base, ±5 for certainty and up to −10 as it ages.'),
        ),
        migrations.AlterField(
            model_name='userdatadefinition',
            name='is_active',
            field=models.BooleanField(default=True, help_text='Off: the code default applies.'),
        ),
        migrations.AlterModelOptions(
            name='userdatadefinition',
            options={'ordering': ['kind', 'section', 'match'], 'verbose_name': 'User data definition'},
        ),
        migrations.AddConstraint(
            model_name='userdatadefinition',
            constraint=models.UniqueConstraint(fields=('kind', 'section', 'match'), name='user_data_definition_unique'),
        ),
        migrations.RunPython(fill_catalog, migrations.RunPython.noop),
    ]
