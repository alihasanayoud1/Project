from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0113_usersession_session_metadata'),
    ]

    operations = [
        migrations.AddField(
            model_name='usersession',
            name='prompt_reduction',
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='Set only when the session prompt was cut to fit the token limit: how many tokens '
                          'were removed, which data types were cut, and each reduction step.',
                null=True,
            ),
        ),
    ]
