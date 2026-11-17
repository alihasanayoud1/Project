from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0115_userdataevidence'),
    ]

    operations = [
        migrations.AddField(
            model_name='userdataevidence',
            name='topic_id',
            field=models.CharField(blank=True, db_index=True, default='', max_length=64),
        ),
        migrations.AddField(
            model_name='userdataevidence',
            name='subtopic_id',
            field=models.CharField(blank=True, default='', max_length=64),
        ),
    ]
