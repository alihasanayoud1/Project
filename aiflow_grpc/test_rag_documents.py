import shutil
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from aiflow.core.managers import rag_documents as pipeline
from aiflow.embedding_config import EMBEDDING_DIMENSIONS
from aiflow.models import RagChunk, RagDocument, RagDocumentStatus
from aiflow.utils.semantic_search import search_documents_sync

DELAY = "aiflow.tasks.rag_documents.process_rag_document.delay"
EMBED = "aiflow.core.managers.rag_documents.get_embedding"


def make_pdf(pages):
    """Build a minimal valid PDF with one line of Helvetica text per page."""
    count = len(pages)
    font_id = 3 + 2 * count
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>" % (
            b" ".join(b"%d 0 R" % (3 + 2 * i) for i in range(count)), count),
    ]
    for i, text in enumerate(pages):
        stream = b"BT /F1 12 Tf 72 720 Td (%s) Tj ET" % text.encode("latin-1")
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>" % (font_id, 4 + 2 * i)
        )
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def unit_vector(axis):
    vector = [0.0] * EMBEDDING_DIMENSIONS
    vector[axis] = 1.0
    return vector


class RagTextProcessingTest(SimpleTestCase):
    def test_clean_text(self):
        raw = "Neuro-\nplasticity\x00 is   the\r\n\n\n\nbrain's\tability "
        self.assertEqual(pipeline.clean_text(raw), "Neuroplasticity is the\n\nbrain's ability")

    def test_short_pages_are_one_document_each(self):
        documents = pipeline.split_pages([(1, "A short page."), (2, "  \x00 "), (3, "Another.")], source="a.pdf")

        self.assertEqual([d.page_content for d in documents], ["A short page.", "Another."])
        self.assertEqual([d.metadata for d in documents], [
            {"source": "a.pdf", "page": 1}, {"source": "a.pdf", "page": 3},
        ])

    def test_long_page_chunks_overlap_and_cover_everything(self):
        words = [f"word{i}" for i in range(600)]
        documents = pipeline.split_pages([(4, " ".join(words))])
        chunks = [d.page_content for d in documents]

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= pipeline.CHUNK_SIZE for chunk in chunks))
        self.assertTrue(all(d.metadata["page"] == 4 for d in documents))
        self.assertEqual(set(" ".join(chunks).split()), set(words))
        for previous, current in zip(chunks, chunks[1:]):
            self.assertIn(current.split()[0], previous.split())  # overlap, cut on a word

    def test_extract_pdf_pages(self):
        pages = pipeline.extract_pdf_pages(SimpleUploadedFile("a.pdf", make_pdf(["First page", "Second page"])))
        self.assertEqual([number for number, _ in pages], [1, 2])
        self.assertIn("Second page", pages[1][1])

    def test_extract_rejects_broken_pdf(self):
        with self.assertRaises(pipeline.DocumentProcessingError):
            pipeline.extract_pdf_pages(SimpleUploadedFile("a.pdf", b"%PDF-1.4 not really"))


class RagStorageTestCase(TestCase):
    def setUp(self):
        self.media_root = tempfile.mkdtemp()
        override = override_settings(MEDIA_ROOT=self.media_root)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, self.media_root, ignore_errors=True)

    def make_document(self, pages=("Stress management basics", "Sleep and recovery"), **fields):
        fields.setdefault("title", "Guide")
        return RagDocument.objects.create(
            file=SimpleUploadedFile("guide.pdf", make_pdf(list(pages))), **fields,
        )


class RagPipelineTest(RagStorageTestCase):
    @patch(EMBED, side_effect=lambda text, **kw: unit_vector(len(text) % 10))
    def test_process_indexes_chunks_per_page(self, embed):
        document = self.make_document()

        self.assertTrue(pipeline.process_document(document.pk))

        document.refresh_from_db()
        self.assertEqual(document.status, RagDocumentStatus.COMPLETED)
        self.assertEqual(document.chunk_count, 2)
        self.assertIsNotNone(document.processed_at)
        chunks = list(document.chunks.order_by("chunk_index"))
        self.assertEqual([(c.chunk_index, c.page_number) for c in chunks], [(0, 1), (1, 2)])
        self.assertIn("Sleep and recovery", chunks[1].content)
        self.assertEqual(embed.call_args.kwargs["input_type"], "search_document")

    @patch(EMBED, return_value=unit_vector(0))
    def test_reprocessing_replaces_chunks_without_duplicates(self, _):
        document = self.make_document()
        pipeline.process_document(document.pk)
        first_ids = set(document.chunks.values_list("pk", flat=True))

        with patch(DELAY), self.captureOnCommitCallbacks(execute=True):
            pipeline.queue_processing([document.pk])
        pipeline.process_document(document.pk)

        document.refresh_from_db()
        self.assertEqual(document.status, RagDocumentStatus.COMPLETED)
        self.assertEqual(RagChunk.objects.filter(document=document).count(), 2)
        self.assertFalse(first_ids & set(document.chunks.values_list("pk", flat=True)))

    @patch(EMBED, return_value=unit_vector(0))
    def test_only_pending_documents_are_claimed(self, embed):
        document = self.make_document(status=RagDocumentStatus.COMPLETED)

        self.assertFalse(pipeline.process_document(document.pk))
        embed.assert_not_called()

    @patch(EMBED, return_value=unit_vector(0))
    def test_requeued_run_is_discarded(self, _):
        document = self.make_document()
        real_build = pipeline.build_chunks

        def build_then_requeue(doc):
            chunks = real_build(doc)
            RagDocument.objects.filter(pk=doc.pk).update(status=RagDocumentStatus.PENDING)
            return chunks

        with patch.object(pipeline, "build_chunks", side_effect=build_then_requeue):
            self.assertFalse(pipeline.process_document(document.pk))
        self.assertFalse(RagChunk.objects.filter(document=document).exists())

    def test_embedding_failure_marks_failed_and_clears_chunks(self):
        document = self.make_document()
        with patch(EMBED, return_value=unit_vector(0)):
            pipeline.process_document(document.pk)

        RagDocument.objects.filter(pk=document.pk).update(status=RagDocumentStatus.PENDING)
        with patch(EMBED, return_value=None):
            self.assertFalse(pipeline.process_document(document.pk))

        document.refresh_from_db()
        self.assertEqual(document.status, RagDocumentStatus.FAILED)
        self.assertIn("Embedding failed", document.error_message)
        self.assertEqual(document.chunk_count, 0)
        self.assertFalse(document.chunks.exists())

    def test_pdf_without_text_fails(self):
        document = self.make_document(pages=[""])

        pipeline.process_document(document.pk)

        document.refresh_from_db()
        self.assertEqual(document.status, RagDocumentStatus.FAILED)
        self.assertIn("No text could be extracted", document.error_message)

    def test_queue_failure_marks_failed(self):
        document = self.make_document(status=RagDocumentStatus.FAILED)

        with patch(DELAY, side_effect=ConnectionError("broker down")), self.captureOnCommitCallbacks(execute=True):
            pipeline.queue_processing([document.pk])

        document.refresh_from_db()
        self.assertEqual(document.status, RagDocumentStatus.FAILED)
        self.assertIn("broker down", document.error_message)

    @patch(EMBED, return_value=unit_vector(0))
    def test_delete_removes_chunks_and_file(self, _):
        document = self.make_document()
        pipeline.process_document(document.pk)
        storage, name = document.file.storage, document.file.name
        self.assertTrue(storage.exists(name))

        with self.captureOnCommitCallbacks(execute=True):
            document.delete()

        self.assertFalse(RagChunk.objects.exists())
        self.assertFalse(storage.exists(name))


class RagSearchTest(RagStorageTestCase):
    def test_search_returns_closest_chunk_with_source(self):
        vectors = {"Stress management basics": unit_vector(1), "Sleep and recovery": unit_vector(2)}
        document = self.make_document(title="Wellbeing guide")
        with patch(EMBED, side_effect=lambda text, **kw: vectors[text]):
            pipeline.process_document(document.pk)

        result = search_documents_sync(unit_vector(2))

        self.assertIn("Source: Wellbeing guide, page 2", result)
        self.assertIn("Sleep and recovery", result)
        self.assertNotIn("Stress management", result)  # orthogonal → below threshold


class RagDocumentAdminTest(RagStorageTestCase):
    def setUp(self):
        super().setUp()
        admin_user = get_user_model().objects.create_superuser("admin", "admin@example.com", "pw")
        self.client.force_login(admin_user)
        self.add_url = reverse("admin:aiflow_ragdocument_add")

    def upload(self, content, name="guide.pdf", title="Guide"):
        return self.client.post(self.add_url, {"title": title, "file": SimpleUploadedFile(name, content)})

    def test_upload_creates_pending_document_and_queues_it(self):
        pdf = make_pdf(["Hello"])
        with patch(DELAY) as delay, self.captureOnCommitCallbacks(execute=True):
            response = self.upload(pdf)

        self.assertEqual(response.status_code, 302)
        document = RagDocument.objects.get()
        self.assertEqual(document.status, RagDocumentStatus.PENDING)
        self.assertEqual(len(document.content_hash), 64)
        delay.assert_called_once_with(document.pk)

    def test_upload_rejects_non_pdf(self):
        with patch(DELAY) as delay:
            response = self.upload(b"just text", name="notes.pdf")
            self.upload(make_pdf(["Hi"]), name="notes.txt")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(RagDocument.objects.exists())
        delay.assert_not_called()

    def test_upload_rejects_duplicate_pdf(self):
        pdf = make_pdf(["Same"])
        with patch(DELAY), self.captureOnCommitCallbacks(execute=True):
            self.upload(pdf, title="First")
            response = self.upload(pdf, title="Second")

        self.assertContains(response, "already uploaded as")
        self.assertEqual(RagDocument.objects.count(), 1)

    def test_retry_action_only_queues_failed_documents(self):
        failed = self.make_document(title="Failed", status=RagDocumentStatus.FAILED, error_message="boom")
        done = self.make_document(title="Done", status=RagDocumentStatus.COMPLETED)
        changelist = reverse("admin:aiflow_ragdocument_changelist")

        with patch(DELAY) as delay, self.captureOnCommitCallbacks(execute=True):
            self.client.post(changelist, {"action": "retry_failed", "_selected_action": [failed.pk, done.pk]})

        delay.assert_called_once_with(failed.pk)
        failed.refresh_from_db()
        done.refresh_from_db()
        self.assertEqual((failed.status, failed.error_message), (RagDocumentStatus.PENDING, ""))
        self.assertEqual(done.status, RagDocumentStatus.COMPLETED)

    def test_reprocess_action_queues_selected_documents(self):
        done = self.make_document(title="Done", status=RagDocumentStatus.COMPLETED)
        changelist = reverse("admin:aiflow_ragdocument_changelist")

        with patch(DELAY) as delay, self.captureOnCommitCallbacks(execute=True):
            self.client.post(changelist, {"action": "reprocess", "_selected_action": [done.pk]})

        delay.assert_called_once_with(done.pk)
        done.refresh_from_db()
        self.assertEqual(done.status, RagDocumentStatus.PENDING)
