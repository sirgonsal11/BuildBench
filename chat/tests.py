import json
import threading
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import knowledge_base
from .models import DocumentChunk, KnowledgeBaseState, KnowledgeSource

from io import BytesIO
from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import SimpleUploadedFile
from pypdf import PdfWriter

from urllib.error import HTTPError
from pathlib import Path


class ChatPageTests(TestCase):
    def test_index_renders(self):
        response = self.client.get(reverse('chat:index'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="composer"')


class SendMessageTests(TestCase):
    url = reverse('chat:send_message')

    def post(self, body):
        return self.client.post(self.url, data=body, content_type='application/json')

    def test_returns_reply(self):
        response = self.post(json.dumps({'message': 'Which CPU should I pick?'}))
        self.assertEqual(response.status_code, 200)
        self.assertIn('reply', response.json())
        self.assertEqual(response.json()['sources'], [])

    def test_rejects_empty_message(self):
        response = self.post(json.dumps({'message': '   '}))
        self.assertEqual(response.status_code, 400)

    def test_rejects_bad_json(self):
        response = self.post('not json')
        self.assertEqual(response.status_code, 400)

    def test_rejects_non_object_json(self):
        response = self.post(json.dumps(['not', 'an', 'object']))
        self.assertEqual(response.status_code, 400)

    def test_rejects_get(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)


class KnowledgeBaseServiceTests(TestCase):
    def setUp(self):
        self.source = KnowledgeSource.objects.create(
            title='PC Building Guide',
            source_type='web',
            location='https://example.com/guide',
        )

    def test_source_service_contract(self):
        added = knowledge_base.add_source(
            title='Parts Guide',
            source_type='web',
            location='https://example.com/parts',
        )
        knowledge_base.update_source(
            added['id'],
            title='Updated Parts Guide',
            enabled=False,
        )
        saved = KnowledgeSource.objects.get(pk=added['id'])

        self.assertEqual(saved.title, 'Updated Parts Guide')
        self.assertFalse(saved.enabled)
        self.assertEqual(len(knowledge_base.list_sources()), 2)
        self.assertTrue(knowledge_base.remove_source(added['id']))

    def test_reload_builds_chunks_and_retrieve_returns_stable_shape(self):
        result = knowledge_base.reload_knowledge_base(
            loaders={
                'web': lambda source: (
                    'GPU compatibility and power supply guidance. ' * 40
                ),
            },
        )

        self.assertEqual(result['status'], KnowledgeBaseState.Status.READY)
        self.assertGreater(result['chunk_count'], 1)
        match = knowledge_base.retrieve('GPU power', limit=1)[0]
        self.assertEqual(
            set(match),
            {
                'chunk_id',
                'source_id',
                'content',
                'source_title',
                'source_type',
                'source_reference',
                'source_url',
                'score',
            },
        )
        self.assertEqual(match['source_title'], self.source.title)

    def test_clear_removes_chunks_but_preserves_dataset(self):
        knowledge_base.reload_knowledge_base(
            loaders={'web': lambda source: 'Useful document text'},
        )
        result = knowledge_base.clear_knowledge_base()

        self.assertEqual(result['status'], KnowledgeBaseState.Status.EMPTY)
        self.assertEqual(result['chunk_count'], 0)
        self.assertTrue(KnowledgeSource.objects.filter(pk=self.source.pk).exists())

    def test_failed_reload_preserves_previous_generation(self):
        knowledge_base.reload_knowledge_base(
            loaders={'web': lambda source: 'Known good content'},
        )
        old_generation = knowledge_base.get_knowledge_base_status()['generation']

        def fail(_source):
            raise RuntimeError('source unavailable')

        with self.assertRaises(knowledge_base.KnowledgeBaseError):
            knowledge_base.reload_knowledge_base(loaders={'web': fail})

        status = knowledge_base.get_knowledge_base_status()
        self.assertEqual(status['status'], KnowledgeBaseState.Status.ERROR)
        self.assertEqual(status['generation'], old_generation)
        self.assertEqual(DocumentChunk.objects.get().content, 'Known good content')

    def test_new_ingestion_type_and_preprocessor_use_existing_reload_contract(self):
        self.source.source_type = 'future-file-loader'
        self.source.location = 'documents/build-guide.txt'
        self.source.save()

        knowledge_base.reload_knowledge_base(
            loaders={
                'future-file-loader': lambda source: 'REMOVE useful file content',
            },
            preprocessor=lambda text: text.replace('REMOVE ', ''),
        )

        chunk = DocumentChunk.objects.get()
        self.assertEqual(chunk.content, 'useful file content')
        result = knowledge_base.retrieve('useful')[0]
        self.assertEqual(result['source_type'], 'future-file-loader')
        self.assertEqual(result['source_reference'], 'documents/build-guide.txt')
        self.assertIsNone(result['source_url'])

    @patch("chat.knowledge_base.urlopen")
    def test_web_reload_indexes_article_and_skips_navigation(self, urlopen_mock):
        response = urlopen_mock.return_value.__enter__.return_value
        response.geturl.return_value = self.source.location
        response.read.return_value = b"""
            <article>
                <nav><p>Shop all products</p></nav>
                <h1>Motherboard guide</h1>
                <p>Check the motherboard manual for the correct RAM slots.</p>
            </article>
        """
        response.headers.get_content_charset.return_value = "utf-8"

        knowledge_base.reload_knowledge_base()

        match = knowledge_base.retrieve("RAM slots", limit=1)[0]
        self.assertIn("Check the motherboard manual", match["content"])
        self.assertNotIn("Shop all products", match["content"])
        self.assertEqual(match["source_url"], self.source.location)

    @patch("chat.knowledge_base.urlopen")
    def test_web_reload_indexes_guide_without_article_or_main(self, urlopen_mock):
        response = urlopen_mock.return_value.__enter__.return_value
        response.geturl.return_value = self.source.location
        response.read.return_value = b"""
            <html>
                <head><title>Memory installation guide</title></head>
                <body>
                    <nav><p>Shop all products</p></nav>
                    <p>Check the manual for supported RAM slots.</p>
                </body>
            </html>
        """
        response.headers.get_content_charset.return_value = "utf-8"

        knowledge_base.reload_knowledge_base()

        matches = knowledge_base.retrieve("RAM slots", limit=1)
        self.assertEqual(len(matches), 1)
        self.assertIn("Check the manual for supported RAM slots.", matches[0]["content"])
        self.assertNotIn("Shop all products", matches[0]["content"])

    @patch("chat.knowledge_base.urlopen")
    def test_web_reload_preserves_heading_and_instruction_on_separate_lines(
        self, urlopen_mock
    ):
        response = urlopen_mock.return_value.__enter__.return_value
        response.geturl.return_value = self.source.location
        response.read.return_value = b"""
            <article>
                <h1>Motherboard guide</h1>
                <h2>Installing memory</h2>
                <p>Check the manual for supported RAM slots.</p>
            </article>
        """
        response.headers.get_content_charset.return_value = "utf-8"

        knowledge_base.reload_knowledge_base()

        matches = knowledge_base.retrieve("RAM slots", limit=1)
        self.assertEqual(len(matches), 1)
        self.assertIn(
            "Installing memory\nCheck the manual for supported RAM slots.",
            matches[0]["content"],
        )

    def test_reload_repeats_previous_instruction_at_chunk_boundary(self):
        intro = "Background on memory installation. " * 21
        instruction = (
            "Keep the motherboard manual open while installing memory. "
            "The manual identifies the recommended slots for two modules "
            "and explains how the slot labels correspond to the markings "
            "printed beside the sockets."
        )
        follow_up = (
            "Use it to identify the correct pair of slots before installing "
            "either module."
        )
        text = "\n".join([intro.strip(), instruction, follow_up])

        knowledge_base.reload_knowledge_base(
            loaders={"web": lambda source: text},
        )

        chunks = list(
            DocumentChunk.objects.filter(source=self.source).order_by("position")
        )
        self.assertEqual(len(chunks), 2)
        self.assertTrue(chunks[0].content.endswith(instruction))
        self.assertTrue(chunks[1].content.startswith(instruction + "\n" + follow_up))

    def test_pdf_source_retains_uploaded_file_for_reload(self):
        buffer = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.write(buffer)
        pdf_bytes = buffer.getvalue()

        with TemporaryDirectory() as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                source = KnowledgeSource.objects.create(
                    title="Test motherboard manual",
                    source_type="pdf",
                    location="https://example.com/manual.pdf",
                    uploaded_file=SimpleUploadedFile(
                        "manual.pdf", pdf_bytes, content_type="application/pdf"
                    ),
                )

                saved_source = KnowledgeSource.objects.get(pk=source.pk)
                with saved_source.uploaded_file.open("rb") as stored_file:
                    self.assertEqual(stored_file.read(), pdf_bytes)

    @patch("ingestion.readers.read_pdf")
    def test_pdf_reload_preserves_page_citation(self, read_pdf_mock):
        # setUp creates a web source. Keep this test focused on the PDF.
        self.source.enabled = False
        self.source.save(update_fields=["enabled"])

        url = "https://example.com/manual.pdf"
        buffer = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.add_blank_page(width=200, height=200)
        writer.write(buffer)

        read_pdf_mock.return_value = [{
            "title": "Motherboard manual (PDF page 2)",
            "source_url": f"{url}#page=2",
            "text": "Install the first memory module in DIMMA2.",
        }]

        with TemporaryDirectory() as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                source = KnowledgeSource.objects.create(
                    title="Motherboard manual",
                    source_type="pdf",
                    location=url,
                    uploaded_file=SimpleUploadedFile(
                        "manual.pdf", buffer.getvalue(), content_type="application/pdf"
                    ),
                )
                knowledge_base.reload_knowledge_base()
                matches = knowledge_base.retrieve("DIMMA2")

        read_pdf_mock.assert_called_once()
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["source_id"], source.pk)
        self.assertIn("DIMMA2", matches[0]["content"])
        self.assertEqual(matches[0]["source_url"], f"{url}#page=2")

    def test_uploaded_pdf_from_webpage_cites_stored_file_and_preserves_original_url(self):
        # The web source from setUp is unrelated to this PDF reload.
        self.source.enabled = False
        self.source.save(update_fields=["enabled"])

        article_url = "https://example.com/articles/memory-guide"
        fixture = Path(__file__).resolve().parents[1] / "ingestion" / "fixtures" / "memory-guide.pdf"

        with TemporaryDirectory() as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                source = KnowledgeSource.objects.create(
                    title="Memory guide",
                    source_type="pdf",
                    location=article_url,
                    uploaded_file=SimpleUploadedFile(
                        "memory-guide.pdf",
                        fixture.read_bytes(),
                        content_type="application/pdf",
                    ),
                )

                knowledge_base.reload_knowledge_base()
                matches = knowledge_base.retrieve("DIMMA2")

                self.assertEqual(len(matches), 1)
                self.assertEqual(matches[0]["source_id"], source.pk)
                self.assertEqual(matches[0]["source_reference"], article_url)
                file_url = reverse("chat:knowledge_source_file", args=[source.pk])
                self.assertEqual(matches[0]["source_url"], f"{file_url}#page=2")

                # The citation opens the uploaded PDF without relying on DEBUG
                # media serving or an expiring storage URL.
                response = self.client.get(file_url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Type"], "application/pdf")
                self.assertEqual(b"".join(response.streaming_content), fixture.read_bytes())


    def _mark_loading(self, started_ago):
        KnowledgeBaseState.objects.update_or_create(
            pk=1,
            defaults={
                'status': KnowledgeBaseState.Status.LOADING,
                'last_reload_started_at': timezone.now() - started_ago,
            },
        )

    @override_settings(KNOWLEDGE_BASE_RELOAD_BUDGET_SECONDS=25)
    def test_reload_refused_while_another_reload_is_running(self):
        self._mark_loading(timedelta(seconds=5))

        with self.assertRaises(knowledge_base.ReloadInProgressError):
            knowledge_base.reload_knowledge_base(
                loaders={'web': lambda source: 'content'},
            )

        self.assertEqual(
            knowledge_base.get_knowledge_base_status()['status'],
            KnowledgeBaseState.Status.LOADING,
        )
        self.assertFalse(DocumentChunk.objects.exists())

    @override_settings(KNOWLEDGE_BASE_RELOAD_BUDGET_SECONDS=25)
    def test_interrupted_reload_is_reported_and_can_be_retried(self):
        self._mark_loading(timedelta(minutes=10))

        status = knowledge_base.get_knowledge_base_status()
        self.assertEqual(status['status'], KnowledgeBaseState.Status.ERROR)
        self.assertIn('did not finish', status['error'])

        result = knowledge_base.reload_knowledge_base(
            loaders={'web': lambda source: 'Recovered content'},
        )
        self.assertEqual(result['status'], KnowledgeBaseState.Status.READY)
        self.assertIsNone(result['error'])

    @override_settings(KNOWLEDGE_BASE_RELOAD_BUDGET_SECONDS=0.2)
    def test_reload_over_budget_fails_and_keeps_previous_content(self):
        knowledge_base.reload_knowledge_base(
            loaders={'web': lambda source: 'Known good content'},
        )
        release = threading.Event()

        def slow(_source):
            release.wait(5)
            return 'Too late'

        try:
            with self.assertRaisesRegex(
                knowledge_base.KnowledgeBaseError, 'PC Building Guide'
            ):
                knowledge_base.reload_knowledge_base(loaders={'web': slow})
        finally:
            release.set()

        status = knowledge_base.get_knowledge_base_status()
        self.assertEqual(status['status'], KnowledgeBaseState.Status.ERROR)
        self.assertIn('limit', status['error'])
        self.assertEqual(DocumentChunk.objects.get().content, 'Known good content')

    def test_sources_load_in_parallel_and_keep_source_order(self):
        KnowledgeSource.objects.create(
            title='A First Guide',
            source_type='web',
            location='https://example.com/a',
        )
        barrier = threading.Barrier(2, timeout=5)

        def loader(source):
            barrier.wait()  # Deadlocks unless both loaders run at once.
            return f'Text from {source["title"]}'

        knowledge_base.reload_knowledge_base(loaders={'web': loader})

        self.assertEqual(
            [chunk.content for chunk in DocumentChunk.objects.order_by('source__title')],
            ['Text from A First Guide', 'Text from PC Building Guide'],
        )


class KnowledgeSourceFileViewTests(TestCase):
    def test_unknown_source_or_source_without_file_returns_404(self):
        source = KnowledgeSource.objects.create(
            title="Web guide",
            source_type="web",
            location="https://example.com/guide",
        )
        for source_id in (source.pk, source.pk + 1000):
            with self.subTest(source_id=source_id):
                response = self.client.get(
                    reverse("chat:knowledge_source_file", args=[source_id])
                )
                self.assertEqual(response.status_code, 404)

    def test_bucket_storage_redirects_to_fresh_signed_url(self):
        source = KnowledgeSource.objects.create(
            title="Manual",
            source_type="pdf",
            location="https://example.com/articles/manual",
            uploaded_file="knowledge_sources/manual.pdf",
        )
        bucket = type("BucketStorage", (), {})()
        bucket.url = lambda name: f"https://bucket.example.com/{name}?signature=abc"

        with patch("chat.views.default_storage", bucket):
            response = self.client.get(
                reverse("chat:knowledge_source_file", args=[source.pk])
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            "https://bucket.example.com/knowledge_sources/manual.pdf?signature=abc",
        )


class KnowledgeBaseAdminTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.staff = user_model.objects.create_user(
            username='admin',
            password='password',
            is_staff=True,
        )

    def test_dashboard_requires_staff_user(self):
        response = self.client.get(reverse('chat:knowledge_base_dashboard'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response.url)

    def test_staff_can_view_dashboard_and_status_api(self):
        self.client.force_login(self.staff)
        KnowledgeSource.objects.create(
            title='Rendered Guide',
            source_type='web',
            location='https://example.com/rendered-guide',
        )

        dashboard = self.client.get(reverse('chat:knowledge_base_dashboard'))
        status = self.client.get(reverse('chat:knowledge_base_status_api'))

        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, 'Knowledge base')
        self.assertContains(dashboard, 'Rendered Guide')
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()['status'], 'empty')

    def test_staff_can_clear_through_api(self):
        self.client.force_login(self.staff)
        source = KnowledgeSource.objects.create(
            title='Guide',
            source_type='web',
            location='https://example.com/guide',
        )
        DocumentChunk.objects.create(source=source, position=0, content='Old content')

        response = self.client.post(reverse('chat:knowledge_base_clear_api'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['chunk_count'], 0)
        self.assertTrue(KnowledgeSource.objects.filter(pk=source.pk).exists())

    @patch('chat.views.knowledge_base.reload_knowledge_base')
    def test_staff_can_reload_through_api(self, reload_mock):
        reload_mock.return_value = {
            'status': 'ready',
            'generation': 1,
            'source_count': 1,
            'chunk_count': 2,
            'last_reload_started_at': None,
            'last_reloaded_at': None,
            'error': None,
        }
        self.client.force_login(self.staff)

        response = self.client.post(reverse('chat:knowledge_base_reload_api'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['chunk_count'], 2)
        reload_mock.assert_called_once_with()

    @patch("chat.knowledge_base.urlopen")
    def test_blocked_web_source_offers_pdf_upload(self, urlopen_mock):
        url = "https://example.com/pc-parts"
        title = "PC parts guide"
        urlopen_mock.side_effect = HTTPError(url, 403, "Forbidden", {}, None)

        # Django Admin requires permission to add knowledge sources.
        self.staff.is_superuser = True
        self.staff.save(update_fields=["is_superuser"])
        self.client.force_login(self.staff)

        response = self.client.post(
            reverse("admin:chat_knowledgesource_add"),
            {
                "title": title,
                "source_type": "web",
                "location": url,
                "configuration": "{}",
                "enabled": "on",
                "_save": "Save",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "upload a PDF instead")
        form = response.context["adminform"].form
        self.assertIn("location", form.errors)
        self.assertEqual(form["title"].value(), title)
        self.assertEqual(form["location"].value(), url)
        self.assertFalse(KnowledgeSource.objects.filter(location=url).exists())

    def _post_pdf_source(self):
        self.staff.is_superuser = True
        self.staff.save(update_fields=["is_superuser"])
        self.client.force_login(self.staff)
        fixture = Path(__file__).resolve().parents[1] / "ingestion" / "fixtures" / "memory-guide.pdf"
        return self.client.post(
            reverse("admin:chat_knowledgesource_add"),
            {
                "title": "Uploaded manual",
                "source_type": "pdf",
                "location": "https://example.com/articles/manual",
                "configuration": "{}",
                "enabled": "on",
                "uploaded_file": SimpleUploadedFile(
                    "manual.pdf",
                    fixture.read_bytes(),
                    content_type="application/pdf",
                ),
                "_save": "Save",
            },
        )

    @override_settings(UPLOADS_NEED_BUCKET=True)
    def test_pdf_upload_rejected_when_deployment_has_no_bucket(self):
        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            response = self._post_pdf_source()

            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "AWS_STORAGE_BUCKET_NAME")
            self.assertFalse(KnowledgeSource.objects.exists())
            self.assertEqual(list(Path(media_root).rglob("*.pdf")), [])

    @override_settings(UPLOADS_NEED_BUCKET=False)
    def test_pdf_upload_saved_when_storage_is_persistent(self):
        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            response = self._post_pdf_source()

            self.assertEqual(response.status_code, 302)
            source = KnowledgeSource.objects.get()
            self.assertTrue(source.uploaded_file.name.startswith("knowledge_sources/"))

    @patch('chat.views.knowledge_base.reload_knowledge_base')
    def test_reload_api_returns_conflict_while_reload_running(self, reload_mock):
        reload_mock.side_effect = knowledge_base.ReloadInProgressError('busy')
        self.client.force_login(self.staff)

        response = self.client.post(reverse('chat:knowledge_base_reload_api'))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['error'], 'busy')

    @patch("chat.admin.knowledge_base.fetch_source_text")
    def test_renaming_web_source_saves_without_fetching(self, fetch_mock):
        url = "https://example.com/pc-parts"
        source = KnowledgeSource.objects.create(
            title="Original guide",
            source_type="web",
            location=url,
            enabled=True,
        )
        fetch_mock.side_effect = OSError("Website is offline")

        self.staff.is_superuser = True
        self.staff.save(update_fields=["is_superuser"])
        self.client.force_login(self.staff)

        response = self.client.post(
            reverse("admin:chat_knowledgesource_change", args=[source.pk]),
            {
                "title": "Renamed guide",
                "source_type": "web",
                "location": url,
                "configuration": "{}",
                "enabled": "on",
                "_save": "Save",
            },
        )

        fetch_mock.assert_not_called()
        self.assertEqual(response.status_code, 302)
        source.refresh_from_db()
        self.assertEqual(source.title, "Renamed guide")

    @override_settings(UPLOADS_NEED_BUCKET=False)
    def test_admin_rejects_text_file_renamed_as_pdf(self):
        self.staff.is_superuser = True
        self.staff.save(update_fields=["is_superuser"])
        self.client.force_login(self.staff)

        url = "https://example.com/invalid-manual"
        with TemporaryDirectory() as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                response = self.client.post(
                    reverse("admin:chat_knowledgesource_add"),
                    {
                        "title": "Invalid manual",
                        "source_type": "pdf",
                        "location": url,
                        "configuration": "{}",
                        "enabled": "on",
                        "uploaded_file": SimpleUploadedFile(
                            "manual.pdf",
                            b"This is plain text.",
                            content_type="application/pdf",
                        ),
                        "_save": "Save",
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.assertIn("uploaded_file", response.context["adminform"].form.errors)
        self.assertFalse(KnowledgeSource.objects.filter(location=url).exists())

    @override_settings(UPLOADS_NEED_BUCKET=False, MAX_PDF_UPLOAD_BYTES=1024)
    def test_admin_rejects_pdf_over_size_limit(self):
        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            response = self._post_pdf_source()

        self.assertEqual(response.status_code, 200)
        form = response.context["adminform"].form
        self.assertIn("no larger than", form.errors["uploaded_file"][0])
        self.assertFalse(KnowledgeSource.objects.exists())

    @patch("chat.knowledge_base.urlopen")
    def test_web_source_redirected_to_captcha_offers_pdf_upload(self, urlopen_mock):
        url = "https://cpu.userbenchmark.com/"
        response = urlopen_mock.return_value.__enter__.return_value
        response.geturl.return_value = f"{url}page/captcha?dest={url}"
        response.status = 200
        response.headers.get_content_charset.return_value = "utf-8"
        response.read.return_value = (
            b"<html><body><h1>Please click the green human to continue</h1>"
            b"<p>We need to ensure that you are not a robot.</p></body></html>"
        )

        self.staff.is_superuser = True
        self.staff.save(update_fields=["is_superuser"])
        self.client.force_login(self.staff)

        result = self.client.post(
            reverse("admin:chat_knowledgesource_add"),
            {
                "title": "CPU UserBenchmarks",
                "source_type": "web",
                "location": url,
                "configuration": "{}",
                "enabled": "on",
                "_save": "Save",
            },
        )

        self.assertEqual(result.status_code, 200)
        errors = " ".join(result.context["adminform"].form.errors["location"]).lower()
        self.assertIn("human verification", errors)
        self.assertIn("upload a pdf", errors)
        self.assertFalse(KnowledgeSource.objects.filter(location=url).exists())