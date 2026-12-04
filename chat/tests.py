import io
import json
import threading
import urllib.error
from datetime import timedelta
from unittest.mock import patch
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings, override_settings
from django.urls import reverse
from django.utils import timezone

from . import knowledge_base
from .models import DocumentChunk, KnowledgeBaseState, KnowledgeSource, UsageLog
from .services import GeminiError, build_context, build_system_prompt, cited_sources, gemini_url


def _gemini_response(content, prompt_tokens, completion_tokens):
    """A fake urlopen() result shaped like a Gemini generateContent response."""
    body = json.dumps(
        {
            'candidates': [{'content': {'role': 'model', 'parts': [{'text': content}]}}],
            'usageMetadata': {
                'promptTokenCount': prompt_tokens,
                'candidatesTokenCount': completion_tokens,
            },
        }
    ).encode()
    response = io.BytesIO(body)
    return response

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


class LoadSourcesCommandTests(TestCase):
    def run_command(self, path):
        from io import StringIO

        from django.core.management import call_command

        call_command('load_sources', file=str(path), stdout=StringIO())

    def test_creates_updates_and_is_idempotent(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 's.json'
            path.write_text(json.dumps([
                {'title': 'A', 'source_type': 'web', 'location': 'https://e.com/a', 'description': 'd1'},
            ]))
            self.run_command(path)
            self.run_command(path)  # second run must not duplicate
            self.assertEqual(KnowledgeSource.objects.count(), 1)

            path.write_text(json.dumps([
                {'title': 'A2', 'source_type': 'web', 'location': 'https://e.com/a', 'description': 'd2'},
            ]))
            self.run_command(path)
            source = KnowledgeSource.objects.get()
            self.assertEqual((source.title, source.description), ('A2', 'd2'))

    def test_shipped_source_file_is_valid(self):
        from django.core.management import call_command
        from io import StringIO

        call_command('load_sources', stdout=StringIO())
        self.assertGreaterEqual(KnowledgeSource.objects.count(), 100)
        self.assertFalse(KnowledgeSource.objects.filter(description='').exists())


class TopicsPageTests(TestCase):
    def test_public_page_lists_only_enabled_loaded_sources(self):
        loaded = KnowledgeSource.objects.create(
            title='PSU guide', location='https://example.com/psu',
            description='Power supply wattage and efficiency.',
        )
        DocumentChunk.objects.create(source=loaded, position=0, content='secret chunk text')
        off = KnowledgeSource.objects.create(
            title='Disabled', location='https://example.com/off', enabled=False,
        )
        DocumentChunk.objects.create(source=off, position=0, content='x')
        KnowledgeSource.objects.create(title='Not loaded yet', location='https://example.com/new')

        response = self.client.get(reverse('chat:topics'))  # no login needed

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'PSU guide')
        self.assertContains(response, 'Power supply wattage and efficiency.')
        self.assertContains(response, 'https://example.com/psu')
        self.assertNotContains(response, 'Disabled')
        self.assertNotContains(response, 'Not loaded yet')
        self.assertNotContains(response, 'secret chunk text')  # chunk text stays private

    def test_empty_dataset_shows_a_message(self):
        response = self.client.get(reverse('chat:topics'))
        self.assertContains(response, 'No sources have been loaded yet')

    def test_chat_sidebar_shows_loaded_sources(self):
        source = KnowledgeSource.objects.create(title='GPU specs', location='https://example.com/g')
        DocumentChunk.objects.create(source=source, position=0, content='x')
        self.assertContains(self.client.get(reverse('chat:index')), 'GPU specs')


class SendMessageTests(TestCase):
    url = reverse('chat:send_message')

    def setUp(self):
        # Routing makes its own Gemini call; keep these tests focused on the reply call.
        patcher = patch('chat.views.route_query', side_effect=lambda m, h=(): ('DEFAULT', 'NEW', m))
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, body):
        return self.client.post(self.url, data=body, content_type='application/json')

    @patch('chat.views.generate_reply')
    def test_successful_query_is_logged_with_usage_and_route(self, generate_mock):
        generate_mock.return_value = {
            'reply': 'A suitable part.',
            'sources': [{'number': 1, 'title': 'Guide', 'url': 'https://example.com'}],
            'usage': {'input_tokens': 12, 'output_tokens': 5, 'total_tokens': 17},
            'truncated': False,
        }

        response = self.post(json.dumps({'message': '  Which part?  '}))

        self.assertEqual(response.status_code, 200)
        entry = UsageLog.objects.get()
        self.assertEqual(entry.question, 'Which part?')
        self.assertEqual(entry.outcome, UsageLog.Outcome.SUCCESS)
        self.assertEqual(entry.status_code, 200)
        self.assertEqual(entry.input_tokens, 12)
        self.assertEqual(entry.output_tokens, 5)
        self.assertEqual(entry.citations, [{'number': 1, 'title': 'Guide', 'url': 'https://example.com'}])
        self.assertEqual(entry.response, 'A suitable part.')
        self.assertGreaterEqual(entry.response_time_seconds, 0)

    @patch('chat.views.generate_reply')
    def test_not_covered_reply_is_not_success_or_failure(self, generate_mock):
        generate_mock.return_value = {
            'reply': 'The provided dataset does not cover it; I cannot answer from the sources.',
            'sources': [],
            'usage': {'input_tokens': 8, 'output_tokens': 12, 'total_tokens': 20},
            'truncated': False,
        }

        response = self.post(json.dumps({'message': 'Question outside the dataset'}))

        self.assertEqual(response.status_code, 200)
        entry = UsageLog.objects.get()
        self.assertEqual(entry.outcome, UsageLog.Outcome.NOT_COVERED)
        self.assertEqual(entry.response, generate_mock.return_value['reply'])

    @patch('chat.views.generate_reply', side_effect=GeminiError('Unavailable', status=503))
    def test_failed_query_is_logged(self, _generate_mock):
        response = self.post(json.dumps({'message': 'Question that fails'}))

        self.assertEqual(response.status_code, 503)
        entry = UsageLog.objects.get()
        self.assertEqual(entry.question, 'Question that fails')
        self.assertEqual(entry.outcome, UsageLog.Outcome.FAILED)
        self.assertEqual(entry.status_code, 503)
        self.assertIsNone(entry.input_tokens)
        self.assertEqual(entry.citations, [])
        self.assertEqual(entry.response, 'Unavailable')

    def test_rejected_query_is_not_logged(self):
        response = self.post(json.dumps({'message': '  '}))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(UsageLog.objects.count(), 0)

    def test_malformed_json_is_not_logged(self):
        response = self.post('{')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(UsageLog.objects.count(), 0)

    @override_settings(GEMINI_API_KEY='test-key', GEMINI_API_KEYS=['test-key'], GEMINI_MODEL='test-model', GEMINI_MAX_OUTPUT_TOKENS=64)
    @patch('chat.services.urllib.request.urlopen')
    def test_returns_gemini_reply_with_token_usage(self, urlopen_mock):
        urlopen_mock.return_value = _gemini_response(
            'Get a Ryzen 5 7600.', prompt_tokens=12, completion_tokens=7,
        )
        response = self.post(json.dumps({'message': 'Which CPU should I pick?'}))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['reply'], 'Get a Ryzen 5 7600.')
        self.assertEqual(response.json()['sources'], [])  # empty knowledge base
        self.assertEqual(
            response.json()['usage'],
            {'input_tokens': 12, 'output_tokens': 7, 'total_tokens': 19},
        )

        request = urlopen_mock.call_args.args[0]
        self.assertEqual(request.full_url, gemini_url())
        self.assertEqual(request.get_header('X-goog-api-key'), 'test-key')
        self.assertEqual(
            json.loads(request.data),
            {
                'systemInstruction': {'parts': [{'text': build_system_prompt('')}]},
                'contents': [{'role': 'user', 'parts': [{'text': 'Which CPU should I pick?'}]}],
                'generationConfig': {'maxOutputTokens': 64},
            },
        )

    @override_settings(GEMINI_API_KEY='test-key', GEMINI_API_KEYS=['test-key'])
    @patch('chat.services.urllib.request.urlopen')
    def test_previous_turns_are_sent_to_gemini_as_context(self, urlopen_mock):
        urlopen_mock.return_value = _gemini_response('ok', 1, 1)
        history = [
            {'role': 'user', 'content': 'earlier question'},
            {'role': 'assistant', 'content': 'earlier answer'},
        ]
        self.post(json.dumps({'message': 'new question', 'history': history}))

        sent = json.loads(urlopen_mock.call_args.args[0].data)
        self.assertEqual(
            sent['contents'],
            [
                {'role': 'user', 'parts': [{'text': 'earlier question'}]},
                {'role': 'model', 'parts': [{'text': 'earlier answer'}]},
                {'role': 'user', 'parts': [{'text': 'new question'}]},
            ],
        )

    @override_settings(GEMINI_API_KEY='test-key', GEMINI_API_KEYS=['test-key'])
    @patch('chat.services.urllib.request.urlopen')
    def test_dataset_chunks_ground_the_prompt_and_become_sources(self, urlopen_mock):
        urlopen_mock.return_value = _gemini_response('Yes, 650W works [1].', 5, 5)
        psu = KnowledgeSource.objects.create(
            title='PSU guide', location='https://example.com/psu',
        )
        other = KnowledgeSource.objects.create(
            title='Unrelated', location='https://example.com/other',
        )
        DocumentChunk.objects.create(
            source=psu, position=0, content='An RTX 4070 needs a 650W power supply.',
        )
        DocumentChunk.objects.create(
            source=other, position=0, content='Notes about monitor stands.',
        )

        response = self.post(json.dumps({'message': 'Is 650W enough for a 4070?'}))

        self.assertEqual(
            response.json()['sources'],
            [{'number': 1, 'title': 'PSU guide', 'url': 'https://example.com/psu'}],
        )
        sent = json.loads(urlopen_mock.call_args.args[0].data)
        system = sent['systemInstruction']['parts'][0]['text']
        self.assertIn('[1] PSU guide\nAn RTX 4070 needs a 650W power supply.', system)
        self.assertNotIn('monitor stands', system)
        self.assertNotIn('tools', sent)  # no search/grounding tool is ever enabled

    def test_only_sources_the_reply_cites_are_returned(self):
        sources = [
            {'number': 1, 'title': 'A', 'url': None},
            {'number': 2, 'title': 'B', 'url': None},
            {'number': 3, 'title': 'C', 'url': None},
        ]
        picked = lambda reply: [s['title'] for s in cited_sources(reply, sources)]
        self.assertEqual(picked('Use X [3] and Y [1].'), ['A', 'C'])
        self.assertEqual(picked('Both apply [1, 2].'), ['A', 'B'])
        self.assertEqual(picked('Nothing relevant here.'), [])
        self.assertEqual(picked('Made up [9].'), [])  # unknown numbers are ignored

    def test_build_context_numbers_by_source_and_respects_budget(self):
        def chunk(source_id, title, text):
            return {
                'source_id': source_id, 'source_title': title,
                'source_url': None, 'content': text,
            }

        chunks = [chunk(1, 'A', 'x' * 10), chunk(2, 'B', 'y' * 10), chunk(1, 'A', 'z' * 10)]
        text, sources = build_context(chunks)
        self.assertEqual([s['title'] for s in sources], ['A', 'B'])
        self.assertIn('[1] A\n' + 'z' * 10, text)

        text, sources = build_context(chunks, max_chars=15)
        self.assertEqual([s['title'] for s in sources], ['A'])  # B no longer fits
        self.assertNotIn('y', text)

    def test_malformed_history_is_rejected(self):
        for bad in ('nope', [{'role': 'system', 'content': 'x'}], [{'role': 'user'}], [1]):
            response = self.post(json.dumps({'message': 'hi', 'history': bad}))
            self.assertEqual(response.status_code, 400)

    @override_settings(GEMINI_API_KEY='', GEMINI_API_KEYS=[])
    def test_missing_api_key_gives_clear_error(self):
        response = self.post(json.dumps({'message': 'hi'}))
        self.assertEqual(response.status_code, 500)
        self.assertIn('GEMINI_API_KEY', response.json()['error'])

    @override_settings(GEMINI_API_KEY='test-key', GEMINI_API_KEYS=['test-key'])
    @patch('chat.services.urllib.request.urlopen')
    def test_gemini_rate_limit_is_reported(self, urlopen_mock):
        urlopen_mock.side_effect = urllib.error.HTTPError(
            gemini_url(), 429, 'Too Many Requests', {},
            io.BytesIO(b'{"error": {"message": "Rate limit reached for model"}}'),
        )
        response = self.post(json.dumps({'message': 'hi'}))
        self.assertEqual(response.status_code, 429)
        self.assertIn('Rate limit reached for model', response.json()['error'])

    @override_settings(GEMINI_API_KEY='test-key', GEMINI_API_KEYS=['test-key'])
    @patch('chat.services.urllib.request.urlopen')
    def test_network_failure_is_reported(self, urlopen_mock):
        urlopen_mock.side_effect = urllib.error.URLError('offline')
        response = self.post(json.dumps({'message': 'hi'}))
        self.assertEqual(response.status_code, 502)
        self.assertIn('Could not reach Gemini', response.json()['error'])

    @override_settings(GEMINI_API_KEY='test-key', GEMINI_API_KEYS=['test-key'], GEMINI_MODEL='slow-model')
    @patch('chat.services.urllib.request.urlopen')
    def test_slow_gemini_is_reported_as_a_timeout_not_a_connection_problem(self, urlopen_mock):
        import socket

        for error in (
            TimeoutError('The read operation timed out'),
            socket.timeout('timed out'),
            urllib.error.URLError(TimeoutError('connect timed out')),
        ):
            with self.subTest(error=error):
                urlopen_mock.side_effect = error
                response = self.post(json.dumps({'message': 'hi'}))
                self.assertEqual(response.status_code, 504)
                message = response.json()['error']
                self.assertIn('took longer than 30 seconds', message)
                self.assertIn('slow-model', message)
                self.assertNotIn('connection', message)

    @override_settings(GEMINI_API_KEY='test-key', GEMINI_API_KEYS=['test-key'], GEMINI_MODEL='busy-model')
    @patch('chat.services.urllib.request.urlopen')
    def test_overloaded_gemini_says_so(self, urlopen_mock):
        urlopen_mock.side_effect = urllib.error.HTTPError(
            gemini_url(), 503, 'Service Unavailable', {},
            io.BytesIO(b'{"error": {"message": "This model is currently experiencing high demand."}}'),
        )
        response = self.post(json.dumps({'message': 'hi'}))
        self.assertEqual(response.status_code, 503)
        self.assertIn('Gemini is overloaded right now (busy-model)', response.json()['error'])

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
                    'GPU compatibility and power supply guidance. ' * 100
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
                'source_link',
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
        intro = "Background on memory installation. " * 50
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
        self.assertIn(instruction + "\n" + follow_up, chunks[1].content)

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

    def _add_flaky_source(self):
        return KnowledgeSource.objects.create(
            title='Flaky Guide', source_type='web', location='https://example.com/flaky',
        )

    @staticmethod
    def _flaky_loader(source):
        if source['title'] == 'Flaky Guide':
            raise ConnectionResetError('connection closed')
        return 'Good page text'

    def test_failing_source_is_skipped_and_the_rest_are_indexed(self):
        flaky = self._add_flaky_source()

        result = knowledge_base.reload_knowledge_base(loaders={'web': self._flaky_loader})

        self.assertEqual(result['status'], KnowledgeBaseState.Status.READY)
        self.assertEqual([item['title'] for item in result['skipped']], ['Flaky Guide'])
        self.assertIn('connection closed', result['skipped'][0]['reason'])
        self.assertFalse(DocumentChunk.objects.filter(source=flaky).exists())
        self.assertTrue(DocumentChunk.objects.filter(source=self.source).exists())
        # The skipped source is reported as a note, and clears on the next clean reload.
        self.assertIn('Flaky Guide', knowledge_base.get_knowledge_base_status()['error'])
        flaky.delete()
        knowledge_base.reload_knowledge_base(loaders={'web': self._flaky_loader})
        self.assertIsNone(knowledge_base.get_knowledge_base_status()['error'])

    def test_strict_mode_still_fails_on_any_failure(self):
        self._add_flaky_source()
        knowledge_base.reload_knowledge_base(loaders={'web': lambda source: 'Known good content'})

        with self.assertRaises(knowledge_base.KnowledgeBaseError):
            knowledge_base.reload_knowledge_base(
                loaders={'web': self._flaky_loader}, skip_failures=False,
            )

        self.assertEqual(
            set(DocumentChunk.objects.values_list('content', flat=True)),
            {'Known good content'},
        )

    def test_empty_page_is_skipped_not_fatal(self):
        empty = KnowledgeSource.objects.create(
            title='Empty Guide', source_type='web', location='https://example.com/empty',
        )

        result = knowledge_base.reload_knowledge_base(
            loaders={'web': lambda source: '   ' if source['title'] == 'Empty Guide' else 'Real text'},
        )

        self.assertEqual([item['title'] for item in result['skipped']], ['Empty Guide'])
        self.assertFalse(DocumentChunk.objects.filter(source=empty).exists())

    def test_dropped_connection_is_retried_once(self):
        calls = []

        def fetch(url):
            calls.append(url)
            if len(calls) == 1:
                raise urllib.error.URLError('connection reset')
            return 'Page text'

        with patch('chat.knowledge_base.fetch_source_text', fetch), \
                patch('chat.knowledge_base.time.sleep'):
            text = knowledge_base.load_web_source({'location': 'https://example.com/x'})

        self.assertEqual((text, len(calls)), ('Page text', 2))

        def forbidden(url):
            calls.append(url)
            raise urllib.error.HTTPError(url, 403, 'Forbidden', {}, None)

        calls.clear()
        with patch('chat.knowledge_base.fetch_source_text', forbidden), \
                self.assertRaises(urllib.error.HTTPError):
            knowledge_base.load_web_source({'location': 'https://example.com/x'})
        self.assertEqual(len(calls), 1)  # HTTP errors are not retried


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


class UsageLogsTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.staff = user_model.objects.create_user(
            username='usage-staff', password='password', is_staff=True,
        )
        self.superuser = user_model.objects.create_superuser(
            username='usage-root', email='root@example.com', password='password',
        )

    def test_sidebar_link_is_only_shown_to_superusers(self):
        anonymous = self.client.get(reverse('chat:index'))
        self.assertNotContains(anonymous, 'View usage logs')

        self.client.force_login(self.staff)
        staff = self.client.get(reverse('chat:index'))
        self.assertNotContains(staff, 'View usage logs')
        self.assertContains(staff, 'Manage knowledge base')

        self.client.force_login(self.superuser)
        superuser = self.client.get(reverse('chat:index'))
        self.assertContains(superuser, 'Manage knowledge base')
        self.assertContains(superuser, 'View usage logs')
        self.assertLess(
            superuser.content.index(b'Manage knowledge base'),
            superuser.content.index(b'View usage logs'),
        )

    def test_usage_page_requires_superuser(self):
        url = reverse('chat:usage_logs')
        self.assertEqual(self.client.get(url).status_code, 302)

        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code, 302)

        self.client.force_login(self.superuser)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Usage logs')

    def test_summary_and_newest_first_pagination(self):
        for index in range(51):
            UsageLog.objects.create(
                question=f'Question {index}',
                response_time_seconds=index / 10,
                outcome=(UsageLog.Outcome.SUCCESS if index % 2 == 0 else UsageLog.Outcome.FAILED),
                status_code=200 if index % 2 == 0 else 503,
                input_tokens=10,
                output_tokens=5,
            )
        UsageLog.objects.create(
            question='Not covered question',
            response_time_seconds=0.5,
            outcome=UsageLog.Outcome.NOT_COVERED,
            status_code=200,
            input_tokens=8,
            output_tokens=12,
        )
        self.client.force_login(self.superuser)

        first_page = self.client.get(reverse('chat:usage_logs'))
        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(first_page.context['total_queries'], 52)
        self.assertEqual(first_page.context['successful_queries'], 26)
        self.assertEqual(first_page.context['failed_queries'], 25)
        self.assertEqual(first_page.context['not_covered_queries'], 1)
        self.assertEqual(first_page.context['success_rate'], 26 / 51 * 100)
        self.assertEqual(first_page.context['total_tokens'], 51 * 15 + 20)
        self.assertEqual(first_page.context['page_obj'].paginator.per_page, 50)
        self.assertContains(first_page, 'Not covered question')
        self.assertContains(first_page, 'Question 49')
        self.assertNotContains(first_page, 'Question 0')

        second_page = self.client.get(reverse('chat:usage_logs'), {'page': 2})
        self.assertContains(second_page, 'Question 0')
        self.assertEqual(len(second_page.context['page_obj'].object_list), 2)

    def test_superuser_can_delete_one_log_or_clear_all(self):
        first = UsageLog.objects.create(
            question='Keep me', response_time_seconds=0.1, status_code=200,
        )
        second = UsageLog.objects.create(
            question='Delete me', response_time_seconds=0.2, status_code=500,
        )
        self.client.force_login(self.superuser)

        deleted = self.client.post(reverse('chat:usage_log_delete', args=[second.pk]))
        self.assertEqual(deleted.status_code, 302)
        self.assertTrue(UsageLog.objects.filter(pk=first.pk).exists())
        self.assertFalse(UsageLog.objects.filter(pk=second.pk).exists())

        cleared = self.client.post(reverse('chat:usage_logs_clear'))
        self.assertEqual(cleared.status_code, 302)
        self.assertEqual(UsageLog.objects.count(), 0)

    def test_staff_cannot_delete_or_clear_usage_logs(self):
        log = UsageLog.objects.create(
            question='Protected', response_time_seconds=0.1, status_code=200,
        )
        self.client.force_login(self.staff)

        delete_response = self.client.post(
            reverse('chat:usage_log_delete', args=[log.pk]),
        )
        clear_response = self.client.post(reverse('chat:usage_logs_clear'))

        self.assertEqual(delete_response.status_code, 302)
        self.assertEqual(clear_response.status_code, 302)
        self.assertTrue(UsageLog.objects.filter(pk=log.pk).exists())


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

    def test_superuser_can_delete_an_individual_chunk_in_admin(self):
        self.staff.is_superuser = True
        self.staff.save(update_fields=['is_superuser'])
        self.client.force_login(self.staff)
        source = KnowledgeSource.objects.create(
            title='Guide',
            source_type='web',
            location='https://example.com/chunk-delete-guide',
        )
        chunk = DocumentChunk.objects.create(
            source=source,
            position=0,
            content='Incorrect indexed content',
        )

        response = self.client.post(
            reverse('admin:chat_documentchunk_delete', args=[chunk.pk]),
            {'post': 'yes'},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(DocumentChunk.objects.filter(pk=chunk.pk).exists())
        self.assertTrue(KnowledgeSource.objects.filter(pk=source.pk).exists())

    def test_staff_without_delete_permission_cannot_delete_chunk(self):
        self.client.force_login(self.staff)
        source = KnowledgeSource.objects.create(
            title='Protected Guide',
            source_type='web',
            location='https://example.com/protected-guide',
        )
        chunk = DocumentChunk.objects.create(
            source=source,
            position=0,
            content='Protected indexed content',
        )

        response = self.client.post(
            reverse('admin:chat_documentchunk_delete', args=[chunk.pk]),
            {'post': 'yes'},
        )

        self.assertEqual(response.status_code, 403)
        self.assertTrue(DocumentChunk.objects.filter(pk=chunk.pk).exists())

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


def _raw_gemini_response(payload):
    """A fake urlopen() result with an arbitrary Gemini response body."""
    return io.BytesIO(json.dumps(payload).encode())


class MergedPdfCitationTests(TestCase):
    """PDF sources from main keep working with the chat and topics features."""

    def test_topics_link_pdf_sources_to_their_file_or_original_pdf(self):
        uploaded = KnowledgeSource.objects.create(
            title='Uploaded manual', source_type='pdf',
            location='https://example.com/manual-page',
            uploaded_file='knowledge_sources/manual.pdf',
        )
        original = KnowledgeSource.objects.create(
            title='Original PDF', source_type='pdf',
            location='https://example.com/guide.pdf',
            uploaded_file='knowledge_sources/guide.pdf',
        )
        for source in (uploaded, original):
            DocumentChunk.objects.create(source=source, position=0, content='text')

        topics = {t['title']: t['url'] for t in knowledge_base.list_topics()}

        self.assertEqual(
            topics['Uploaded manual'],
            reverse('chat:knowledge_source_file', args=[uploaded.pk]),
        )
        self.assertEqual(topics['Original PDF'], 'https://example.com/guide.pdf')

    def test_pdf_pages_get_contiguous_positions_and_a_document_level_link(self):
        KnowledgeSource.objects.create(
            title='Memory guide', source_type='pdf',
            location='https://example.com/memory',
            uploaded_file='knowledge_sources/memory.pdf',
        )
        file_url = reverse(
            'chat:knowledge_source_file',
            args=[KnowledgeSource.objects.get().pk],
        )
        pages = [
            {'text': 'DDR5 memory timing basics. ' * 60, 'source_url': f'{file_url}#page=1'},
            {'text': 'DDR5 memory overclocking notes. ' * 60, 'source_url': f'{file_url}#page=2'},
        ]

        knowledge_base.reload_knowledge_base(loaders={'pdf': lambda source: pages})

        positions = list(DocumentChunk.objects.order_by('position').values_list('position', flat=True))
        self.assertEqual(positions, list(range(len(positions))))
        matches = knowledge_base.retrieve('DDR5 memory', limit=20)
        self.assertEqual({m['source_link'] for m in matches}, {file_url})
        self.assertTrue(all('#page=' in m['source_url'] for m in matches))

        _, sources = build_context(matches)
        self.assertEqual(sources, [{'number': 1, 'title': 'Memory guide', 'url': file_url}])


class PartialReloadTests(TestCase):
    def setUp(self):
        self.fast = KnowledgeSource.objects.create(
            title='Fast Guide', location='https://example.com/fast',
        )
        self.slow = KnowledgeSource.objects.create(
            title='Slow Guide', location='https://example.com/slow',
        )
        self.release = threading.Event()
        self.addCleanup(self.release.set)

    def _loader(self, source):
        if source['title'] == 'Slow Guide':
            self.release.wait(5)
        return 'Graphics card power guidance. ' * 20

    def test_timed_out_source_is_skipped_and_reload_is_flagged_partial(self):
        result = knowledge_base.reload_knowledge_base(
            loaders={'web': self._loader}, budget=0.3,
        )

        self.assertTrue(result['partial'])
        self.assertEqual([s['title'] for s in result['skipped']], ['Slow Guide'])
        self.assertIn('0.3-second limit', result['skipped'][0]['reason'])
        self.assertTrue(DocumentChunk.objects.filter(source=self.fast).exists())

        status = knowledge_base.get_knowledge_base_status()
        self.assertEqual(status['status'], KnowledgeBaseState.Status.READY)
        self.assertTrue(status['partial'])
        self.assertIn('Partial reload: skipped 1 of 2', status['error'])

    def test_complete_reload_is_not_partial(self):
        self.release.set()
        result = knowledge_base.reload_knowledge_base(loaders={'web': self._loader})

        self.assertFalse(result['partial'])
        self.assertFalse(knowledge_base.get_knowledge_base_status()['partial'])

    def test_dashboard_labels_partial_reload(self):
        knowledge_base.reload_knowledge_base(loaders={'web': self._loader}, budget=0.3)
        staff = get_user_model().objects.create_user('staff', password='pw', is_staff=True)
        self.client.force_login(staff)

        response = self.client.get(reverse('chat:knowledge_base_dashboard'))

        self.assertContains(response, 'Note:</strong> Partial reload: skipped 1 of 2')

    def test_failed_reload_is_not_partial(self):
        def fail(_source):
            raise RuntimeError('down')

        with self.assertRaises(knowledge_base.KnowledgeBaseError):
            knowledge_base.reload_knowledge_base(loaders={'web': fail})
        self.assertFalse(knowledge_base.get_knowledge_base_status()['partial'])

    @patch('chat.management.commands.load_sources.knowledge_base.reload_knowledge_base')
    def test_load_sources_passes_its_budget_to_the_reload(self, reload_mock):
        from django.core.management import call_command

        reload_mock.return_value = {
            'source_count': 2, 'chunk_count': 3, 'skipped': [], 'partial': False,
        }
        call_command('load_sources', '--reload', '--budget', '120', stdout=io.StringIO())
        self.assertEqual(reload_mock.call_args.kwargs, {'budget': 120.0})

        call_command('load_sources', '--reload', stdout=io.StringIO())
        self.assertEqual(reload_mock.call_args.kwargs, {'budget': 600})


@override_settings(GEMINI_API_KEY='test-key', GEMINI_API_KEYS=['test-key'])
class GeminiReplyEdgeCaseTests(TestCase):
    url = reverse('chat:send_message')

    def setUp(self):
        # Routing makes its own Gemini call; keep these tests focused on the reply call.
        patcher = patch('chat.views.route_query', side_effect=lambda m, h=(): ('DEFAULT', 'NEW', m))
        patcher.start()
        self.addCleanup(patcher.stop)

    def ask(self, history=None):
        body = {'message': 'Which PSU?'}
        if history is not None:
            body['history'] = history
        return self.client.post(self.url, data=json.dumps(body), content_type='application/json')

    @staticmethod
    def candidate(parts, finish_reason='STOP'):
        return {
            'candidates': [{'content': {'role': 'model', 'parts': parts}, 'finishReason': finish_reason}],
            'usageMetadata': {'promptTokenCount': 3, 'candidatesTokenCount': 2},
        }

    @patch('chat.services.urllib.request.urlopen')
    def test_empty_reply_is_an_error_not_a_blank_answer(self, urlopen_mock):
        urlopen_mock.return_value = _raw_gemini_response(self.candidate([], 'MAX_TOKENS'))

        response = self.ask()

        self.assertEqual(response.status_code, 502)
        self.assertIn('output tokens', response.json()['error'])

    @patch('chat.services.urllib.request.urlopen')
    def test_safety_stop_without_text_names_the_reason(self, urlopen_mock):
        urlopen_mock.return_value = _raw_gemini_response(self.candidate([{'text': '  '}], 'SAFETY'))

        response = self.ask()

        self.assertEqual(response.status_code, 502)
        self.assertIn('SAFETY', response.json()['error'])

    @patch('chat.services.urllib.request.urlopen')
    def test_cut_off_reply_is_returned_and_flagged(self, urlopen_mock):
        urlopen_mock.return_value = _raw_gemini_response(
            self.candidate([{'text': 'A 750W unit is'}], 'MAX_TOKENS')
        )

        response = self.ask()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['reply'], 'A 750W unit is')
        self.assertTrue(response.json()['truncated'])

    @patch('chat.services.urllib.request.urlopen')
    def test_complete_reply_is_not_truncated_and_skips_thought_parts(self, urlopen_mock):
        urlopen_mock.return_value = _raw_gemini_response(self.candidate([
            {'text': 'thinking...', 'thought': True},
            {'text': 'Get a 750W unit.'},
        ]))

        response = self.ask()

        self.assertEqual(response.json()['reply'], 'Get a 750W unit.')
        self.assertFalse(response.json()['truncated'])

    @patch('chat.services.urllib.request.urlopen')
    def test_blocked_prompt_gets_a_clear_error(self, urlopen_mock):
        urlopen_mock.return_value = _raw_gemini_response({
            'promptFeedback': {'blockReason': 'SAFETY'},
            'usageMetadata': {'promptTokenCount': 3},
        })

        response = self.ask()

        self.assertEqual(response.status_code, 422)
        self.assertIn('declined', response.json()['error'])

    @patch('chat.services.urllib.request.urlopen')
    def test_history_sent_to_gemini_never_starts_with_an_assistant_turn(self, urlopen_mock):
        urlopen_mock.return_value = _raw_gemini_response(self.candidate([{'text': 'ok'}]))

        self.ask([
            {'role': 'assistant', 'content': 'orphaned answer'},
            {'role': 'user', 'content': 'earlier question'},
            {'role': 'assistant', 'content': 'earlier answer'},
        ])

        contents = json.loads(urlopen_mock.call_args.args[0].data)['contents']
        self.assertEqual(contents[0], {'role': 'user', 'parts': [{'text': 'earlier question'}]})
        self.assertEqual(len(contents), 3)

    @patch('chat.views.MAX_HISTORY_CHARS', 30)
    @patch('chat.services.urllib.request.urlopen')
    def test_trimming_long_history_keeps_it_starting_with_a_user_turn(self, urlopen_mock):
        urlopen_mock.return_value = _raw_gemini_response(self.candidate([{'text': 'ok'}]))

        self.ask([
            {'role': 'user', 'content': 'q1' * 5},
            {'role': 'assistant', 'content': 'a1' * 5},
            {'role': 'user', 'content': 'q2' * 5},
            {'role': 'assistant', 'content': 'a2' * 5},
        ])

        contents = json.loads(urlopen_mock.call_args.args[0].data)['contents']
        self.assertEqual(
            [(c['role'], c['parts'][0]['text']) for c in contents],
            [('user', 'q2' * 5), ('model', 'a2' * 5), ('user', 'Which PSU?')],
        )


class EvaluateChatCommandTests(TestCase):
    def write_questions(self, questions):
        temp_file = tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', suffix='.json', delete=False
        )
        self.addCleanup(Path(temp_file.name).unlink, missing_ok=True)
        with temp_file:
            json.dump({'questions': questions}, temp_file)
        return temp_file.name

    @staticmethod
    def tf_question(question_id='tf-1', text='Statement?', answer=True, **extra):
        return {
            'id': question_id, 'type': 'true_false', 'question': text,
            'answer': answer, **extra,
        }

    @staticmethod
    def mc_question(question_id='mc-1', text='Choose one.', answer='B', **extra):
        return {
            'id': question_id, 'type': 'multiple_choice', 'question': text,
            'options': {'A': 'DDR4', 'B': 'DDR5'}, 'answer': answer, **extra,
        }

    def run_with_mocks(self, questions, replies, **command_options):
        question_file = self.write_questions(questions)
        output = tempfile.SpooledTemporaryFile(mode='w+', encoding='utf-8')
        self.addCleanup(output.close)
        with (
            patch('chat.management.commands.evaluate_chat.knowledge_base.retrieve', return_value=[])
            as retrieve,
            patch('chat.management.commands.evaluate_chat.generate_reply', side_effect=replies)
            as generate_reply,
            patch('chat.management.commands.evaluate_chat.time.sleep') as sleep,
        ):
            call_command(
                'evaluate_chat', file=question_file, delay=0, stdout=output,
                **command_options,
            )
        output.seek(0)
        return output.read(), retrieve, generate_reply, sleep

    def test_loads_questions_with_optional_source_and_rejects_invalid_source(self):
        from chat.management.commands.evaluate_chat import load_questions

        questions = [self.tf_question(source='ATX form factor')]
        self.assertEqual(load_questions(Path(self.write_questions(questions))), questions)
        with self.assertRaises(CommandError):
            load_questions(Path(self.write_questions([
                self.tf_question(source='  '),
            ])))

    def test_rejects_multiple_choice_labels_that_collide_after_normalization(self):
        from chat.management.commands.evaluate_chat import load_questions

        invalid = [{
            'id': 'mc-collision', 'type': 'multiple_choice', 'question': 'Choose one.',
            'options': {'A-B': 'First', 'AB': 'Second'}, 'answer': 'AB',
        }]
        with self.assertRaisesRegex(CommandError, 'collide after normalization'):
            load_questions(Path(self.write_questions(invalid)))

    def test_parse_answer_handles_citations_markdown_and_formatted_choices(self):
        from chat.management.commands.evaluate_chat import parse_answer

        true_question = self.tf_question()
        false_question = self.tf_question(answer=False)
        choice = self.mc_question()
        cases = [
            ('True [1]', true_question, 'true'),
            ('**False** [1, 2]', false_question, 'false'),
            ('  ( YES. ) ', true_question, 'true'),
            ('**B**) DDR5 [1]', choice, 'b'),
            ('Option c', {
                'type': 'multiple_choice', 'options': {'A': 'DDR4', 'C': 'DDR5'},
            }, 'c'),
            ('The answer is True.', true_question, None),
            ('B) DDR4', choice, None),
            ('I am not sure', true_question, None),
            ('True, because the source says so.', true_question, None),
        ]
        for reply, question, expected in cases:
            with self.subTest(reply=reply):
                self.assertEqual(parse_answer(reply, question), expected)

    def test_retrieval_query_is_bare_question_plus_choice_text(self):
        questions = [self.tf_question(), self.mc_question()]
        chunks = [[{'content': 'chunk 1'}], [{'content': 'chunk 2'}]]
        output, retrieve, generate_reply, _ = self.run_with_mocks(
            questions,
            [
                {'reply': 'True [1]', 'sources': []},
                {'reply': 'B) DDR5 [1]', 'sources': []},
            ],
        )

        self.assertEqual(retrieve.call_args_list[0].args[0], 'Statement?')
        self.assertEqual(retrieve.call_args_list[1].args[0], 'Choose one. DDR4 DDR5')
        from chat.management.commands.evaluate_chat import RETRIEVAL_LIMIT

        self.assertEqual(
            retrieve.call_args_list[0].kwargs, {'limit': RETRIEVAL_LIMIT}
        )
        self.assertEqual(
            generate_reply.call_args_list[0].args,
            ('Statement?\n\nRespond with only True or False.', [], []),
        )
        self.assertEqual(generate_reply.call_args_list[1].args[1:], ([], []))
        self.assertIn('A. DDR4', generate_reply.call_args_list[1].args[0])
        self.assertIn('PASS tf-1', output)
        self.assertIn('PASS mc-1', output)

    def test_retries_429_with_exponential_backoff(self):
        question_file = self.write_questions([self.tf_question()])
        output = tempfile.SpooledTemporaryFile(mode='w+', encoding='utf-8')
        self.addCleanup(output.close)
        with (
            patch('chat.management.commands.evaluate_chat.knowledge_base.retrieve', return_value=[]),
            patch(
                'chat.management.commands.evaluate_chat.generate_reply',
                side_effect=[GeminiError('rate limited', status=429), {'reply': 'true'}],
            ) as generate_reply,
            patch('chat.management.commands.evaluate_chat.time.sleep') as sleep,
        ):
            call_command(
                'evaluate_chat', file=question_file, delay=2, retries=2, stdout=output,
            )

        self.assertEqual(generate_reply.call_count, 2)
        sleep.assert_called_once_with(2)
        output.seek(0)
        self.assertIn('Score: 1/1 evaluated (100.0%)', output.read())

    def test_reports_not_covered_and_service_errors_separately(self):
        questions = [
            self.tf_question('covered'), self.tf_question('missing'),
            self.tf_question('failure'),
        ]
        question_file = self.write_questions(questions)
        output = tempfile.SpooledTemporaryFile(mode='w+', encoding='utf-8')
        self.addCleanup(output.close)
        with (
            patch('chat.management.commands.evaluate_chat.knowledge_base.retrieve', side_effect=[[], [], []]),
            patch('chat.management.commands.evaluate_chat.generate_reply', side_effect=[
                {'reply': 'True [1]'},
                {'reply': 'The provided dataset does not cover this question.'},
                GeminiError('network unavailable'),
            ]),
        ):
            call_command('evaluate_chat', file=question_file, delay=0, stdout=output)

        output.seek(0)
        report = output.read()
        self.assertIn('PASS covered', report)
        self.assertIn('NOT COVERED missing', report)
        self.assertIn('ERROR failure: network unavailable', report)
        self.assertIn('Score: 1/2 evaluated (50.0%)', report)
        self.assertIn('Not covered: 1 (included as incorrect)', report)
        self.assertIn('Errors: 1 (excluded from accuracy)', report)

    def test_unexpected_programming_errors_are_not_swallowed(self):
        question_file = self.write_questions([self.tf_question()])
        with (
            patch('chat.management.commands.evaluate_chat.knowledge_base.retrieve', return_value=[]),
            patch(
                'chat.management.commands.evaluate_chat.generate_reply',
                side_effect=RuntimeError('bug'),
            ),
            self.assertRaises(RuntimeError),
        ):
            call_command('evaluate_chat', file=question_file, delay=0)

    def test_limit_sampling_delay_and_json_output(self):
        questions = [self.tf_question(f'tf-{index}') for index in range(1, 5)]
        question_file = self.write_questions(questions)
        output_file = Path(tempfile.NamedTemporaryFile(suffix='.json', delete=False).name)
        self.addCleanup(output_file.unlink, missing_ok=True)
        expected_sample = __import__('random').Random(17).sample(questions, 2)
        with (
            patch('chat.management.commands.evaluate_chat.knowledge_base.retrieve', return_value=[]),
            patch(
                'chat.management.commands.evaluate_chat.generate_reply',
                return_value={'reply': 'true'},
            ) as generate_reply,
            patch('chat.management.commands.evaluate_chat.time.sleep') as sleep,
        ):
            call_command(
                'evaluate_chat', file=question_file, sample=2, seed=17, delay=1,
                output=output_file, stdout=io.StringIO(),
            )

        self.assertEqual(generate_reply.call_count, 2)
        self.assertEqual(
            [call.args[0].splitlines()[0] for call in generate_reply.call_args_list],
            [question['question'] for question in expected_sample],
        )
        self.assertEqual(sleep.call_count, 1)
        report = json.loads(output_file.read_text(encoding='utf-8'))
        self.assertEqual(len(report['results']), 2)
        self.assertEqual(report['summary']['accuracy_percent'], 100.0)
        self.assertEqual(report['results'][0]['question'], expected_sample[0])
        self.assertEqual(report['results'][1]['question'], expected_sample[1])
        self.assertIn('answer', report['results'][0]['question'])

        limit_output = tempfile.SpooledTemporaryFile(mode='w+', encoding='utf-8')
        self.addCleanup(limit_output.close)
        with (
            patch('chat.management.commands.evaluate_chat.knowledge_base.retrieve', return_value=[]),
            patch(
                'chat.management.commands.evaluate_chat.generate_reply',
                return_value={'reply': 'true'},
            ) as limited_generate,
        ):
            call_command('evaluate_chat', file=question_file, limit=2, delay=0, stdout=limit_output)
        self.assertEqual(limited_generate.call_count, 2)
        self.assertEqual(
            [call.args[0].splitlines()[0] for call in limited_generate.call_args_list],
            [question['question'] for question in questions[:2]],
        )

    def test_prompt_over_message_limit_fails_before_service_calls(self):
        from chat.management.commands.evaluate_chat import MAX_MESSAGE_LENGTH

        suffix = '\n\nRespond with only True or False.'
        oversized_question = self.tf_question(
            text=('x' * (MAX_MESSAGE_LENGTH - len(suffix) + 1))
        )
        question_file = self.write_questions([oversized_question])
        with (
            patch('chat.management.commands.evaluate_chat.knowledge_base.retrieve') as retrieve,
            patch('chat.management.commands.evaluate_chat.generate_reply') as generate_reply,
            self.assertRaisesRegex(CommandError, 'exceeding the .*character message limit'),
        ):
            call_command('evaluate_chat', file=question_file, delay=0)

        retrieve.assert_not_called()
        generate_reply.assert_not_called()

    def test_prompt_at_message_limit_is_accepted(self):
        from chat.management.commands.evaluate_chat import MAX_MESSAGE_LENGTH

        suffix = '\n\nRespond with only True or False.'
        question = self.tf_question(text='x' * (MAX_MESSAGE_LENGTH - len(suffix)))
        question_file = self.write_questions([question])
        with (
            patch('chat.management.commands.evaluate_chat.knowledge_base.retrieve', return_value=[]),
            patch(
                'chat.management.commands.evaluate_chat.generate_reply',
                return_value={'reply': 'true'},
            ) as generate_reply,
        ):
            call_command('evaluate_chat', file=question_file, delay=0, stdout=io.StringIO())

        self.assertEqual(len(generate_reply.call_args.args[0]), MAX_MESSAGE_LENGTH)


from . import assembly


class AssemblyGuideTests(TestCase):
    def ids(self, **params):
        return [s['id'] for s in assembly.generate_steps(assembly.normalize_build(params))]

    def test_default_build_steps_in_order(self):
        self.assertEqual(
            self.ids(),
            ['prep', 'cpu', 'm2', 'ram', 'cooler', 'standoffs', 'psu', 'board', 'gpu', 'cables', 'boot'],
        )

    def test_aio_mounts_radiator_before_board_and_pump_after(self):
        ids = self.ids(cooler='aio')
        self.assertNotIn('cooler', ids)
        self.assertLess(ids.index('radiator'), ids.index('board'))
        self.assertLess(ids.index('board'), ids.index('pump'))

    def test_pump_step_has_no_air_cooler_instructions(self):
        steps = assembly.generate_steps(assembly.normalize_build({'cooler': 'aio'}))
        pump = next(s for s in steps if s['id'] == 'pump')
        text = ' '.join(pump['instructions'] + [pump['tip']]).lower()
        self.assertNotIn('heatsink', text)
        self.assertNotIn('clip the fan', text)
        self.assertNotIn('raise the fan', text)
        self.assertIn('aio_pump', text)

    def test_storage_and_gpu_choices_add_or_remove_steps(self):
        ids = self.ids(storage='sata', gpu='none')
        self.assertIn('sata', ids)
        self.assertNotIn('m2', ids)
        self.assertNotIn('gpu', ids)
        self.assertTrue({'m2', 'sata'} <= set(self.ids(storage='both')))

    def test_air_and_stock_coolers_go_on_before_the_board(self):
        for cooler in ('air', 'stock'):
            ids = self.ids(cooler=cooler, board='itx')
            self.assertLess(ids.index('cooler'), ids.index('board'))

    def test_socket_changes_cpu_instructions(self):
        def cpu_text(socket):
            step = assembly.generate_steps(assembly.normalize_build({'socket': socket}))[1]
            return ' '.join(step['instructions'] + step['warnings'])
        self.assertIn('pins on the bottom', cpu_text('am4'))
        self.assertIn('load plate', cpu_text('lga1700'))
        self.assertNotIn('load plate', cpu_text('am4'))

    def test_ram_slot_advice_matches_stick_count(self):
        def ram(**params):
            steps = assembly.generate_steps(assembly.normalize_build(params))
            return next(s for s in steps if s['id'] == 'ram')
        self.assertIn('A2 and B2', ram(ram='2')['summary'])
        self.assertIn('all four', ram(ram='4')['summary'])
        self.assertIn('DDR4', ' '.join(ram(socket='am4')['instructions']))

    def test_itx_with_four_sticks_is_flagged_and_capped(self):
        build = assembly.normalize_build({'board': 'itx', 'ram': '4'})
        self.assertEqual(assembly.ram_sticks(build), 2)
        self.assertEqual(len(assembly.compatibility_issues(build)), 1)
        self.assertEqual(assembly.compatibility_issues(assembly.normalize_build({})), [])

    def test_no_gpu_warns_about_integrated_graphics(self):
        boot = assembly.generate_steps(assembly.normalize_build({'gpu': 'none'}))[-1]
        self.assertTrue(any('integrated graphics' in w for w in boot['warnings']))

    def test_normalize_rejects_unknown_values_and_truncates_names(self):
        build = assembly.normalize_build({'socket': 'lga775', 'ram': '<script>', 'cpu_name': 'x' * 500})
        self.assertEqual(build['socket'], 'am5')
        self.assertEqual(build['ram'], '2')
        self.assertEqual(len(build['cpu_name']), assembly.NAME_MAX_LENGTH)

    def test_part_names_appear_in_steps(self):
        steps = assembly.generate_steps(assembly.normalize_build({'cpu_name': 'Ryzen 7 7800X3D'}))
        self.assertIn('Ryzen 7 7800X3D', steps[1]['summary'])

    def test_build_form_page_prefills_from_query(self):
        response = self.client.get(reverse('chat:build_form'), {'cooler': 'aio', 'gpu_name': 'RTX 5070'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="aio" checked')
        self.assertContains(response, 'value="RTX 5070"')

    def test_guide_page_renders_steps_and_escapes_names(self):
        response = self.client.get(
            reverse('chat:assembly_guide'),
            {'board': 'itx', 'ram': '4', 'cpu_name': '</script><b>x'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="guide-data"')
        self.assertContains(response, 'Mini-ITX boards have only two RAM slots')
        self.assertNotContains(response, '</script><b>x')


class TfidfRetrievalTests(TestCase):
    def setUp(self):
        self.source = KnowledgeSource.objects.create(
            title='Guide', source_type='web', location='https://example.com/g'
        )

    def _chunks(self, texts):
        for i, text in enumerate(texts):
            DocumentChunk.objects.create(source=self.source, position=i, content=text)

    def test_empty_knowledge_base_and_blank_queries_return_nothing(self):
        self.assertEqual(knowledge_base.retrieve('DDR5 memory'), [])
        self._chunks(['DDR5 memory slots'])
        for query in ('', '   ', None):
            self.assertEqual(knowledge_base.retrieve(query), [])

    def test_query_without_vocabulary_overlap_returns_nothing(self):
        self._chunks(['DDR5 memory slots', 'Power supply wattage'])
        self.assertEqual(knowledge_base.retrieve('zzzqqq xylophone'), [])

    def test_ranks_by_similarity_and_caps_at_twenty(self):
        self._chunks(['GPU power connectors'] + [f'DDR5 memory guide {i}' for i in range(30)])
        matches = knowledge_base.retrieve('DDR5 memory guide')
        self.assertEqual(len(matches), 20)
        scores = [m['score'] for m in matches]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(knowledge_base.retrieve('GPU power')[0]['content'], 'GPU power connectors')
        self.assertEqual(len(knowledge_base.retrieve('DDR5', limit=3)), 3)

    def test_results_keep_citation_metadata(self):
        self._chunks(['DDR5 memory slots'])
        match = knowledge_base.retrieve('DDR5')[0]
        for key in ('chunk_id', 'source_id', 'content', 'source_title', 'source_url', 'source_link'):
            self.assertIn(key, match)
        self.assertEqual(match['source_url'], 'https://example.com/g')

    def test_index_refreshes_when_chunks_change(self):
        self._chunks(['DDR5 memory slots'])
        self.assertEqual(knowledge_base.retrieve('storage'), [])
        DocumentChunk.objects.create(
            source=self.source, position=1, content='NVMe storage drives'
        )
        self.assertEqual(len(knowledge_base.retrieve('storage')), 1)


@override_settings(GEMINI_API_KEY='test-key', GEMINI_API_KEYS=['test-key'])
class QueryRouterTests(TestCase):
    history = [
        {'role': 'user', 'content': 'When is the course drop deadline?'},
        {'role': 'assistant', 'content': 'The drop deadline is in week 8 [1].'},
    ]

    def route(self, message, model_text, history=None):
        from .services import route_query
        with patch('chat.services._call_rewriter', return_value=model_text) as call:
            result = route_query(message, self.history if history is None else history)
        return result, call

    def system_text_for(self, category):
        from .services import generate_reply
        with patch('chat.services.urllib.request.urlopen') as urlopen_mock:
            urlopen_mock.return_value = _raw_gemini_response({
                'candidates': [{'content': {'parts': [{'text': 'ok'}]}, 'finishReason': 'STOP'}],
                'usageMetadata': {'promptTokenCount': 1, 'candidatesTokenCount': 1},
            })
            generate_reply('hi', [], [], category=category)
        sent = json.loads(urlopen_mock.call_args.args[0].data)
        return sent['systemInstruction']['parts'][0]['text']

    def test_shipped_categories_file_is_valid_and_has_no_default(self):
        from .services import load_categories
        categories = load_categories()
        self.assertEqual(set(categories), {'FACTUAL', 'EXPLANATION', 'CREATIVE', 'RECOMMENDATION'})
        self.assertNotIn('DEFAULT', categories)
        for info in categories.values():
            self.assertTrue(info['description'] and info['system_prompt'])

    def test_factual_query_routes_and_injects_its_system_prompt(self):
        from .services import DEFAULT_PROMPT, GROUNDING_RULES, load_categories
        message = 'Which socket does Ryzen 7000 use?'
        result, _ = self.route(message, 'FACTUAL | NEW | something else', history=[])
        self.assertEqual(result, ('FACTUAL', 'NEW', message))
        text = self.system_text_for(result[0])
        self.assertIn(load_categories()['FACTUAL']['system_prompt'], text)
        self.assertIn(GROUNDING_RULES, text)  # citations stay guaranteed
        self.assertNotIn(DEFAULT_PROMPT, text)

    def test_follow_up_clarification_routes_to_explanation_with_rewritten_query(self):
        result, _ = self.route(
            'Can you clarify that?', 'EXPLANATION | FOLLOW_UP | clarify course drop deadline policy'
        )
        self.assertEqual(result, ('EXPLANATION', 'FOLLOW_UP', 'clarify course drop deadline policy'))

    def test_creative_query_routes_to_creative(self):
        message = 'Give me ideas for a white quiet gaming build'
        result, _ = self.route(message, 'CREATIVE | NEW | x')
        self.assertEqual(result, ('CREATIVE', 'NEW', message))
        from .services import load_categories
        self.assertIn(load_categories()['CREATIVE']['system_prompt'], self.system_text_for('CREATIVE'))

    def test_none_or_unrecognised_category_falls_back_to_default_prompt(self):
        from .services import DEFAULT_PROMPT
        for model_text in ('NONE | NEW | hello', 'POETRY | NEW | hello', 'DEFAULT | NEW | hello'):
            with self.subTest(model_text=model_text):
                result, _ = self.route('hello', model_text, history=[])
                self.assertEqual(result, ('DEFAULT', 'NEW', 'hello'))
        self.assertTrue(self.system_text_for('DEFAULT').startswith(DEFAULT_PROMPT))
        self.assertTrue(self.system_text_for(None).startswith(DEFAULT_PROMPT))

    def test_missing_empty_or_malformed_categories_file_falls_back_safely(self):
        import tempfile
        from pathlib import Path
        from . import services
        bad_files = {
            'missing': None,
            'empty': '',
            'malformed': '{"FACTUAL": {"description": ',
            'not_an_object': '[1, 2, 3]',
            'bad_entries': '{"FACTUAL": "text", "EXPLANATION": {"description": "d"}, '
                           '"CREATIVE": {"system_prompt": "p"}}',
        }
        with tempfile.TemporaryDirectory() as folder:
            for name, content in bad_files.items():
                path = Path(folder) / f'{name}.json'
                if content is not None:
                    path.write_text(content, encoding='utf-8')
                with self.subTest(name=name), patch.object(services, 'CATEGORIES_PATH', path):
                    self.assertEqual(services.load_categories(), {})
                    result, _ = self.route('Which socket?', 'FACTUAL | NEW | x', history=[])
                    self.assertEqual(result, ('DEFAULT', 'NEW', 'Which socket?'))
                    self.assertTrue(self.system_text_for('FACTUAL').startswith(services.DEFAULT_PROMPT))

    def test_default_is_reserved_and_one_bad_entry_does_not_hide_the_good_ones(self):
        import tempfile
        from pathlib import Path
        from . import services
        content = json.dumps({
            'DEFAULT': {'description': 'd', 'system_prompt': 'hijack'},
            'good': {'description': 'a rule', 'system_prompt': 'be good'},
            'bad': {'description': 'no prompt'},
        })
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'c.json'
            path.write_text(content, encoding='utf-8')
            self.assertEqual(
                services.load_categories(path),
                {'GOOD': {'description': 'a rule', 'system_prompt': 'be good'}},
            )

    def test_router_runs_on_the_first_turn_and_keeps_the_raw_query(self):
        result, call = self.route('Which PSU?', 'FACTUAL | FOLLOW_UP | invented words', history=[])
        call.assert_called_once()
        self.assertEqual(result, ('FACTUAL', 'NEW', 'Which PSU?'))

    def test_new_query_never_carries_earlier_keywords(self):
        result, _ = self.route('How do I mount a cooler?', 'CREATIVE | NEW | course drop deadline cooler')
        self.assertEqual(result, ('CREATIVE', 'NEW', 'How do I mount a cooler?'))

    def test_hybrid_merges_subject_and_new_angle(self):
        result, _ = self.route(
            'What about during the summer semester?',
            'FACTUAL | HYBRID | course drop deadline policy summer semester',
        )
        self.assertEqual(result, ('FACTUAL', 'HYBRID', 'course drop deadline policy summer semester'))

    def test_parsing_is_forgiving_about_case_spacing_and_missing_pipes(self):
        cases = {
            '  factual | follow-up |  clarify   deadline  ': ('FACTUAL', 'FOLLOW_UP', 'clarify deadline'),
            'FACTUAL | follow up | a | b': ('FACTUAL', 'FOLLOW_UP', 'a | b'),
            'FOLLOW_UP | clarify deadline': ('DEFAULT', 'FOLLOW_UP', 'clarify deadline'),
            'FACTUAL | clarify deadline': ('FACTUAL', 'NEW', 'Why?'),
            'FACTUAL': ('FACTUAL', 'NEW', 'Why?'),
            'FACTUAL | FOLLOW_UP |   ': ('FACTUAL', 'NEW', 'Why?'),
            'FACTUAL | MAYBE | x': ('FACTUAL', 'NEW', 'Why?'),
            'no separators at all': ('DEFAULT', 'NEW', 'Why?'),
            '': ('DEFAULT', 'NEW', 'Why?'),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                result, _ = self.route('Why?', text)
                self.assertEqual(result, expected)

    def test_model_failure_falls_back_to_default_new_raw_query(self):
        from .services import route_query
        with patch('chat.services._call_rewriter', side_effect=TimeoutError('slow')):
            self.assertEqual(route_query('Why?', self.history), ('DEFAULT', 'NEW', 'Why?'))

    def test_router_prompt_lists_live_categories_and_allows_none(self):
        from .services import build_router_prompt, load_categories
        prompt = build_router_prompt(load_categories())
        for name, info in load_categories().items():
            self.assertIn(f'- {name}: {info["description"]}', prompt)
        self.assertIn('NONE', prompt)
        self.assertIn('never force a fit', prompt)
        self.assertIn('always answer NONE', build_router_prompt({}))

    def test_router_sees_only_last_two_messages_with_deterministic_settings(self):
        from .services import _call_rewriter, route_query
        long_history = [
            {'role': 'user' if i % 2 == 0 else 'assistant', 'content': f'msg{i}'} for i in range(6)
        ]
        with patch('chat.services._call_rewriter', return_value='NONE | NEW | q') as call:
            route_query('q', long_history)
        prompt = call.call_args.args[0]
        self.assertIn('msg4', prompt)
        self.assertIn('msg5', prompt)
        self.assertNotIn('msg3', prompt)
        with patch('chat.services.urllib.request.urlopen') as urlopen_mock:
            urlopen_mock.return_value = _raw_gemini_response(
                {'candidates': [{'content': {'parts': [{'text': 'NONE | NEW | q'}]}}]}
            )
            _call_rewriter('x')
        config = json.loads(urlopen_mock.call_args.args[0].data)['generationConfig']
        self.assertEqual(config['temperature'], 0)
        self.assertEqual(config['maxOutputTokens'], 70)

    def test_view_passes_the_category_and_rewritten_query_through(self):
        url = reverse('chat:send_message')
        with patch('chat.views.route_query', return_value=('EXPLANATION', 'FOLLOW_UP', 'ddr5 slots')), \
                patch('chat.views.knowledge_base.retrieve', return_value=[]) as retrieve, \
                patch('chat.views.generate_reply', return_value={'reply': 'ok', 'sources': []}) as reply:
            self.client.post(
                url, data=json.dumps({'message': 'why?', 'history': self.history}),
                content_type='application/json',
            )
        self.assertEqual(retrieve.call_args.args[0], 'ddr5 slots')
        self.assertEqual(reply.call_args.kwargs['category'], 'EXPLANATION')

    def test_generation_call_gets_at_most_four_history_messages(self):
        from .services import generate_reply, window_history
        history = []
        for i in range(10):
            history.append({'role': 'user', 'content': f'q{i}', 'chunks': ['OLD CHUNK']})
            history.append({'role': 'assistant', 'content': f'a{i}', 'chunks': ['OLD CHUNK']})
        windowed = window_history(history)
        self.assertEqual([t['content'] for t in windowed], ['q8', 'a8', 'q9', 'a9'])
        self.assertTrue(all(set(t) == {'role', 'content'} for t in windowed))
        self.assertEqual(window_history(history[:7])[0]['role'], 'user')
        with patch('chat.services.urllib.request.urlopen') as urlopen_mock:
            urlopen_mock.return_value = _raw_gemini_response({
                'candidates': [{'content': {'parts': [{'text': 'ok'}]}, 'finishReason': 'STOP'}],
                'usageMetadata': {'promptTokenCount': 1, 'candidatesTokenCount': 1},
            })
            generate_reply('now', history, [])
        contents = json.loads(urlopen_mock.call_args.args[0].data)['contents']
        self.assertEqual(len(contents), 5)  # 4 history messages + the current one
        self.assertNotIn('OLD CHUNK', json.dumps(contents))


class ApiKeyRotationTests(TestCase):
    @staticmethod
    def ok_response():
        return _raw_gemini_response({
            'candidates': [{'content': {'parts': [{'text': 'ok'}]}, 'finishReason': 'STOP'}],
            'usageMetadata': {'promptTokenCount': 1, 'candidatesTokenCount': 1},
        })

    @staticmethod
    def sent_keys(urlopen_mock):
        return [call.args[0].get_header('X-goog-api-key') for call in urlopen_mock.call_args_list]

    @override_settings(GEMINI_API_KEYS=['k1', 'k2', 'k3'])
    def test_each_request_starts_on_the_next_key_and_wraps_around(self):
        from . import services
        with patch.object(services, '_key_counter', 0):
            firsts = [services.rotated_keys()[0] for _ in range(7)]
        self.assertEqual(firsts, ['k1', 'k2', 'k3', 'k1', 'k2', 'k3', 'k1'])

    @override_settings(GEMINI_API_KEYS=['only'])
    def test_a_single_key_works(self):
        from . import services
        self.assertEqual([services.rotated_keys() for _ in range(2)], [['only'], ['only']])

    @override_settings(GEMINI_API_KEYS=[])
    def test_no_keys_returns_empty(self):
        from . import services
        self.assertEqual(services.rotated_keys(), [])

    @override_settings(GEMINI_API_KEYS=['k1', 'k2', 'k3'])
    def test_consecutive_replies_use_different_keys(self):
        from . import services
        with patch.object(services, '_key_counter', 0), \
                patch('chat.services.urllib.request.urlopen') as urlopen_mock:
            urlopen_mock.side_effect = lambda *a, **k: self.ok_response()
            for _ in range(3):
                services.generate_reply('hi', [], [])
        self.assertEqual(self.sent_keys(urlopen_mock), ['k1', 'k2', 'k3'])

    @override_settings(GEMINI_API_KEYS=['k1', 'k2', 'k3'])
    def test_rate_limited_key_is_skipped_for_the_next_one(self):
        from . import services
        limited = urllib.error.HTTPError('u', 429, 'Too Many', {}, io.BytesIO(b'{}'))
        with patch.object(services, '_key_counter', 0), \
                patch('chat.services.urllib.request.urlopen') as urlopen_mock:
            urlopen_mock.side_effect = [limited, self.ok_response()]
            result = services.generate_reply('hi', [], [])
        self.assertEqual(result['reply'], 'ok')
        self.assertEqual(self.sent_keys(urlopen_mock), ['k1', 'k2'])

    @override_settings(GEMINI_API_KEYS=['k1', 'k2'])
    def test_error_is_raised_once_every_key_is_rate_limited(self):
        from . import services
        def limited(*args, **kwargs):
            return (_ for _ in ()).throw(urllib.error.HTTPError('u', 429, 'x', {}, io.BytesIO(b'{}')))
        with patch('chat.services.urllib.request.urlopen', side_effect=limited) as urlopen_mock:
            with self.assertRaises(services.GeminiError) as caught:
                services.generate_reply('hi', [], [])
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(urlopen_mock.call_count, 2)

    def test_settings_pool_accepts_any_mix_of_formats(self):
        import importlib
        import os
        from config import settings as project_settings
        env = {
            'GEMINI_API_KEY': 'a',
            'GEMINI_API_KEYS': 'b, c\nd',
            'GEMINI_API_KEY_3': 'f',
            'GEMINI_API_KEY_2': 'e',
            'GEMINI_API_KEY_X': 'ignored',
        }
        no_dotenv = patch('pathlib.Path.read_text', side_effect=OSError)
        with patch.dict(os.environ, env, clear=True), no_dotenv:
            module = importlib.reload(project_settings)
            self.assertEqual(module.GEMINI_API_KEYS, ['a', 'b', 'c', 'd', 'e', 'f'])
        with patch.dict(os.environ, {'GEMINI_API_KEY': 'solo'}, clear=True), no_dotenv:
            self.assertEqual(importlib.reload(project_settings).GEMINI_API_KEYS, ['solo'])
        importlib.reload(project_settings)


class ResponseCategoryTests(TestCase):
    def test_response_includes_category_and_query_type_for_the_ui(self):
        with patch('chat.views.route_query', return_value=('CREATIVE', 'NEW', 'build ideas')), \
                patch('chat.views.knowledge_base.retrieve', return_value=[]), \
                patch('chat.views.generate_reply', return_value={'reply': 'ok', 'sources': []}):
            data = self.client.post(
                reverse('chat:send_message'),
                data=json.dumps({'message': 'ideas?'}),
                content_type='application/json',
            ).json()
        self.assertEqual((data['category'], data['query_type']), ('CREATIVE', 'NEW'))
