"""Stable service boundary for knowledge-base consumers.

Views and future user stories should call this module instead of querying
knowledge-base models directly. The storage and retrieval implementation can
then be replaced without changing those callers.
"""

import re
from html.parser import HTMLParser
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from django.db import transaction
from django.utils import timezone

from .models import DocumentChunk, KnowledgeBaseState, KnowledgeSource

FETCH_TIMEOUT_SECONDS = 15
MAX_DOCUMENT_BYTES = 2_000_000
CHUNK_SIZE = 1_000
CHUNK_OVERLAP = 150


class KnowledgeBaseError(Exception):
    """A recoverable failure while rebuilding the knowledge base."""


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self._ignored_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style', 'noscript'}:
            self._ignored_depth += 1

    def handle_endtag(self, tag):
        if tag in {'script', 'style', 'noscript'} and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data):
        if not self._ignored_depth:
            text = ' '.join(data.split())
            if text:
                self.parts.append(text)

    def text(self):
        return '\n'.join(self.parts)


def _serialize_source(source):
    return {
        'id': source.pk,
        'title': source.title,
        'source_type': source.source_type,
        'location': source.location,
        'configuration': source.configuration,
        'enabled': source.enabled,
        'created_at': source.created_at,
        'updated_at': source.updated_at,
    }


def list_sources():
    """Return storage-agnostic source records in a predictable order."""
    return [_serialize_source(source) for source in KnowledgeSource.objects.all()]


def add_source(
    *,
    title,
    source_type,
    location,
    configuration=None,
    enabled=True,
):
    source = KnowledgeSource(
        title=title,
        source_type=source_type,
        location=location,
        configuration=configuration or {},
        enabled=enabled,
    )
    source.full_clean()
    source.save()
    return _serialize_source(source)


def update_source(source_id, **changes):
    allowed = {'title', 'source_type', 'location', 'configuration', 'enabled'}
    unexpected = set(changes) - allowed
    if unexpected:
        raise ValueError(f'Unsupported fields: {", ".join(sorted(unexpected))}')
    source = KnowledgeSource.objects.get(pk=source_id)
    for field, value in changes.items():
        setattr(source, field, value)
    source.full_clean()
    source.save(update_fields=[*changes, 'updated_at'])
    return _serialize_source(source)


def remove_source(source_id):
    deleted, _ = KnowledgeSource.objects.filter(pk=source_id).delete()
    return bool(deleted)


def fetch_source_text(url):
    """Download a bounded HTTP(S) document and return readable plain text."""
    if urlparse(url).scheme not in {'http', 'https'}:
        raise KnowledgeBaseError('Only HTTP and HTTPS sources are supported.')

    request = Request(url, headers={'User-Agent': 'Buildbench-KnowledgeLoader/1.0'})
    with urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        raw = response.read(MAX_DOCUMENT_BYTES + 1)
        if len(raw) > MAX_DOCUMENT_BYTES:
            raise KnowledgeBaseError('The source is larger than the 2 MB limit.')
        charset = response.headers.get_content_charset() or 'utf-8'

    parser = _TextExtractor()
    parser.feed(raw.decode(charset, errors='replace'))
    text = parser.text().strip()
    if not text:
        raise KnowledgeBaseError('The source did not contain readable text.')
    return text


def load_web_source(source):
    """Load a source record whose location is an HTTP(S) URL."""
    return fetch_source_text(source['location'])


# Story 6 can add providers here without changing reload, storage, or callers.
SOURCE_LOADERS = {
    'web': load_web_source,
}


def preprocess_text(text):
    """Default Story 7 extension point for cleaning text before chunking."""
    return re.sub(r'\s+', ' ', text).strip()


def chunk_text(text, size=CHUNK_SIZE, overlap=CHUNK_OVERLAP):
    """Split text into overlapping chunks while preferring word boundaries."""
    normalized = text.strip()
    if not normalized:
        return []

    chunks = []
    start = 0
    while start < len(normalized):
        end = min(start + size, len(normalized))
        if end < len(normalized):
            boundary = normalized.rfind(' ', start, end)
            if boundary > start:
                end = boundary
        chunks.append(normalized[start:end].strip())
        if end == len(normalized):
            break
        start = max(end - overlap, start + 1)
    return chunks


def _state():
    state, _ = KnowledgeBaseState.objects.get_or_create(pk=1)
    return state


def get_knowledge_base_status():
    state = _state()
    return {
        'status': state.status,
        'generation': state.generation,
        'source_count': KnowledgeSource.objects.filter(enabled=True).count(),
        'chunk_count': DocumentChunk.objects.count(),
        'last_reload_started_at': state.last_reload_started_at,
        'last_reloaded_at': state.last_reloaded_at,
        'error': state.error or None,
    }


def clear_knowledge_base():
    """Remove indexed content without deleting the configured dataset."""
    with transaction.atomic():
        DocumentChunk.objects.all().delete()
        state = _state()
        state.status = KnowledgeBaseState.Status.EMPTY
        state.generation += 1
        state.last_reloaded_at = None
        state.error = ''
        state.save()
    return get_knowledge_base_status()


def reload_knowledge_base(*, loaders=None, preprocessor=preprocess_text):
    """Atomically replace indexed content from all enabled sources.

    Existing chunks remain available if downloading or parsing any source fails.
    Loader and preprocessing registries are injectable for tests and future
    ingestion methods.
    """
    loaders = SOURCE_LOADERS if loaders is None else loaders
    sources = list(KnowledgeSource.objects.filter(enabled=True))
    state = _state()
    state.status = KnowledgeBaseState.Status.LOADING
    state.last_reload_started_at = timezone.now()
    state.error = ''
    state.save(update_fields=['status', 'last_reload_started_at', 'error'])

    try:
        prepared = []
        for source in sources:
            source_record = _serialize_source(source)
            loader = loaders.get(source.source_type)
            if loader is None:
                raise KnowledgeBaseError(
                    f'No loader is registered for source type "{source.source_type}".'
                )
            chunks = chunk_text(preprocessor(loader(source_record)))
            if not chunks:
                raise KnowledgeBaseError(f'{source.title} produced no searchable text.')
            prepared.extend(
                DocumentChunk(source=source, position=index, content=content)
                for index, content in enumerate(chunks)
            )

        with transaction.atomic():
            DocumentChunk.objects.all().delete()
            DocumentChunk.objects.bulk_create(prepared)
            state = _state()
            state.status = (
                KnowledgeBaseState.Status.READY
                if prepared
                else KnowledgeBaseState.Status.EMPTY
            )
            state.generation += 1
            state.last_reloaded_at = timezone.now()
            state.error = ''
            state.save()
    except Exception as exc:
        state = _state()
        state.status = KnowledgeBaseState.Status.ERROR
        state.error = str(exc)[:2000]
        state.save(update_fields=['status', 'error'])
        raise KnowledgeBaseError(str(exc)) from exc

    return get_knowledge_base_status()


def retrieve(query, limit=5):
    """Return a storage-agnostic retrieval result for future chat stories."""
    limit = max(1, min(int(limit), 20))
    terms = {term.lower() for term in re.findall(r'[\w-]{2,}', query)}
    if not terms:
        return []

    matches = []
    chunks = DocumentChunk.objects.select_related('source').all()
    for chunk in chunks:
        content_lower = chunk.content.lower()
        score = sum(content_lower.count(term) for term in terms)
        if score:
            matches.append((score, chunk))
    matches.sort(key=lambda item: (-item[0], item[1].pk))

    return [
        {
            'chunk_id': chunk.pk,
            'source_id': chunk.source_id,
            'content': chunk.content,
            'source_title': chunk.source.title,
            'source_type': chunk.source.source_type,
            'source_reference': chunk.source.location,
            'source_url': (
                chunk.source.location
                if chunk.source.source_type == 'web'
                else None
            ),
            'score': score,
        }
        for score, chunk in matches[:limit]
    ]
