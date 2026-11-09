from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import requests
from pypdf import PdfWriter

from ingestion.preprocessing import clean_text, prepare_chunks
from ingestion.readers import parse_article, read_article, read_pdf, read_text_file


class PreprocessingTests(TestCase):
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

    def test_clean_text_preserves_heading_and_hardware_terms(self):
        text = "Storage options\n\n\n  Check  the M.2 slot , then install the SSD."

        self.assertEqual(
            clean_text(text),
            "Storage options\n\nCheck the M.2 slot, then install the SSD.",
        )

    def test_multiple_chunks_keep_source_citation_and_order(self):
        document = {
            "title": "Assembly guide",
            "source_url": "https://example.com/guide#page=2",
            "text": "Locate the M.2 slot.\nCheck the standoff position.",
        }

        chunks = prepare_chunks(document, target_chars=30)

        self.assertEqual(
            [(chunk["chunk_index"], chunk["text"]) for chunk in chunks],
            [(0, "Locate the M.2 slot."), (1, "Check the standoff position.")],
        )
        for chunk in chunks:
            self.assertEqual(chunk["title"], document["title"])
            self.assertEqual(chunk["source_url"], document["source_url"])

    def test_long_paragraph_preserves_every_word_across_chunks(self):
        words = [f"part{i:02d}" for i in range(40)]
        document = {
            "title": "Parts list",
            "source_url": "https://example.com/parts",
            "text": " ".join(words),
        }

        chunks = prepare_chunks(document, target_chars=35)

        self.assertGreater(len(chunks), 1)
        recovered_words = []
        for chunk in chunks:
            self.assertLessEqual(len(chunk["text"]), 35)
            recovered_words.extend(chunk["text"].split())

        # Overlap can repeat words. Their first appearances must stay in order.
        self.assertEqual(list(dict.fromkeys(recovered_words)), words)

    def test_prepare_chunks_rejects_empty_text_and_invalid_target(self):
        document = {
            "title": "Guide",
            "source_url": "https://example.com/guide",
            "text": "Install the SSD.",
        }

        with self.assertRaisesRegex(ValueError, "no text"):
            prepare_chunks({**document, "text": " \n\t "})

        for target in (0, -1):
            with self.subTest(target=target):
                with self.assertRaisesRegex(ValueError, "positive"):
                    prepare_chunks(document, target_chars=target)


class ReaderTests(TestCase):
    def test_text_file_preserves_article_text_and_citation(self):
        text = "Installing an SSD\nLocate the M.2 slot."
        url = "https://example.com/ssd"

        with TemporaryDirectory() as directory:
            path = Path(directory) / "guide.txt"
            path.write_text(text, encoding="utf-8-sig")
            document = read_text_file(path, "SSD guide", url)

        self.assertEqual(
            document,
            {"title": "SSD guide", "source_url": url, "text": text},
        )

    def test_blank_text_file_is_rejected(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "empty.txt"
            path.write_text(" \n\t ", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "no text"):
                read_text_file(path, "Empty guide", "https://example.com/guide")

    def test_article_parser_keeps_instructions_and_removes_navigation(self):
        html = """
            <article>
                <nav><p>Shop all products</p></nav>
                <h1>SSD guide</h1>
                <h2>Installation</h2>
                <p>Locate the M.2 slot.</p>
            </article>
        """
        url = "https://example.com/ssd"

        self.assertEqual(
            parse_article(html, url),
            {
                "title": "SSD guide",
                "source_url": url,
                "text": "Installation\nLocate the M.2 slot.",
            },
        )

    def test_web_reader_rejects_a_403_response(self):
        url = "https://example.com/guide"
        response = requests.Response()
        response.status_code = 403
        response.url = url

        with patch("ingestion.readers.requests.get", return_value=response):
            with self.assertRaises(requests.HTTPError) as caught:
                read_article(url)

        self.assertEqual(caught.exception.response.status_code, 403)

    def test_pdf_reader_preserves_original_page_number(self):
        path = Path(__file__).parent / "fixtures" / "memory-guide.pdf"
        url = "https://example.com/memory-guide.pdf"

        with path.open("rb") as file:
            pages = read_pdf(file, "Memory guide", url)

        instruction = "Install the first memory module in DIMMA2."
        matches = [
            page for page in pages
            if instruction in " ".join(page["text"].split())
        ]

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["source_url"], f"{url}#page=2")
        self.assertEqual(matches[0]["title"], "Memory guide (PDF page 2)")

    def test_pdf_with_no_extractable_text_is_rejected(self):
        file = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.write(file)
        file.seek(0)

        with self.assertRaisesRegex(ValueError, "no extractable text"):
            read_pdf(file, "Blank manual", "https://example.com/manual.pdf")