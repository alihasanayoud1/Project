from django.db import migrations


class Migration(migrations.Migration):
    """Joins the gRPC branch (0111_rag_documents) and the user data branch
    (0111_history_transcript_status → 0121). No schema change."""

    dependencies = [
        ('aiflow', '0111_rag_documents'),
        ('aiflow', '0121_userdata_source_meta'),
    ]

    operations = []
