"""Live check of the query classifier/rewriter (calls Gemini with your .env key).

Run from the project root:  python scripts/verify_query_rewrite.py
"""
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

import django  # noqa: E402

django.setup()

from chat import knowledge_base  # noqa: E402
from chat.services import HISTORY_WINDOW, route_query, window_history  # noqa: E402

logging.basicConfig(level=logging.INFO, format='  [log] %(message)s')

RAM_TURN = [
    {'role': 'user', 'content': 'Will DDR5 RAM work with my AM5 motherboard?'},
    {'role': 'assistant', 'content': 'Yes. AM5 motherboards only support DDR5 memory [1]; DDR4 is not compatible.'},
]

CASES = [
    # (expected category, expected type, history, message)
    ('FACTUAL', 'NEW', [], 'Which CPU socket do Ryzen 7000 processors use?'),
    ('EXPLANATION', 'FOLLOW_UP', RAM_TURN, 'Can you clarify that?'),
    ('CREATIVE', 'NEW', [], 'Give me some ideas for a white, quiet gaming build'),
    ('DEFAULT', 'NEW', [], 'hello'),
    ('?', 'NEW', RAM_TURN, 'How do I apply thermal paste to a CPU?'),
    ('?', 'HYBRID', RAM_TURN, 'What about for an Intel board?'),
]


def main():
    ok = True
    for exp_cat, exp_kind, history, message in CASES:
        category, kind, query = route_query(message, history)
        print(f'\n"{message}"')
        print(f'  expected={exp_cat}/{exp_kind} got={category}/{kind}')
        print(f'  search query: {query!r}')
        if exp_cat != '?' and category != exp_cat:
            ok = False
        if kind != exp_kind:
            ok = False
        if kind == 'NEW' and query != message:
            ok = False
            print('  !! NEW query was altered')
        history = [
        {'role': 'user' if i % 2 == 0 else 'assistant', 'content': f'm{i}'} for i in range(12)
    ]
    n = len(window_history(history))
    print(f'\nhistory window: {n} of {len(history)} messages (max {HISTORY_WINDOW})')
    ok = ok and n <= HISTORY_WINDOW
    print('\nALL OK' if ok else '\nSOME CHECKS DIFFERED (see above)')


if __name__ == '__main__':
    main()
