# Generated migration for Emotion model

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0098_history_finish_gettoknowyou_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='Emotion',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('source', models.CharField(max_length=50)),
                ('emotion_type', models.CharField(choices=[('Happy', 'Happy'), ('Sad', 'Sad'), ('Angry', 'Angry'), ('Fear', 'Fear'), ('Surprise', 'Surprise'), ('Disgust', 'Disgust'), ('Neutral', 'Neutral')], max_length=50)),
                ('emotion_class', models.CharField(choices=[('positive', 'Positive'), ('negative', 'Negative'), ('neutral', 'Neutral')], max_length=20)),
                ('score', models.FloatField()),
                ('ranked', models.JSONField()),
                ('sample_count', models.PositiveIntegerField()),
                ('captured_at', models.DateTimeField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('history_message', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='emotion_trigger', to='aiflow.history')),
                ('session', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='emotions', to='aiflow.usersession')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='emotions', to=settings.AUTH_USER_MODEL)),
                ('user_feedback_message', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='emotion_feedback', to='aiflow.history')),
            ],
            options={
                'ordering': ['-captured_at'],
            },
        ),
        migrations.AddIndex(
            model_name='emotion',
            index=models.Index(fields=['user', 'session'], name='aiflow_emot_user_id_session_idx'),
        ),
        migrations.AddIndex(
            model_name='emotion',
            index=models.Index(fields=['emotion_class'], name='aiflow_emot_emotion_class_idx'),
        ),
        migrations.AddIndex(
            model_name='emotion',
            index=models.Index(fields=['captured_at'], name='aiflow_emot_captured_at_idx'),
        ),
    ]
