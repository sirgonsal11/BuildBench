"""Run with: python manage.py test chat.test_recommendations"""
import unittest
from decimal import Decimal
from chat import recommendations as r
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from . import knowledge_base as kb

def u(text):
    return {'role': 'user', 'content': text}


def a(text):
    return {'role': 'assistant', 'content': text}


def expected(component, amount=None, scope=None):
    return dict(component_type=component, budget_amount=Decimal(str(amount)) if amount is not None else None, budget_scope=scope)


EXTRACTION_CASES = [
    ('ambiguous', 'What would be a good GPU if my budget is $1200?', expected('gpu', 1200)),
    ('for_price', 'Recommend a GPU for $300.', expected('gpu', 300, 'component')),
    ('spend_on', 'I have $300 to spend on a GPU.', expected('gpu', 300, 'component')),
    ('word_after_price', 'My GPU budget is $300 keeping the rest.', expected('gpu', 300, 'component')),
    ('under', 'Recommend a GPU under $300.', expected('gpu', 300, 'component')),
    ('k', 'My GPU budget is $1k.', expected('gpu', 1000, 'component')),
    ('decimal_k', 'My CPU budget is $1.5k.', expected('cpu', 1500, 'component')),
    ('usd', 'My GPU budget is 300 USD.', expected('gpu', 300, 'component')),
    ('dollars', 'My RAM budget is 100 dollars.', expected('ram', 100, 'component')),
    ('commas', 'My GPU budget is $1,200.50.', expected('gpu', '1200.50', 'component')),
    ('whole_build', 'My entire PC budget is $1200. Which GPU should I get?', expected('gpu', 1200, 'build')),
    ('gpu_alone', 'My budget is $300 for the graphics card alone, for gaming.', expected('gpu', 300, 'component')),
    ('ssd_capacity', 'My SSD budget is $100 for a 1TB SSD.', expected('storage', 100, 'component')),
    ('have_budget', 'I have a GPU budget of $300.', expected('gpu', 300, 'component')),
    ('owned_psu', 'My GPU budget is $300. I have a 650W PSU.', expected('gpu', 300, 'component')),
    ('owned_cpu', 'I have a CPU. Recommend a GPU under $300.', expected('gpu', 300, 'component')),
    ('cooler', 'My CPU cooler budget is $60.', expected('cooler', 60, 'component')),
    ('multi_parts', 'Recommend a CPU and GPU under $500.', expected(None, 500)),
    ('replacement_gpu_budget', 'I want to upgrade my GPU. I had a geforce 1080 before.' 'I am willing to spend $500 on a new one.', expected('gpu', 500, 'component')),
]
for name, amount in [('negative', '$-300'), ('negative_prefix', '-$300'), ('zero', '$0'), ('malformed_comma', '$1,2'), ('suffix', '$300abc'), ('decimal_precision', '$1.234'), ('bad_k', '$300kfoo'), ('range', '$300-$400'), ('range_bare', '$300-400'), ('range_to', '$300 to 400'), ('multiple_amounts', '$300 or $400')]:
    EXTRACTION_CASES.append((name, 'My GPU budget is ' + amount, expected('gpu', None, 'component')))


class RecommendationRequestTests(unittest.TestCase):
    pass


def extraction_test(text, result):
    def test(self):
        self.assertEqual(r.extract_component_request(text), result)
    return test


for name, text, result in EXTRACTION_CASES:
    setattr(RecommendationRequestTests, 'test_' + name, extraction_test(text, result))


HISTORY_CASES = [
    ('third_turn', [u('What GPU should I buy with a $1200 budget?'), a('Whole PC or GPU?'), u('The GPU alone.'), a('What use?')], 'Gaming at 1440p.', 'FOLLOW_UP', expected('gpu', 1200, 'component')),
    ('budget_update', [u('My GPU budget is $300.')], 'Increase it to $350.', 'HYBRID', expected('gpu', 350, 'component')),
    ('component_change', [u('My GPU budget is $300.')], 'Actually, recommend a CPU instead.', 'HYBRID', expected('cpu')),
    ('new_ignores_history', [u('My GPU budget is $300.')], 'My SSD budget is $100.', 'NEW', expected('storage', 100, 'component')),
    ('assistant_ignored', [u('My GPU budget is $300.'), a('A card costs $900.')], 'Gaming.', 'FOLLOW_UP', expected('gpu', 300, 'component')),
    ('whole_pc_followup', [u('A good GPU with my $1200 budget?')], 'The whole PC.', 'FOLLOW_UP', expected('gpu', 1200, 'build')),
    ('shorthand', [u('A good GPU with my $300 budget?')], 'Just that part.', 'FOLLOW_UP', expected('gpu', 300, 'component')),
    ('bad_update', [u('My GPU budget is $300.')], 'Increase to $300-$400.', 'FOLLOW_UP', expected('gpu', None, 'component')),
    ('currency_update', [u('My GPU budget is $300.')], 'Make it €350.', 'FOLLOW_UP', expected('gpu', None, 'component')),
    ('reset', [u('My GPU budget is $300.')], 'Start over.', 'FOLLOW_UP', expected(None)),
    ('longer_history', [u('My GPU budget is $300.'), u('Increase it to $350.'), u('Gaming at 1440p.')], 'No ray tracing.', 'FOLLOW_UP', expected('gpu', 350, 'component')),
]


def history_test(history, message, kind, result):
    def test(self):
        self.assertEqual(r.resolve_component_request(message, history, kind), result)
    return test


for name, history, message, kind, result in HISTORY_CASES:
    setattr(RecommendationRequestTests, 'test_' + name, history_test(history, message, kind, result))


class RecommendationEvidenceTests(unittest.TestCase):
    def test_gpu_wrappers_preserve_source_and_filter_price(self):
        text = ('Videocard Name: Example GPU | Passmark G3D Mark (higher is better): 12,000 | Price (USD): $249.00*\n'
                'Videocard Name: Costly GPU | Passmark G3D Mark (higher is better): 20,000 | Price (USD): $400.00')
        records = r.parse_gpu_rows(text)
        records[0]['chunk'] = {'source_id': 7}
        result = r.select_gpu_candidates(records, 300)
        self.assertEqual([x['name'] for x in result], ['Example GPU'])
        self.assertEqual(result[0]['chunk'], {'source_id': 7})

    def test_missing_price_excluded(self):
        self.assertEqual(r.parse_component_rows('CPU Name: Example | CPU Mark (higher is better): 20000 | Price (USD): NA', 'cpu'), [])

    def test_duplicate_model(self):
        row = dict(component_type='gpu', name='Example', price=Decimal(100), score=Decimal(20))
        self.assertEqual(len(r.select_component_candidates([row, dict(row)], 200)), 1)

    def test_mixed_metrics_rejected(self):
        rows = [dict(component_type=t, name=t, price=Decimal(100), score=Decimal(20)) for t in ('cpu', 'gpu')]
        with self.assertRaises(ValueError):
            r.select_component_candidates(rows, 200)

    def test_storage_capacity_filter(self):
        rows = r.parse_component_rows('Drive Name: Example 1TB SSD | Size: 931.5 GB | Disk Rating (higher is better): 20,000 | Price (USD): $90', 'storage')
        self.assertEqual(rows[0]['specifications']['capacity_gb'], Decimal(1000))
        self.assertEqual(len(r.filter_storage_records(rows, 1000, require_ssd=True)), 1)
        self.assertEqual(r.filter_storage_records(rows, 2000), [])

    def test_storage_unknown_capacity_excluded(self):
        rows = r.parse_component_rows('Drive Name: Example SSD | Size: 931.5 GB | Disk Rating (higher is better): 20,000 | Price (USD): $90', 'storage')
        self.assertEqual(r.filter_storage_records(rows, 1000), [])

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
        self.assertEqual(self.retrieve.call_count, 2)
        self.retrieve.assert_called_with('GPU', limit=5, source_ids=[2])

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
        self.retrieve.side_effect = [[spec], [guide], [spec, guide]]
        self.assertEqual(kb.retrieve_recommendation_context('ram', 100, 'DDR5'), [spec, guide])
        self.candidates.assert_not_called()
        self.assertEqual([c.kwargs['source_ids'] for c in self.retrieve.call_args_list], [[3], [2], [2, 3, 4]])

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
        self.retrieve.assert_called_once_with('small case', limit=5, source_ids=[2])

    def test_empty_dataset_does_not_trigger_unrestricted_retrieval(self):
        kb.retrieve_recommendation_context(None, None, 'build')
        self.retrieve.assert_called_once_with('build', limit=5, source_ids=[])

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

    def test_untagged_manual_is_not_hidden_by_buying_guide(self):
        self.sources.objects.filter.return_value = [
            self.source(2, 'buying_guide', ['ram']),
            SimpleNamespace(pk=9, configuration={}),
        ]
        guide = self.chunk(20, 'General memory advice')
        cover = self.chunk(90, 'MSI B550-A PRO User Guide')
        installation = self.chunk(91, 'Installing DDR4 memory')
        slots = self.chunk(92, 'DIMM Slots: insert memory into DIMMA2 first')
        self.retrieve.side_effect = [[guide], [cover, installation, guide, slots]]
        result = kb.retrieve_recommendation_context(
            'ram', 100, 'MSI B550-A PRO DDR4 DIMM memory')
        self.assertEqual(result, [guide, cover, installation, slots])
        self.retrieve.assert_called_with(
            'MSI B550-A PRO DDR4 DIMM memory system memory DIMM', limit=5, source_ids=[2, 9])

    def test_document_merge_keeps_unique_ranked_results_within_limit(self):
        self.sources.objects.filter.return_value = [
            self.source(2, 'buying_guide', ['ram'])]
        guide = self.chunk(20)
        ranked = [self.chunk(n) for n in range(1, 6)]
        self.retrieve.side_effect = [[guide], ranked]
        result = kb.retrieve_recommendation_context('ram', 100, 'memory')
        self.assertEqual(result, [guide, *ranked[:4]])

    def test_tagged_guide_is_retained_when_broad_search_has_no_matches(self):
        self.sources.objects.filter.return_value = [
            self.source(2, 'buying_guide', ['ram'])]
        guide = self.chunk(20)
        self.retrieve.side_effect = [[guide], []]
        self.assertEqual(kb.retrieve_recommendation_context('ram', 100, 'memory'), [guide])

    def test_ram_uses_named_manual_before_generic_results(self):
        self.sources.objects.filter.return_value = [
            self.source(2, 'buying_guide', ['ram']),
            SimpleNamespace(pk=9, title='MSI B550-A PRO manual', configuration={}),
            SimpleNamespace(pk=10, title='MSI B650-A PRO manual', configuration={}),
        ]
        guide = self.chunk(20, 'System RAM capacity guidance')
        memory = self.chunk(91, 'Installing DDR4 memory')
        slots = self.chunk(92, 'DIMMA2 first')
        cover = self.chunk(90, 'MSI B550-A PRO User Guide')
        self.retrieve.side_effect = [[guide], [memory, slots], [cover, guide, memory]]
        query = 'What RAM should I buy for my MSI B550-A PRO motherboard? My RAM budget is $100, and I mainly play games.'
        result = kb.retrieve_recommendation_context('ram', 100, query)
        self.assertEqual(result, [memory, slots, guide, cover])
        calls = self.retrieve.call_args_list
        self.assertEqual(calls[1].kwargs['source_ids'], [9])
        self.assertIn('DIMM', calls[1].args[0])
        self.assertNotIn('DDR4', calls[1].args[0])
        self.assertNotIn('B550', calls[1].args[0])
        self.assertEqual(calls[0].args[0], 'system memory RAM DIMM compatibility capacity speed')

    def test_ram_does_not_select_another_boards_manual(self):
        self.sources.objects.filter.return_value = [
            SimpleNamespace(pk=9, title='MSI B550-A PRO manual', configuration={})]
        kb.retrieve_recommendation_context('ram', 100, 'RAM for ASUS B650')
        self.retrieve.assert_called_once_with(
            'RAM for ASUS B650 system memory DIMM', limit=5, source_ids=[9])

    def test_manual_identity_survives_hyphen_punctuation(self):
        self.sources.objects.filter.return_value = [
            SimpleNamespace(pk=9, title='MSI B550-A PRO manual', configuration={})]
        kb.retrieve_recommendation_context('ram', 100, 'RAM for MSI B550 A PRO')
        self.assertEqual(self.retrieve.call_args_list[0].kwargs['source_ids'], [9])
        self.assertEqual(self.retrieve.call_args_list[0].kwargs['limit'], 2)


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

    def test_ambiguous_and_build_budgets_stop_before_retrieval(self):
        from . import views
        import json
        for scope in (None, 'build'):
            with self.subTest(scope=scope), patch.object(views, 'route_query', return_value=('RECOMMENDATION', 'NEW', 'query')), patch.object(views.recommendations, 'resolve_component_request', return_value={'component_type': 'gpu', 'budget_scope': scope, 'budget_amount': Decimal('1200')}), patch.object(views.knowledge_base, 'retrieve_recommendation_context') as retrieve, patch.object(views, 'generate_reply') as generate:
                response = views.send_message(SimpleNamespace(method='POST', body=json.dumps({'message': 'question'}).encode()))
                data = json.loads(response.content)
                retrieve.assert_not_called()
                generate.assert_not_called()
                self.assertEqual(data['sources'], [])
                self.assertIsNone(data['usage'])
                self.assertFalse(data['truncated'])
                self.assertIn('?', data['reply'])


class BudgetClarificationTests(unittest.TestCase):
    def test_natural_whole_pc_budget(self):
        request = r.extract_component_request(
            'I have $1,200 to build a gaming PC. What graphics card should I get?')
        self.assertEqual(request, expected('gpu', 1200, 'build'))
        reply = r.recommendation_clarification(request)
        self.assertIn('$1,200 is for the whole PC', reply)
        self.assertIn('allocate to the graphics card', reply)

    def test_explicit_component_budget_needs_no_clarification(self):
        request = r.extract_component_request('What is a good GPU for $300?')
        self.assertIsNone(r.recommendation_clarification(request))

    def test_missing_budget_asks_for_component_allowance(self):
        self.assertIn('CPU alone', r.recommendation_clarification(expected('cpu')))

    def test_ambiguous_budget_asks_scope(self):
        self.assertIn('alone, or for the whole PC',
                      r.recommendation_clarification(expected('gpu', 1200)))

    def test_missing_component_asks_target(self):
        self.assertIn('Which PC component',
                      r.recommendation_clarification(expected(None, 1200, 'build')))

    def test_whole_build_followup_remains_a_clarification(self):
        history = [u('I have $1,200 to build a gaming PC. What graphics card should I get?')]
        request = r.resolve_component_request(
            'The $1,200 is for the whole PC. I am aiming for 1440p gaming.',
            history, query_type='FOLLOW_UP')
        self.assertEqual(request, expected('gpu', 1200, 'build'))
        self.assertIn('allocate', r.recommendation_clarification(request))

    def test_short_allowance_answer_after_app_question(self):
        initial = 'My entire PC budget is $1200. Which GPU should I get?'
        question = r.recommendation_clarification(r.extract_component_request(initial))
        request = r.resolve_component_request('$400', [u(initial), a(question)], 'FOLLOW_UP')
        self.assertEqual(request, expected('gpu', 400, 'component'))
        self.assertIsNone(r.recommendation_clarification(request))

    def test_new_total_is_not_mistaken_for_allowance(self):
        initial = 'My entire PC budget is $1200. Which GPU should I get?'
        question = r.recommendation_clarification(r.extract_component_request(initial))
        request = r.resolve_component_request('My entire PC budget is now $1400.', [u(initial), a(question)], 'FOLLOW_UP')
        self.assertEqual(request, expected('gpu', 1400, 'build'))

    def test_component_change_cannot_inherit_pending_gpu_allowance(self):
        initial = 'My entire PC budget is $1200. Which GPU should I get?'
        question = r.recommendation_clarification(r.extract_component_request(initial))
        request = r.resolve_component_request('Actually, I need a CPU instead.', [u(initial), a(question)], 'FOLLOW_UP')
        self.assertEqual(request, expected('cpu'))
        self.assertIn('CPU alone', r.recommendation_clarification(request))

    def test_missing_budget_then_short_answer(self):
        initial = 'Can you recommend a CPU?'
        question = r.recommendation_clarification(r.extract_component_request(initial))
        request = r.resolve_component_request('250 dollars', [u(initial), a(question)], 'FOLLOW_UP')
        self.assertEqual(request, expected('cpu', 250, 'component'))

    def test_assistant_price_does_not_change_scope(self):
        request = r.resolve_component_request('$400', [u('My entire PC budget is $1200. Which GPU?'), a('This GPU costs $300.')], 'FOLLOW_UP')
        self.assertEqual(request, expected('gpu', 400, 'build'))

    def test_view_does_not_generate_models_without_budget(self):
        from . import views
        import json
        with patch.object(views, 'route_query', return_value=('RECOMMENDATION', 'NEW', 'CPU')), patch.object(views.knowledge_base, 'retrieve_recommendation_context') as retrieve, patch.object(views, 'generate_reply') as generate:
            response = views.send_message(SimpleNamespace(method='POST', body=json.dumps({'message': 'Can you recommend a CPU?'}).encode()))
            self.assertIn('CPU alone', json.loads(response.content)['reply'])
            retrieve.assert_not_called()
            generate.assert_not_called()



class WholeBuildRegressionTests(unittest.TestCase):
    initial = 'Recommend a gaming PC build for $1200.'
    followup = 'The whole build, gaming at 1440p.'
    final = ('The $1,200 is for the tower only. Standard-sized case, no peripherals. '
             'Please give me a starting build using the available data, and clearly '
             'identify any missing prices or compatibility information.')

    def test_initial_build_has_no_component_target(self):
        self.assertEqual(r.extract_component_request(self.initial), expected(None, 1200, 'build'))

    def test_exact_three_turn_conversation(self):
        history = [u(self.initial), a('Whole PC or specific components?'),
                   u(self.followup), a('Peripherals? What case size?')]
        self.assertEqual(r.resolve_component_request(self.final, history, 'FOLLOW_UP'),
                         expected(None, 1200, 'build'))

    def test_tower_message_is_safe_even_if_routed_new(self):
        self.assertEqual(r.resolve_component_request(self.final, [], 'NEW'),
                         expected(None, 1200, 'build'))

    def test_build_preferences_do_not_select_a_component(self):
        for message in ('Standard-sized case, no peripherals.', 'A quiet cooler.',
                        '32GB RAM would be nice.'):
            with self.subTest(message=message):
                self.assertEqual(r.resolve_component_request(message, [u(self.initial)], 'FOLLOW_UP'),
                                 expected(None, 1200, 'build'))

    def test_explicit_gpu_switch_uses_new_allowance(self):
        self.assertEqual(r.resolve_component_request(
            "Let's start with the GPU. I can spend up to $400 on it.",
            [u(self.initial), u(self.followup)], 'FOLLOW_UP'), expected('gpu', 400, 'component'))

    def test_explicit_component_switch_does_not_inherit_build_budget(self):
        self.assertEqual(r.resolve_component_request('Recommend a case.',
                         [u(self.initial)], 'FOLLOW_UP'), expected('case'))

    def test_switch_back_to_build_clears_component(self):
        self.assertEqual(r.resolve_component_request('Actually, recommend the whole build for $1200.',
                         [u('My GPU budget is $400.')], 'FOLLOW_UP'), expected(None, 1200, 'build'))

    def test_gpu_request_with_whole_pc_budget_still_asks_allocation(self):
        request = r.extract_component_request(
            'I have $1200 to build a gaming PC. Which GPU should I get?')
        self.assertEqual(request, expected('gpu', 1200, 'build'))
        self.assertIn('allocate', r.recommendation_clarification(request))

    def test_build_turns_use_normal_retrieval_and_generation(self):
        from . import views
        import json
        history = []
        for message in (self.initial, self.followup, self.final):
            with self.subTest(message=message), \
                 patch.object(views, 'route_query', return_value=(
                     'RECOMMENDATION', 'FOLLOW_UP' if history else 'NEW', message)), \
                 patch.object(views.knowledge_base, 'retrieve', return_value=[]) as retrieve, \
                 patch.object(views.knowledge_base, 'retrieve_recommendation_context') as component_retrieve, \
                 patch.object(views, 'generate_reply', return_value={'reply': 'Build guidance'}) as generate, \
                 patch.object(views, 'timed_call', side_effect=lambda request, stage, fn, *args, **kwargs: fn(*args, **kwargs)) as timed:
                response = views.send_message(SimpleNamespace(method='POST', body=json.dumps(
                    {'message': message, 'history': history}).encode()))
                self.assertEqual(json.loads(response.content)['reply'], 'Build guidance')
                retrieve.assert_called_once_with(message, limit=views.RETRIEVAL_LIMIT)
                component_retrieve.assert_not_called()
                generate.assert_called_once()
                self.assertEqual([call.args[1] for call in timed.call_args_list],
                                 ['routing', 'retrieval', 'generation'])
            history.extend([u(message), a('Build guidance')])



class StorageRequestRegressionTests(unittest.TestCase):
    def test_tb_and_ssd_request(self):
        self.assertEqual(r.resolve_storage_requirements('I need a 2TB SSD under $150'),
                         {'minimum_gb': Decimal('2000'), 'require_ssd': True})

    def test_gb_request(self):
        self.assertEqual(r.resolve_storage_requirements('Recommend a 500GB SSD for $80')['minimum_gb'], Decimal('500'))

    def test_capacity_without_ssd(self):
        self.assertEqual(r.resolve_storage_requirements('I need 2TB of storage for $150'),
                         {'minimum_gb': Decimal('2000'), 'require_ssd': False})

    def test_ssd_without_capacity(self):
        self.assertEqual(r.resolve_storage_requirements('Recommend an SSD under $150'),
                         {'minimum_gb': None, 'require_ssd': True})

    def test_budget_followup_preserves_requirements(self):
        self.assertEqual(r.resolve_storage_requirements('Increase my budget to $200.',
            [u('I need a 2TB SSD under $150')], 'FOLLOW_UP'),
            {'minimum_gb': Decimal('2000'), 'require_ssd': True})

    def test_capacity_replacement(self):
        self.assertEqual(r.resolve_storage_requirements('Actually, 1TB is enough.',
            [u('I need a 2TB SSD under $150')], 'HYBRID')['minimum_gb'], Decimal('1000'))

    def test_assistant_capacity_ignored(self):
        self.assertEqual(r.resolve_storage_requirements('What about reliability?',
            [u('I need a 2TB SSD under $150'), a('Consider a 500GB drive.')], 'FOLLOW_UP')['minimum_gb'], Decimal('2000'))

    def test_component_change_clears_requirements(self):
        self.assertEqual(r.resolve_storage_requirements('Actually, recommend a GPU.',
            [u('I need a 2TB SSD under $150')], 'FOLLOW_UP'),
            {'minimum_gb': None, 'require_ssd': False})

    def test_new_request_ignores_history(self):
        self.assertEqual(r.resolve_storage_requirements('Recommend storage for $100.',
            [u('I need a 2TB SSD under $150')], 'NEW'),
            {'minimum_gb': None, 'require_ssd': False})

    def test_owned_drive_is_not_requested_capacity(self):
        self.assertEqual(r.resolve_storage_requirements(
            'I already have a 1TB SSD. Recommend a 2TB SSD under $150.'),
            {'minimum_gb': Decimal('2000'), 'require_ssd': True})

    def test_ram_capacity_is_not_storage_capacity(self):
        self.assertEqual(r.resolve_storage_requirements(
            'I need a 2TB SSD and 32GB RAM.')['minimum_gb'], Decimal('2000'))

    def test_context_does_not_restore_unfiltered_rows_when_no_match(self):
        with patch.object(kb, 'retrieve_component_candidates', return_value=[]) as candidates, \
             patch.object(kb, 'retrieve') as retrieve:
            self.assertEqual(kb.retrieve_recommendation_context(
                'storage', Decimal('150'), '2TB SSD', minimum_gb=Decimal('2000'), require_ssd=True), [])
            candidates.assert_called_once_with('storage', Decimal('150'), 3,
                                               minimum_gb=Decimal('2000'), require_ssd=True)
            retrieve.assert_not_called()

    def test_real_candidate_filter_excludes_small_unknown_and_hdd(self):
        source = SimpleNamespace(pk=5, title='Drives', source_type='web', location='https://example.test')
        lines = [
            'Drive Name: Small 1TB SSD | Disk Rating (higher is better): 50000 | Price (USD): $90',
            'Drive Name: Large 2TB HDD | Disk Rating (higher is better): 40000 | Price (USD): $90',
            'Drive Name: Unknown SSD | Disk Rating (higher is better): 30000 | Price (USD): $90',
            'Drive Name: Expensive 2TB SSD | Disk Rating (higher is better): 25000 | Price (USD): $200',
            'Drive Name: Matching 2TB SSD | Disk Rating (higher is better): 20000 | Price (USD): $140',
        ]
        chunk = SimpleNamespace(pk=1, source_id=5, source=source,
                                content='\n'.join(lines), citation_url=None)
        with patch.object(kb, 'DocumentChunk') as model, patch.object(kb, 'source_link', return_value='link'):
            model.objects.select_related.return_value.filter.return_value.order_by.return_value = [chunk]
            result = kb.retrieve_component_candidates('storage', 150, minimum_gb=2000, require_ssd=True)
            self.assertEqual(len(result), 1)
            self.assertIn('Matching 2TB SSD', result[0]['content'])
            self.assertEqual(result[0]['source_id'], 5)

    def test_view_passes_constraints_and_preserves_timing(self):
        from . import views
        import json
        history = [u('I need a 2TB SSD under $150'), a('Here are some options.')]
        for message, past, kind, budget in [
            ('I need a 2TB SSD under $150', [], 'NEW', Decimal('150')),
            ('Increase my budget to $200.', history, 'FOLLOW_UP', Decimal('200')),
        ]:
            with self.subTest(message=message), \
                 patch.object(views, 'route_query', return_value=('RECOMMENDATION', kind, 'storage')), \
                 patch.object(views.knowledge_base, 'retrieve_recommendation_context', return_value=[{'content': 'matching'}]) as retrieve, \
                 patch.object(views, 'generate_reply', return_value={'reply': 'ok'}), \
                 patch.object(views, 'timed_call', side_effect=lambda request, stage, fn, *args, **kwargs: fn(*args, **kwargs)) as timed:
                views.send_message(SimpleNamespace(method='POST', body=json.dumps({'message': message, 'history': past}).encode()))
                retrieve.assert_called_once_with('storage', budget=budget, query='storage', limit=3,
                                                 minimum_gb=Decimal('2000'), require_ssd=True)
                self.assertEqual([call.args[1] for call in timed.call_args_list], ['routing', 'retrieval', 'generation'])

    def test_view_reports_no_verified_match_without_generation(self):
        from . import views
        import json
        with patch.object(views, 'route_query', return_value=('RECOMMENDATION', 'NEW', 'storage')), \
             patch.object(views.knowledge_base, 'retrieve_recommendation_context', return_value=[]), \
             patch.object(views, 'generate_reply') as generate, \
             patch.object(views, 'timed_call', side_effect=lambda request, stage, fn, *args, **kwargs: fn(*args, **kwargs)):
            response = views.send_message(SimpleNamespace(method='POST', body=json.dumps(
                {'message': 'I need a 2TB SSD under $150'}).encode()))
            self.assertIn('no verified', json.loads(response.content)['reply'])
            generate.assert_not_called()


if __name__ == '__main__':
    unittest.main()