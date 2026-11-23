import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0114_usersession_prompt_reduction'),
    ]

    operations = [
        migrations.CreateModel(
            name='UserDataEvidence',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('quote', models.TextField(help_text="The user's words, verbatim, as found in the turn.")),
                ('stance', models.CharField(
                    choices=[('supports', 'Supports'), ('contradicts', 'Contradicts')],
                    default='supports', max_length=12,
                )),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('history', models.ForeignKey(
                    blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                    related_name='user_data_evidence', to='aiflow.history',
                )),
                ('session', models.ForeignKey(
                    blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                    related_name='user_data_evidence', to='aiflow.usersession',
                )),
                ('user_data', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='evidence', to='aiflow.userdata',
                )),
            ],
            options={
                'ordering': ['-created_at'],
                'indexes': [models.Index(fields=['user_data', '-created_at'], name='user_data_evidence_idx')],
            },
        ),
    ]
