"""Offline tests: python -m unittest chat.test_recommendations"""
import unittest
from decimal import Decimal
from chat import recommendations as r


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


if __name__ == '__main__':
    unittest.main()
