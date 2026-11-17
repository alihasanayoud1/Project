from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("aiflow", "0061_question_dimension_question_embedding_question_facet_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="analysis",
            name="numeric_score",
            field=models.FloatField(
                blank=True, null=True,
                help_text="Numeric KPI score written by the nightly analysis cron (0-100).",
            ),
        ),
        migrations.AddIndex(
            model_name="analysis",
            index=models.Index(
                fields=["user", "name", "-created_at"],
                name="analysis_user_name_date_idx",
            ),
        ),
        migrations.AddField(
            model_name="history",
            name="topic_category",
            field=models.CharField(
                blank=True, null=True, max_length=20, db_index=True,
                choices=[
                    ("professional", "Professional"),
                    ("private", "Private"),
                    ("other", "Other"),
                ],
                help_text="Topic tag set by the agent on each turn (professional/private/other).",
            ),
        ),
        migrations.AlterModelOptions(
            name="usersession",
            options={
                "permissions": [
                    ("view_user_engagement", "Can view the user engagement admin dashboard"),
                ],
            },
        ),
    ]
