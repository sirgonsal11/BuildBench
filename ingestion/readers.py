import re
from pathlib import Path
import requests
from bs4 import BeautifulSoup, Comment, NavigableString

from typing import BinaryIO
from urllib.parse import urldefrag

from pypdf import PdfReader
from pypdf.errors import PdfReadError

def read_text_file(path: str | Path, title: str, source_url: str) -> dict[str, str]:
    """Read a UTF-8 article and retain the information needed to cite it."""
    title = title.strip()
    source_url = source_url.strip()

    if not title or not source_url:
        raise ValueError("Provide the article title and original URL.")

    text = Path(path).read_text(encoding="utf-8-sig")
    if not text.strip():
        raise ValueError("The article file contains no text.")

    return {
        "title": title,
        "source_url": source_url,
        "text": text,
    }

def read_article(url: str) -> dict[str, str]:
    """Fetch a web page and pass its HTML to the article parser."""
    response = requests.get(url, timeout=15)
    response.raise_for_status()
    return parse_article(response.content, response.url)

def _table_lines(table) -> list[str]:
    """Extract table rows, labeling values when columns have a simple header."""
    rows = []
    for row in table.find_all("tr"):
        if row.find_parent("table") is table:
            cells = row.find_all(["th", "td"], recursive=False)
            if cells:
                rows.append(cells)

    if not rows:
        return []

    first_row = rows[0]
    has_column_headers = all(
        cell.name == "th" and cell.get("scope") not in ("row", "rowgroup")
        for cell in first_row
    )
    has_merged_cells = any(
        cell.get("rowspan", "1") != "1" or cell.get("colspan", "1") != "1"
        for row in rows
        for cell in row
    )

    headers = []
    if has_column_headers and not has_merged_cells:
        headers = [cell.get_text(" ", strip=True) for cell in first_row]
        rows = rows[1:]

    lines = []
    caption = table.find("caption", recursive=False)
    if caption:
        caption_text = caption.get_text(" ", strip=True)
        if caption_text:
            lines.append(caption_text)

    for row in rows:
        fields = []
        for index, cell in enumerate(row):
            value = cell.get_text(" ", strip=True)
            if not value:
                continue
            if len(row) == len(headers) and headers[index]:
                fields.append(f"{headers[index]}: {value}")
            else:
                fields.append(value)

        if fields:
            lines.append(" | ".join(fields))

    return lines

def _label_chart_rows(article):
    """Keep each PassMark value-chart entry together with its column labels."""
    for chart in article.select("div.chart"):
        headers = [
            cell.get_text(" ", strip=True)
            for cell in chart.select(":scope > .chart_subheader > div")
        ]
        if len(headers) != 4 or not all(headers):
            continue

        subtitle = chart.select_one(":scope > .chart_header > .chart_subtitle")
        chart_name = subtitle.get_text(" ", strip=True) if subtitle else ""

        for row in chart.select(":scope > .chart_body > ul.chartlist > li"):
            fields = []
            for label, selector in zip(
                headers, (".prdname", ".count", ".mark-neww", ".price-neww")
            ):
                cell = row.select_one(selector)
                if cell is None:
                    break
                fields.append(f"{label}: {cell.get_text(' ', strip=True)}")

            if len(fields) != len(headers):
                continue

            bar = row.select_one(".index")
            if bar:
                fields.append(f"Chart bar: {bar.get_text(' ', strip=True)}")

            if chart_name:
                fields.insert(0, chart_name)

            row.clear()
            row.append(" | ".join(fields))

# Wiki page furniture that is not article text: citation markers, reference
# lists, navigation boxes ("Computer memory and data storage types"), cleanup
# notices, edit links and portal/sister-project boxes. They repeat topic words
# so often that keyword retrieval ranked them above real answers.
MEDIAWIKI_JUNK = ", ".join((
    "style", "sup.reference", ".mw-editsection", ".mw-cite-backlink",
    ".mw-references-wrap", "ol.references", ".reflist", ".refbegin",
    ".navbox", ".navbox-styles", ".vertical-navbox", ".navbar", "[role=navigation]",
    ".ambox", ".metadata", ".hatnote", ".shortdescription", ".noprint",
    ".portalbox", ".sistersitebox", ".side-box", ".authority-control",
    ".catlinks", ".printfooter", ".mw-empty-elt",
))
# Trailing sections that hold only links and citations.
MEDIAWIKI_SKIPPED_SECTIONS = {
    "references", "notes", "footnotes", "citations", "sources", "bibliography",
    "external links", "see also", "further reading", "notes and references",
}


def _mediawiki_body(soup):
    """Return the cleaned article body of a MediaWiki (e.g. Wikipedia) page, or None.

    Only the parsed article is kept, which also drops the page chrome around
    it: the "75 languages" menu, page tools and category links.
    """
    body = soup.select_one("#mw-content-text > .mw-parser-output")
    if body is None:
        return None

    # Some navigation boxes only mark their title cell, not the table itself.
    for title in body.select("th.navbox-title"):
        table = title.find_parent("table")
        if table is not None:
            table.decompose()
    for element in body.select(MEDIAWIKI_JUNK):
        element.decompose()

    for heading in body.find_all(["h2", "h3", "h4"]):
        if heading.get_text(" ", strip=True).lower() not in MEDIAWIKI_SKIPPED_SECTIONS:
            continue
        # Current markup wraps headings: <div class="mw-heading mw-heading2"><h2>.
        wrapper = heading.parent if "mw-heading" in (heading.parent.get("class") or []) else heading
        level = int(heading.name[1])
        sibling = wrapper.find_next_sibling()
        while sibling is not None and not _starts_section_at_or_above(sibling, level):
            following = sibling.find_next_sibling()
            sibling.decompose()
            sibling = following
        wrapper.decompose()
    return body


def _starts_section_at_or_above(element, level):
    """True if ``element`` is a heading (or heading wrapper) of ``level`` or higher."""
    heading = element if re.fullmatch(r"h[1-6]", element.name or "") else None
    if heading is None and "mw-heading" in (element.get("class") or []):
        heading = element.find(re.compile(r"^h[1-6]$"))
    return heading is not None and int(heading.name[1]) <= level


def parse_article(html: bytes | str, source_url: str) -> dict[str, str]:
    """Extract a title and readable text from article HTML."""
    soup = BeautifulSoup(html, "html.parser")

    for element in soup.select("nav, aside, footer, script, style"):
        element.decompose()

    main = soup.find("main")
    scope = main or soup.body or soup
    candidates = scope.find_all("article")
    wiki_body = _mediawiki_body(soup)

    if wiki_body is not None:
        article = wiki_body
    elif candidates:
        article = max(
            candidates,
            key=lambda candidate: (
                candidate.find("h1") is not None,
                len(candidate.get_text(" ", strip=True)),
            ),
        )
    else:
        article = main or soup.body
        if article is None:
            raise ValueError("Could not find an article, main, or body section.")

    heading = article.find("h1") or soup.find("h1") or soup.title
    title = heading.get_text(" ", strip=True) if heading else ""
    if not title:
        title = source_url

    block_tags = {
        "article", "main", "section", "div", "p", "li", "ul", "ol",
        "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "header",
        "figure", "figcaption", "details", "summary", "dl", "pre", "address",
    }
    # Formatting that can sit inside a word ("M<sub>2</sub>", "<b>Wi-Fi</b>6E"),
    # so the page's own whitespace decides where words break. Every other
    # element boundary is treated as a word break: production HTML is often
    # minified, and "<span>Price</span><span>$549</span>" must not become
    # "Price$549".
    inline_tags = {
        "a", "abbr", "b", "bdi", "bdo", "cite", "code", "data", "dfn", "em",
        "font", "i", "kbd", "mark", "q", "s", "samp", "small", "strong", "sub",
        "sup", "time", "u", "var", "wbr",
    }
    lines = []
    parts = []

    def finish_line():
        line = " ".join("".join(parts).split())
        # Word breaks added before punctuation ("<span>slots</span>.") are not real.
        line = re.sub(r" +([,.;:!?])", r"\1", line)
        if line:
            lines.append(line)
        parts.clear()

    def visit(node):
        if isinstance(node, Comment):
            return

        if isinstance(node, NavigableString):
            parts.append(str(node))
            return

        if node.name == "br":
            finish_line()
            return

        if node.name == "table":
            finish_line()
            lines.extend(_table_lines(node))
            return

        if node.name == "dt":
            # Keep each spec label with its value: "Socket: AM5".
            finish_line()
            for child in node.children:
                visit(child)
            parts.append(": ")
            return

        if node.name == "dd":
            parts.append(" ")
            for child in node.children:
                visit(child)
            finish_line()
            return

        is_block = node.name in block_tags
        separates_words = not is_block and node.name not in inline_tags
        if is_block:
            finish_line()
        elif separates_words:
            parts.append(" ")

        for child in node.children:
            visit(child)

        if is_block:
            finish_line()
        elif separates_words:
            parts.append(" ")

    _label_chart_rows(article)
    visit(article)
    finish_line()

    if not lines:
        raise ValueError("The article contains no readable text.")

    return {"title": title, "source_url": source_url, "text": "\n".join(lines)}

def read_pdf(file: BinaryIO, title: str, source_url: str) -> list[dict[str, str]]:
    """Extract one document per readable page, preserving its citation."""
    title = title.strip()
    source_url = source_url.strip()
    if not title or not source_url:
        raise ValueError("Provide the PDF title and original URL.")

    base_url = urldefrag(source_url).url
    documents = []

    try:
        reader = PdfReader(file)
        if reader.is_encrypted:
            raise ValueError("Please provide an unencrypted PDF.")

        for page_number, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if text:
                documents.append({
                    "title": f"{title} (PDF page {page_number})",
                    "source_url": f"{base_url}#page={page_number}",
                    "text": text,
                })
    except PdfReadError as error:
        raise ValueError("The file could not be read as a PDF.") from error

    if not documents:
        raise ValueError("The PDF contains no extractable text.")

    return documents