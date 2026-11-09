"""Stable service boundary for knowledge-base consumers.

Views and future user stories should call this module instead of querying
knowledge-base models directly. The storage and retrieval implementation can
then be replaced without changing those callers.
"""

import re
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from django.db import transaction
from django.utils import timezone

from .models import DocumentChunk, KnowledgeBaseState, KnowledgeSource
from ingestion.readers import parse_article
from ingestion.preprocessing import clean_text, split_passages
from django.core.files.storage import default_storage
from ingestion import readers

FETCH_TIMEOUT_SECONDS = 15
MAX_DOCUMENT_BYTES = 2_000_000
CHUNK_SIZE = 1_000
CHUNK_OVERLAP = 150


class KnowledgeBaseError(Exception):
    """A recoverable failure while rebuilding the knowledge base."""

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

    html = raw.decode(charset, errors="replace")
    document = parse_article(html, url)
    return document["text"]


def load_web_source(source):
    """Load a source record whose location is an HTTP(S) URL."""
    return fetch_source_text(source['location'])

def load_pdf_source(source):
    file_name = source["uploaded_file_name"]
    if not file_name:
        raise KnowledgeBaseError(f'{source["title"]} has no uploaded PDF.')

    citation_url = source["location"]
    if not urlparse(citation_url).path.lower().endswith(".pdf"):
        citation_url = default_storage.url(file_name)

    with default_storage.open(file_name, "rb") as file:
        return readers.read_pdf(file, source["title"], citation_url)

# Story 6 can add providers here without changing reload, storage, or callers.
SOURCE_LOADERS = {
    "web": load_web_source,
    "pdf": load_pdf_source,
}


def preprocess_text(text):
    """Clean source text while preserving headings and paragraph breaks."""
    return clean_text(text)


def chunk_text(text, size=CHUNK_SIZE, overlap=CHUNK_OVERLAP):
    """Split preprocessed source text into searchable passages."""
    return split_passages(text, size=size, overlap=overlap)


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
            source_record["uploaded_file_name"] = source.uploaded_file.name
            loader = loaders.get(source.source_type)
            if loader is None:
                raise KnowledgeBaseError(
                    f'No loader is registered for source type "{source.source_type}".'
                )
            loaded = loader(source_record)
            if isinstance(loaded, str):
                documents = [{"text": loaded, "source_url": ""}]
            else:
                documents = loaded

            position = 0
            for document in documents:
                passages = chunk_text(preprocessor(document["text"]))
                for passage in passages:
                    prepared.append(
                        DocumentChunk(
                            source=source,
                            position=position,
                            content=passage,
                            citation_url=document["source_url"],
                        )
                    )
                    position += 1

            if position == 0:
                raise KnowledgeBaseError(f"{source.title} produced no searchable text.")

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
            'source_url': chunk.citation_url or (
                chunk.source.location if chunk.source.source_type == 'web' else None
            ),
            'score': score,
        }
        for score, chunk in matches[:limit]
    ]
