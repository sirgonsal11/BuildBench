"""Quick check of TF-IDF retrieval against the chunks stored in the local database.

Run from the project root:  python scripts/verify_retrieval.py
"""
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

import django  # noqa: E402

django.setup()

from chat import knowledge_base  # noqa: E402
from chat.models import DocumentChunk  # noqa: E402

logging.basicConfig(level=logging.INFO, format='  [log] %(message)s')

QUERIES = [
    'Will DDR5 RAM work with my motherboard?',
    'What power supply wattage do I need for an RTX 4070?',
    'How do I install an M.2 SSD?',
    'CPU cooler compatibility with AM5 socket',
    'PC turns on but no display',
    'zzzqqq xylophone',  # no vocabulary overlap
    '   ',               # whitespace only
    '',
]


def main():
    total = DocumentChunk.objects.count()
    print(f'{total} chunks stored\n')
    failures = []
    for query in QUERIES:
        started = time.perf_counter()
        try:
            results = knowledge_base.retrieve(query)
        except Exception as exc:  # noqa: BLE001
            failures.append(f'{query!r} raised {exc!r}')
            continue
        ms = (time.perf_counter() - started) * 1000
        print(f'Query {query!r}: {len(results)} chunks in {ms:.1f} ms')
        if len(results) > 20:
            failures.append(f'{query!r} returned {len(results)} > 20')
        scores = [r['score'] for r in results]
        if scores != sorted(scores, reverse=True):
            failures.append(f'{query!r} not sorted by score')
        for r in results[:3]:
            snippet = ' '.join(r['content'].split())[:90]
            print(f'   {r["score"]:.3f}  {r["source_title"][:45]}  | {snippet}')
        print()
    if failures:
        print('FAILURES:')
        for failure in failures:
            print(' -', failure)
        sys.exit(1)
    print('All checks passed.')


if __name__ == '__main__':
    main()
