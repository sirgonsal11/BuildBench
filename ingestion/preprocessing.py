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

def split_passages(text: str, size: int = 1000, overlap: int = 150) -> list[str]:
    """Split cleaned text at line boundaries and wrap oversized lines."""
    if size < 1 or not 0 <= overlap < size:
        raise ValueError("Require size > 0 and 0 <= overlap < size.")

    passages = []
    current = ""
    wrapper = TextWrapper(width=size, break_on_hyphens=False)

    for line in text.splitlines(keepends=True):
        if len(line.rstrip("\r\n")) > size:
            if current.strip():
                passages.append(current.strip())
            current = ""

            # A single paragraph may be longer than an entire passage.
            remainder = line.rstrip("\r\n")
            while len(remainder) > size:
                part = wrapper.wrap(remainder[:size + 1])[0]
                passages.append(part)
                advance = len(part)
                if overlap:
                    boundary = part.find(" ", max(1, len(part) - overlap))
                    if boundary >= 0:
                        advance = boundary + 1
                remainder = remainder[advance:].lstrip()
            current = remainder + "\n"
            continue

        if current.strip() and len(current) + len(line.rstrip("\r\n")) > size:
            passage = current.strip()
            passages.append(passage)
            previous_line = passage.splitlines()[-1] + "\n"
            current = previous_line if len(previous_line) + len(line.rstrip("\r\n")) <= size else ""

        current += line

    if current.strip():
        passages.append(current.strip())

    return passages

def prepare_chunks(document: dict[str, str], target_chars: int = 1000) -> list[dict]:
    """Group cleaned lines into passages and keep each passage's citation."""
    if target_chars < 1:
        raise ValueError("target_chars must be positive.")

    text = clean_text(document["text"])
    if not text:
        raise ValueError("The document has no text to chunk.")

    passages = split_passages(text, size=target_chars, overlap=min(150, target_chars - 1))
    current = ""

    for line in text.splitlines(keepends=True):
        if current.strip() and len(current) + len(line) > target_chars:
            passage = current.strip()
            passages.append(passage)

            previous_line = passage.splitlines()[-1] + "\n"
            if len(previous_line) + len(line) <= target_chars:
                current = previous_line
            else:
                current = ""

        current += line

    if current.strip():
        passages.append(current.strip())

    return [
        {
            "title": document["title"],
            "source_url": document["source_url"],
            "chunk_index": index,
            "text": passage,
        }
        for index, passage in enumerate(passages)
        if passage
    ]