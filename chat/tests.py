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

    @patch('chat.views.knowledge_base.reload_knowledge_base')
    def test_reload_api_returns_conflict_while_reload_running(self, reload_mock):
        reload_mock.side_effect = knowledge_base.ReloadInProgressError('busy')
        self.client.force_login(self.staff)

        response = self.client.post(reverse('chat:knowledge_base_reload_api'))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['error'], 'busy')
