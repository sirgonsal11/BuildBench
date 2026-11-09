from pathlib import Path
import requests
from bs4 import BeautifulSoup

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


def parse_article(html: bytes | str, source_url: str) -> dict[str, str]:
    """Extract a title and readable text from article HTML."""
    soup = BeautifulSoup(html, "html.parser")

    article = soup.find("article") or soup.find("main") or soup.body
    if article is None:
        raise ValueError("Could not find an article, main, or body section.")

    for element in article.select("nav, aside, footer, script, style"):
        element.decompose()

    heading = article.find("h1") or soup.find("h1") or soup.title
    title = heading.get_text(" ", strip=True) if heading else ""
    if not title:
        raise ValueError("The page has no article title.")

    lines = []
    for block in article.find_all(["h2", "h3", "h4", "p", "li"]):
        if block.find_parent(["p", "li"]) is not None:
            continue
        line = block.get_text(" ", strip=True)
        if line:
            lines.append(line)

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