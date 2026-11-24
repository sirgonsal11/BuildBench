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
            [chunk["chunk_index"] for chunk in chunks], list(range(len(chunks)))
        )
        self.assertEqual(chunks[0]["text"], "Locate the M.2 slot.")
        # Consecutive chunks overlap, so later chunks may repeat earlier words.
        self.assertTrue(chunks[-1]["text"].endswith("position."))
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
                "text": "SSD guide\nInstallation\nLocate the M.2 slot.",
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

    def test_article_main_heading_is_included_in_searchable_text(self):
        html = """
        <article>
            <h1>Installing an SSD</h1>
            <p>Locate the M.2 slot.</p>
        </article>
        """

        doc = parse_article(html, "https://example.com/ssd")

        self.assertEqual(doc["title"], "Installing an SSD")
        self.assertEqual(
            doc["text"].splitlines(),
            ["Installing an SSD", "Locate the M.2 slot."],
        )

    def test_article_without_title_keeps_readable_text(self):
        html = "<article><p>Check the manual for supported RAM slots.</p></article>"
        url = "https://example.com/memory"

        doc = parse_article(html, url)

        self.assertEqual(doc["title"], url)
        self.assertEqual(doc["text"], "Check the manual for supported RAM slots.")
        self.assertEqual(doc["source_url"], url)

    def test_article_preserves_div_text_and_nested_paragraph_in_order(self):
        html = """
        <article>
            <div>
                Open the motherboard manual.
                <p>Find the diagram labeled <strong>DIMM slots</strong>.</p>
                Check which slot to populate first.
            </div>
        </article>
        """

        doc = parse_article(html, "https://example.com/memory")

        self.assertEqual(
            doc["text"].splitlines(),
            [
                "Open the motherboard manual.",
                "Find the diagram labeled DIMM slots.",
                "Check which slot to populate first.",
            ],
        )

    def test_parser_chooses_main_guide_over_earlier_related_article(self):
        html = """
        <body>
            <article>
                <h1>Related guide</h1>
                <p>Compare case fans.</p>
            </article>
            <main>
                <article>
                    <h1>Installing memory</h1>
                    <p>Check the manual for the recommended RAM slots.</p>
                </article>
            </main>
        </body>
        """

        doc = parse_article(html, "https://example.com/memory")

        self.assertEqual(doc["title"], "Installing memory")
        self.assertEqual(
            doc["text"].splitlines(),
            ["Installing memory", "Check the manual for the recommended RAM slots."],
        )

    def test_table_rows_keep_values_with_their_column_headings(self):
        html = """
        <article>
            <h1>Case specifications</h1>
            <table>
                <thead>
                    <tr><th>Model</th><th>GPU clearance</th><th>Drive bays</th></tr>
                </thead>
                <tbody>
                    <tr><th scope="row">Case A</th><td>340 mm</td><td>2</td></tr>
                    <tr><th scope="row">Case B</th><td>280 mm</td><td>4</td></tr>
                </tbody>
            </table>
        </article>
        """

        doc = parse_article(html, "https://example.com/case-specs")

        self.assertEqual(
            doc["text"].splitlines(),
            [
                "Case specifications",
                "Model: Case A | GPU clearance: 340 mm | Drive bays: 2",
                "Model: Case B | GPU clearance: 280 mm | Drive bays: 4",
            ],
        )

    def test_value_chart_keeps_gpu_and_labeled_values_on_one_line(self):
        html = """
        <main>
          <div class="chart">
            <div class="chart_header">
              <div class="chart_subtitle">Available GPUs</div>
            </div>
            <div class="chart_subheader">
              <div>Videocard</div><div>G3D Mark / Price</div>
              <div>G3D Mark</div><div>Price (USD)</div>
            </div>
            <div class="chart_body">
              <ul class="chartlist"><li><a>
                <span class="prdname">Quadro P4000</span>
                <div><span class="index">(30%)</span></div>
                <span class="count">43.8</span>
                <span class="mark-neww">11355</span>
                <span class="price-neww">259.00</span>
              </a></li></ul>
            </div>
          </div>
        </main>
        """
        doc = parse_article(html, "https://example.com/gpu-value")

        self.assertIn(
            "Available GPUs | Videocard: Quadro P4000 | G3D Mark / Price: 43.8"
            " | G3D Mark: 11355 | Price (USD): 259.00 | Chart bar: (30%)",
            doc["text"].splitlines(),
        )

    def test_minified_html_keeps_words_separate_across_elements(self):
        html = (
            "<article><h1>RTX 4070</h1>"
            "<div><span>Price</span><span>$549</span></div>"
            "<p>Find the <span>DIMM slots</span>.</p></article>"
        )

        doc = parse_article(html, "https://example.com/gpu")

        self.assertEqual(
            doc["text"].splitlines(),
            ["RTX 4070", "Price $549", "Find the DIMM slots."],
        )

    def test_definition_list_keeps_each_spec_label_with_its_value(self):
        html = (
            "<article><h1>Ryzen 5 7600</h1>"
            "<dl><dt>Socket</dt><dd>AM5</dd><dt>TDP</dt><dd>65 W</dd></dl></article>"
        )

        doc = parse_article(html, "https://example.com/cpu")

        self.assertEqual(
            doc["text"].splitlines(),
            ["Ryzen 5 7600", "Socket: AM5", "TDP: 65 W"],
        )

    def test_inline_formatting_inside_a_word_is_not_split(self):
        html = "<article><p>Install the M<sub>2</sub> drive in the <b>Wi-Fi</b>6E slot.</p></article>"

        doc = parse_article(html, "https://example.com/ssd")

        self.assertEqual(doc["text"], "Install the M2 drive in the Wi-Fi6E slot.")


WIKIPEDIA_PAGE = """
<html><body><main id="content">
  <header><h1 id="firstHeading">DDR4 SDRAM</h1>
    <div id="p-lang-btn">75 languages Alemannisch Deutsch Español</div></header>
  <div class="vector-page-toolbar">Read Edit View history Tools</div>
  <div id="bodyContent"><div id="siteSub">From Wikipedia, the free encyclopedia</div>
  <div id="mw-content-text"><div class="mw-content-ltr mw-parser-output">
    <div class="shortdescription">Type of computer memory</div>
    <div role="note" class="hatnote">For other uses, see DDR.</div>
    <table class="box-Multiple_issues ambox"><tr><td>This article has multiple issues.</td></tr></table>
    <table class="infobox"><tr><th>Voltage</th><td>1.2 V</td></tr></table>
    <p>DDR4 modules are not compatible with DDR5 slots.<sup class="reference"><a>[1]</a></sup></p>
    <section>
      <div class="mw-heading mw-heading2"><h2>Design</h2><span class="mw-editsection">[edit]</span></div>
      <p>DDR4 runs at 1.2 V.</p>
      <div class="mw-heading mw-heading3"><h3>Notes</h3></div>
      <p>A note that is only a citation.</p>
    </section>
    <section>
      <div class="mw-heading mw-heading2"><h2>Modules</h2></div>
      <p>DDR4 DIMMs have 288 pins.</p>
    </section>
    <section>
      <div class="mw-heading mw-heading2"><h2>See also</h2></div>
      <ul><li>DDR5 SDRAM</li></ul>
    </section>
    <section>
      <div class="mw-heading mw-heading2"><h2>References</h2></div>
      <div class="mw-references-wrap"><ol class="references">
        <li><span class="mw-cite-backlink">↑</span> "JEDEC DDR4". Retrieved 2024-01-01.</li></ol></div>
      <div class="navbox-styles"></div>
      <div role="navigation" class="navbox"><table><tr><th>Computer memory and data storage types</th></tr>
        <tr><td>Volatile RAM DRAM SRAM DDR4 DDR5</td></tr></table></div>
      <table class="nowraplinks"><tr><th class="navbox-title"><div class="navbar">v t e</div>AMD chipsets</th></tr>
        <tr><td>B650 X670</td></tr></table>
    </section>
    <div class="catlinks">Categories: SDRAM</div>
  </div></div></div>
</main></body></html>
"""


class WikipediaCleaningTests(TestCase):
    def setUp(self):
        self.document = parse_article(WIKIPEDIA_PAGE, "https://en.wikipedia.org/wiki/DDR4_SDRAM")
        self.text = self.document["text"]

    def test_article_text_and_infobox_are_kept(self):
        self.assertEqual(self.document["title"], "DDR4 SDRAM")
        for kept in (
            "DDR4 modules are not compatible with DDR5 slots.",
            "Voltage | 1.2 V",
            "Design",
            "DDR4 runs at 1.2 V.",
            "DDR4 DIMMs have 288 pins.",
        ):
            self.assertIn(kept, self.text)

    def test_page_chrome_around_the_article_is_dropped(self):
        for dropped in ("75 languages", "Alemannisch", "View history", "From Wikipedia", "Categories"):
            self.assertNotIn(dropped, self.text)

    def test_citations_notices_and_navigation_boxes_are_dropped(self):
        for dropped in (
            "[1]", "[edit]", "multiple issues", "For other uses", "Type of computer memory",
            "Computer memory and data storage types", "AMD chipsets", "v t e",
        ):
            self.assertNotIn(dropped, self.text)

    def test_reference_and_link_sections_are_dropped_but_later_sections_kept(self):
        for dropped in ("References", "JEDEC DDR4", "Retrieved", "↑", "See also", "DDR5 SDRAM", "Notes", "only a citation"):
            self.assertNotIn(dropped, self.text)
        # A skipped subsection ends at the next section of the same or higher level.
        self.assertIn("DDR4 DIMMs have 288 pins.", self.text)

    def test_non_wiki_pages_are_parsed_as_before(self):
        page = '<html><body><main><article><h1>Guide</h1><p class="navbox">Kept text.</p></article></main></body></html>'
        self.assertIn("Kept text.", parse_article(page, "https://example.com")["text"])
