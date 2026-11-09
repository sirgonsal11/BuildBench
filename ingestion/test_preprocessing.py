from unittest import TestCase

from ingestion.preprocessing import prepare_chunks


class PrepareChunksTests(TestCase):
    def test_single_passage_returns_one_chunk_with_its_citation(self):
        document = {
            "title": "SSD guide",
            "source_url": "https://example.com/ssd",
            "text": "Locate the M.2 slot.",
        }

        self.assertEqual(
            prepare_chunks(document),
            [{**document, "chunk_index": 0}],
        )