import re
from textwrap import TextWrapper


def clean_text(text: str) -> str:
    """Normalize spacing while preserving line and paragraph breaks."""
    lines = []

    for line in text.splitlines():
        line = " ".join(line.split())
        line = re.sub(r" +([,.;:!?])", r"\1", line)
        lines.append(line)

    cleaned = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", cleaned)

def _find_cut(text: str, start: int, limit: int, min_cut: int) -> int:
    """Best cut in (min_cut, limit]: paragraph, then sentence, then whitespace.

    Returns -1 when the window holds no break (caller hard-splits).
    """
    # Paragraph/sentence breaks must still leave a reasonably full chunk.
    floor = max(min_cut, start + (limit - start) // 2)
    cut = text.rfind("\n\n", floor, limit)
    if cut != -1:
        return cut
    best = -1
    for mark in (". ", "? ", "! ", ".\n", "?\n", "!\n"):
        pos = text.rfind(mark, floor, limit)
        if pos != -1:
            best = max(best, pos + 1)  # keep the punctuation in this chunk
    if best != -1:
        return best
    for pos in range(limit, min_cut, -1):
        if text[pos - 1].isspace() or (pos < len(text) and text[pos].isspace()):
            return pos
    return -1


def split_passages(text: str, size: int = 2000, overlap: int = 250) -> list[str]:
    """Split text into overlapping, boundary-aware passages.

    Prefers paragraph breaks, then sentence endings, then whitespace, and
    hard-splits only a block with no break inside ``size`` characters. The
    window always advances, so the loop terminates.
    """
    if size < 1 or not 0 <= overlap < size:
        raise ValueError("Require size > 0 and 0 <= overlap < size.")

    text = text.strip()
    passages = []
    start = 0
    length = len(text)

    while start < length:
        end = min(start + size, length)
        if end < length:
            cut = _find_cut(text, start, end, start + overlap + 1)
            if cut != -1:
                end = cut
        passage = text[start:end].strip()
        if passage:
            passages.append(passage)
        if end >= length:
            break

        next_start = end - overlap
        # Begin the overlap at a word boundary rather than mid-word.
        while next_start < end and not text[next_start - 1].isspace():
            next_start += 1
        if next_start >= end:
            next_start = end - overlap
        start = max(next_start, start + 1)

    return passages


def prepare_chunks(document: dict[str, str], target_chars: int = 2000) -> list[dict]:
    """Clean and chunk a document while preserving its citation."""
    if target_chars < 1:
        raise ValueError("target_chars must be positive.")

    text = clean_text(document["text"])
    if not text:
        raise ValueError("The document has no text to chunk.")

    passages = split_passages(
        text,
        size=target_chars,
        overlap=min(250, target_chars // 4),
    )

    return [
        {
            "title": document["title"],
            "source_url": document["source_url"],
            "chunk_index": index,
            "text": passage,
        }
        for index, passage in enumerate(passages)
    ]