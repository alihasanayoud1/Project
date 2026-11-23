"""PDF knowledge base: extract text → clean → chunk → embed → index.

Chunks and their vectors live in RagChunk (pgvector), embedded with the same
provider as the rest of the app (aiflow.utils.embeddings), and are searched by
aiflow.utils.semantic_search.search_documents.
"""
import hashlib
import logging
import re
from functools import partial

from django.db import transaction
from django.utils import timezone
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from PyPDF2 import PdfReader

from aiflow.models import RagChunk, RagDocument, RagDocumentStatus
from aiflow.utils.embeddings import DOCUMENT, get_embedding

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1200  # characters
CHUNK_OVERLAP = 200
ERROR_MESSAGE_MAX_LENGTH = 2000

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Break on paragraphs, then lines, sentences and words.
_SPLITTER = RecursiveCharacterTextSplitter(
    chunk_size=CHUNK_SIZE,
    chunk_overlap=CHUNK_OVERLAP,
    separators=["\n\n", "\n", ". ", " ", ""],
)


class DocumentProcessingError(Exception):
    pass


def file_sha256(file) -> str:
    digest = hashlib.sha256()
    for block in file.chunks():
        digest.update(block)
    file.seek(0)
    return digest.hexdigest()


def extract_pdf_pages(file) -> list[tuple[int, str]]:
    """Return (page_number, raw_text) for every page."""
    try:
        reader = PdfReader(file)
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentProcessingError("The PDF is password protected")
        return [(number, page.extract_text() or "") for number, page in enumerate(reader.pages, start=1)]
    except DocumentProcessingError:
        raise
    except Exception as exc:
        raise DocumentProcessingError(f"Could not read the PDF: {exc}") from exc


def clean_text(text: str) -> str:
    # Postgres rejects NUL bytes in text columns, and PDFs often contain them.
    text = _CONTROL_CHARS.sub(" ", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # words hyphenated across lines
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def split_pages(pages: list[tuple[int, str]], source: str = "") -> list[Document]:
    """Clean each page and split it into overlapping LangChain Documents that
    keep their page number in metadata."""
    page_documents = [
        Document(page_content=text, metadata={"source": source, "page": page_number})
        for page_number, raw in pages
        if (text := clean_text(raw))
    ]
    return _SPLITTER.split_documents(page_documents)


def build_chunks(document: RagDocument) -> list[RagChunk]:
    with document.file.open("rb") as fh:
        pages = extract_pdf_pages(fh)

    pieces = split_pages(pages, source=document.file.name)
    if not pieces:
        raise DocumentProcessingError(
            "No text could be extracted (scanned PDFs need OCR before upload)"
        )

    chunks = []
    for index, piece in enumerate(pieces):
        content, page_number = piece.page_content, piece.metadata["page"]
        embedding = get_embedding(content, input_type=DOCUMENT)
        if embedding is None:
            raise DocumentProcessingError(f"Embedding failed for chunk {index} (page {page_number})")
        chunks.append(RagChunk(
            document_id=document.pk,
            chunk_index=index,
            page_number=page_number,
            content=content,
            embedding=embedding,
        ))
    return chunks


def process_document(document_id: int) -> bool:
    """Run the pipeline for a pending document. Returns True when it was indexed.

    Only a PENDING document is claimed, so a duplicate task for the same
    document is a no-op. Chunks are swapped in one transaction under a row
    lock, so search sees either the old chunks or the new ones, never both.
    """
    claimed = RagDocument.objects.filter(
        pk=document_id, status=RagDocumentStatus.PENDING,
    ).update(status=RagDocumentStatus.PROCESSING, error_message="", updated_at=timezone.now())
    if not claimed:
        logger.info("RAG document %s is not pending, skipping", document_id)
        return False

    try:
        document = RagDocument.objects.get(pk=document_id)
        chunks = build_chunks(document)
    except RagDocument.DoesNotExist:
        return False
    except Exception as exc:
        logger.exception("RAG document %s failed to process", document_id)
        mark_failed(document_id, exc)
        return False

    with transaction.atomic():
        document = RagDocument.objects.select_for_update().filter(pk=document_id).first()
        if document is None:  # deleted while processing
            return False
        if document.status != RagDocumentStatus.PROCESSING:
            # Requeued while this run was embedding; the newer run owns it.
            logger.info("RAG document %s was requeued, discarding this run", document_id)
            return False
        RagChunk.objects.filter(document_id=document_id).delete()
        RagChunk.objects.bulk_create(chunks)
        document.status = RagDocumentStatus.COMPLETED
        document.chunk_count = len(chunks)
        document.error_message = ""
        document.processed_at = timezone.now()
        document.save(update_fields=["status", "chunk_count", "error_message", "processed_at", "updated_at"])

    logger.info("RAG document %s indexed (%s chunks)", document_id, len(chunks))
    return True


def mark_failed(document_id: int, error) -> None:
    # A failed document has nothing indexed, so search never serves a
    # half-replaced or stale copy of it.
    with transaction.atomic():
        RagChunk.objects.filter(document_id=document_id).delete()
        RagDocument.objects.filter(pk=document_id).update(
            status=RagDocumentStatus.FAILED,
            error_message=str(error)[:ERROR_MESSAGE_MAX_LENGTH],
            chunk_count=0,
            updated_at=timezone.now(),
        )


def _enqueue(document_id: int) -> None:
    from aiflow.tasks.rag_documents import process_rag_document

    try:
        process_rag_document.delay(document_id)
    except Exception as exc:
        logger.exception("Could not queue RAG document %s", document_id)
        mark_failed(document_id, f"Could not queue processing: {exc}")


def queue_processing(document_ids) -> int:
    """Reset documents to PENDING and queue them once the transaction commits."""
    document_ids = list(document_ids)
    RagDocument.objects.filter(pk__in=document_ids).update(
        status=RagDocumentStatus.PENDING, error_message="", updated_at=timezone.now(),
    )
    for document_id in document_ids:
        transaction.on_commit(partial(_enqueue, document_id))
    return len(document_ids)
