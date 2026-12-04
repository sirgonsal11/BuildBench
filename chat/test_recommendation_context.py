"""Recommendation evidence selection, without network or database access."""
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from . import knowledge_base as kb


class RecommendationContextTests(unittest.TestCase):
    def setUp(self):
        self.sources = patch.object(kb, 'KnowledgeSource').start()
        self.candidates = patch.object(kb, 'retrieve_component_candidates').start()
        self.retrieve = patch.object(kb, 'retrieve').start()
        self.addCleanup(patch.stopall)
        self.sources.objects.filter.return_value = []
        self.candidates.return_value = []
        self.retrieve.return_value = []

    def source(self, pk, role, components, models=None):
        return SimpleNamespace(pk=pk, configuration={
            'recommendation_role': role,
            'recommendation_components': components,
            'recommendation_models': models or [],
        })

    def chunk(self, pk, content='Evidence'):
        return {'chunk_id': pk, 'content': content}

    def test_storage_uses_price_retrieval(self):
        row = self.chunk(1)
        self.candidates.return_value = [row]
        self.assertEqual(kb.retrieve_recommendation_context(
            'storage', Decimal('100'), 'SSD', minimum_gb=1000,
            require_ssd=True), [row])
        self.candidates.assert_called_once_with(
            'storage', Decimal('100'), 3, minimum_gb=1000, require_ssd=True)

    def test_cpu_keeps_existing_candidate_call(self):
        kb.retrieve_recommendation_context('cpu', Decimal('300'), 'CPU')
        self.candidates.assert_called_once_with('cpu', Decimal('300'), 3)

    def test_missing_budget_skips_price_filter_but_keeps_guide(self):
        self.sources.objects.filter.return_value = [
            self.source(2, 'buying_guide', ['gpu'])]
        guide = self.chunk(20)
        self.retrieve.return_value = [guide]
        self.assertEqual(kb.retrieve_recommendation_context('gpu', None, 'GPU'), [guide])
        self.candidates.assert_not_called()
        self.retrieve.assert_called_once_with('GPU', limit=5, source_ids=[2])

    def test_no_affordable_rows_still_returns_guide(self):
        self.sources.objects.filter.return_value = [
            self.source(2, 'buying_guide', ['gpu'])]
        guide = self.chunk(20)
        self.retrieve.return_value = [guide]
        self.assertEqual(kb.retrieve_recommendation_context('gpu', 1, 'GPU'), [guide])

    def test_other_parts_use_scoped_specs_and_guide(self):
        self.sources.objects.filter.return_value = [
            self.source(2, 'buying_guide', ['ram']),
            self.source(3, 'specifications', ['ram']),
            self.source(4, 'review', ['gpu']),
        ]
        spec, guide = self.chunk(30), self.chunk(20)
        self.retrieve.side_effect = [[spec], [guide]]
        self.assertEqual(kb.retrieve_recommendation_context('ram', 100, 'DDR5'), [spec, guide])
        self.candidates.assert_not_called()
        self.assertEqual([c.kwargs['source_ids'] for c in self.retrieve.call_args_list], [[3], [2]])

    def test_model_reviews_match_shortlist(self):
        self.candidates.return_value = [self.chunk(1,
            'Videocard Name: Test GPU | G3D Mark: 5000 | Price (USD): $200')]
        self.sources.objects.filter.return_value = [
            self.source(3, 'review', ['gpu'], ['Test GPU']),
            self.source(4, 'review', ['gpu'], ['Other GPU']),
        ]
        review = self.chunk(30)
        self.retrieve.return_value = [review]
        result = kb.retrieve_recommendation_context('gpu', 300, 'gaming')
        self.assertEqual(result[-1], review)
        self.retrieve.assert_called_once_with('Test GPU gaming', limit=5, source_ids=[3])

    def test_fallback_only_searches_enabled_source_ids(self):
        self.sources.objects.filter.return_value = [SimpleNamespace(pk=2, configuration={})]
        kb.retrieve_recommendation_context('case', 100, 'small case')
        self.sources.objects.filter.assert_called_once_with(enabled=True)
        self.retrieve.assert_called_once_with('small case', limit=3, source_ids=[2])

    def test_empty_dataset_does_not_trigger_unrestricted_retrieval(self):
        kb.retrieve_recommendation_context(None, None, 'build')
        self.retrieve.assert_called_once_with('build', limit=3, source_ids=[])

    def test_malformed_metadata_is_ignored(self):
        for value in (None, [], 'gpu', {'recommendation_components': 'gpu'},
                      {'recommendation_components': [42, None]}):
            self.assertEqual(kb._recommendation_labels(value, 'recommendation_components'), [])

    def test_supporting_chunks_are_deduplicated(self):
        self.sources.objects.filter.return_value = [
            self.source(2, 'review', ['psu']),
            self.source(3, 'buying_guide', ['psu'])]
        same = self.chunk(10)
        self.retrieve.return_value = [same]
        self.assertEqual(kb.retrieve_recommendation_context('psu', 100, 'quiet'), [same])


class StorageCandidateTests(unittest.TestCase):
    def test_capacity_and_ssd_constraints_preserve_citations(self):
        source = SimpleNamespace(title='Drive list', source_type='web', location='https://example.org/drives')
        def chunk(pk, row):
            return SimpleNamespace(pk=pk, source_id=10, source=source,
                                   content=row, citation_url='')
        rows = [
            chunk(1, 'Drive Name: Example 256GB SSD | Disk Rating (higher is better): 9000 | Price (USD): $20'),
            chunk(2, 'Drive Name: Example 1TB SSD | Size: 931.5 GB | Disk Rating (higher is better): 8000 | Price (USD): $80'),
            chunk(3, 'Drive Name: Example 2TB HDD | Disk Rating (higher is better): 7000 | Price (USD): $70'),
            chunk(4, 'Drive Name: Premium 1TB SSD | Disk Rating (higher is better): 10000 | Price (USD): $150'),
        ]
        with patch.object(kb, 'DocumentChunk') as model, patch.object(kb, 'source_link', return_value='https://example.org/drives'):
            model.objects.select_related.return_value.filter.return_value.order_by.return_value = rows
            result = kb.retrieve_component_candidates('storage', 100, minimum_gb=1000, require_ssd=True)
        self.assertEqual([c['chunk_id'] for c in result], [2])
        self.assertEqual(result[0]['source_id'], 10)
        self.assertEqual(result[0]['source_link'], 'https://example.org/drives')


class RecommendationViewTests(unittest.TestCase):
    def test_all_component_types_use_recommendation_flow(self):
        from . import views
        import json
        for component in ('gpu', 'cpu', 'storage', 'ram', 'motherboard', 'psu', 'case', 'cooler'):
            with self.subTest(component=component), patch.object(views, 'route_query', return_value=('RECOMMENDATION', 'NEW', 'query')), patch.object(views.recommendations, 'resolve_component_request', return_value={'component_type': component, 'budget_scope': 'component', 'budget_amount': Decimal('100')}), patch.object(views.knowledge_base, 'retrieve_recommendation_context', return_value=[]) as retrieve, patch.object(views, 'generate_reply', return_value={'reply': 'ok'}):
                views.send_message(SimpleNamespace(method='POST', body=json.dumps({'message': 'question'}).encode()))
                retrieve.assert_called_once_with(component, budget=Decimal('100'), query='query', limit=3)

    def test_ambiguous_and_build_budgets_are_not_component_allowances(self):
        from . import views
        import json
        for scope in (None, 'build'):
            with self.subTest(scope=scope), patch.object(views, 'route_query', return_value=('RECOMMENDATION', 'NEW', 'query')), patch.object(views.recommendations, 'resolve_component_request', return_value={'component_type': 'gpu', 'budget_scope': scope, 'budget_amount': Decimal('1200')}), patch.object(views.knowledge_base, 'retrieve_recommendation_context', return_value=[]) as retrieve, patch.object(views, 'generate_reply', return_value={'reply': 'ok'}):
                views.send_message(SimpleNamespace(method='POST', body=json.dumps({'message': 'question'}).encode()))
                self.assertIsNone(retrieve.call_args.kwargs['budget'])
