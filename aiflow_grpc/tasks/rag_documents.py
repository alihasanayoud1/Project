from celery import shared_task

from aiflow.core.managers.rag_documents import process_document


@shared_task
def process_rag_document(document_id: int):
    """Extract, chunk, embed and index one uploaded RAG document."""
    return process_document(document_id)
