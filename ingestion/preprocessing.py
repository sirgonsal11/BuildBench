import re


def clean_text(text: str) -> str:
    """Normalize spacing while preserving line and paragraph breaks."""
    lines = []

    for line in text.splitlines():
        line = " ".join(line.split())
        line = re.sub(r" +([,.;:!?])", r"\1", line)
        lines.append(line)

    cleaned = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", cleaned)

def prepare_chunks(document: dict[str, str], target_chars: int = 1000) -> list[dict]:
    """Group cleaned lines into passages and keep each passage's citation."""
    if target_chars < 1:
        raise ValueError("target_chars must be positive.")

    text = clean_text(document["text"])
    if not text:
        raise ValueError("The document has no text to chunk.")

    passages = []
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