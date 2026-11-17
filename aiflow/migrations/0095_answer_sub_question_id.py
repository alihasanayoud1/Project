from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0094_remove_game_skills_game_description_en_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='answer',
            name='sub_question_id',
            field=models.IntegerField(blank=True, null=True),
        ),
    ]
