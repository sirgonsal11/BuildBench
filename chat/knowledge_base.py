"""Stable service boundary for knowledge-base consumers.

Views and future user stories should call this module instead of querying
knowledge-base models directly. The storage and retrieval implementation can
then be replaced without changing those callers.
"""

import re
import time
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from datetime import timedelta
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import DocumentChunk, KnowledgeBaseState, KnowledgeSource
from ingestion.readers import parse_article
from ingestion.preprocessing import clean_text, split_passages
from django.core.files.storage import default_storage
from ingestion import readers

FETCH_TIMEOUT_SECONDS = 10
MAX_PARALLEL_FETCHES = 8
MAX_DOCUMENT_BYTES = 2_000_000
CHUNK_SIZE = 1_000
CHUNK_OVERLAP = 150
DEFAULT_RELOAD_BUDGET_SECONDS = 25
# A reload still marked "loading" this long after its budget ran out was
# killed (e.g. by a serverless timeout) and will never finish on its own.
STALE_RELOAD_GRACE = timedelta(seconds=60)
STALE_RELOAD_MESSAGE = (
    'The previous reload did not finish (it timed out or was interrupted). '
    'The previously indexed content is unchanged.'
)


class KnowledgeBaseError(Exception):
    """A recoverable failure while rebuilding the knowledge base."""

class HumanVerificationRequired(KnowledgeBaseError):
    """The website redirected the loader to a human-verification page."""


class ReloadInProgressError(KnowledgeBaseError):
    """Another reload is currently running."""


def _reload_budget_seconds():
    return getattr(
        settings,
        'KNOWLEDGE_BASE_RELOAD_BUDGET_SECONDS',
        DEFAULT_RELOAD_BUDGET_SECONDS,
    )


def _is_stale_reload(state, now=None):
    if state.status != KnowledgeBaseState.Status.LOADING:
        return False
    if state.last_reload_started_at is None:
        return True
    now = now or timezone.now()
    deadline = (
        state.last_reload_started_at
        + timedelta(seconds=_reload_budget_seconds())
        + STALE_RELOAD_GRACE
    )
    return now > deadline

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
        final_url = urlparse(response.geturl())
        host = final_url.hostname or ""
        if (
            (host == "userbenchmark.com" or host.endswith(".userbenchmark.com"))
            and final_url.path.rstrip("/") == "/page/captcha"
        ):
            raise HumanVerificationRequired(
                "This website requires human verification before Buildbench "
                "can read it. Use a different source or upload a PDF instead."
            )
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
        # Cite a stable app URL rather than default_storage.url(): bucket URLs
        # are signed and expire, and local /media/ is only served in DEBUG.
        citation_url = reverse("chat:knowledge_source_file", args=[source["id"]])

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
    status, error = state.status, state.error
    if _is_stale_reload(state):
        # The process running that reload is gone; don't report it as active.
        status, error = KnowledgeBaseState.Status.ERROR, STALE_RELOAD_MESSAGE
    return {
        'status': status,
        'generation': state.generation,
        'source_count': KnowledgeSource.objects.filter(enabled=True).count(),
        'chunk_count': DocumentChunk.objects.count(),
        'last_reload_started_at': state.last_reload_started_at,
        'last_reloaded_at': state.last_reloaded_at,
        'error': error or None,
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
    budget = _reload_budget_seconds()
    deadline = time.monotonic() + budget
    started_at = _claim_reload()
    # Only the reload that set this start time may finish or fail the state;
    # if it was declared stale and another reload took over, it backs off.
    owned_state = KnowledgeBaseState.objects.filter(
        pk=1,
        status=KnowledgeBaseState.Status.LOADING,
        last_reload_started_at=started_at,
    )

    try:
        sources = list(KnowledgeSource.objects.filter(enabled=True))
        prepared = []
        loaded_sources = _load_sources(sources, loaders, deadline, budget)
        for source, loaded in zip(sources, loaded_sources):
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
            state = owned_state.select_for_update().first()
            if state is None:
                raise KnowledgeBaseError(
                    'The knowledge base was cleared or reloaded while this reload '
                    'was running, so its results were discarded.'
                )
            DocumentChunk.objects.all().delete()
            DocumentChunk.objects.bulk_create(prepared)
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
        owned_state.update(
            status=KnowledgeBaseState.Status.ERROR,
            error=str(exc)[:2000],
        )
        if isinstance(exc, KnowledgeBaseError):
            raise
        raise KnowledgeBaseError(str(exc)) from exc

    return get_knowledge_base_status()


def _claim_reload():
    """Mark the knowledge base as loading, refusing if a live reload is running."""
    _state()  # Ensure the singleton row exists before locking it.
    now = timezone.now()
    with transaction.atomic():
        state = KnowledgeBaseState.objects.select_for_update().get(pk=1)
        if (
            state.status == KnowledgeBaseState.Status.LOADING
            and not _is_stale_reload(state, now)
        ):
            raise ReloadInProgressError(
                'A reload is already in progress. Try again when it finishes.'
            )
        state.status = KnowledgeBaseState.Status.LOADING
        state.last_reload_started_at = now
        state.error = ''
        state.save(update_fields=['status', 'last_reload_started_at', 'error'])
    return now


def _load_sources(sources, loaders, deadline, budget):
    """Run each source's loader in parallel and return their texts in order.

    Fails fast on the first loader error, and gives up on loaders still running
    when the reload budget runs out so the request ends before the platform
    kills it.
    """
    jobs = []
    for source in sources:
        loader = loaders.get(source.source_type)
        if loader is None:
            raise KnowledgeBaseError(
                f'No loader is registered for source type "{source.source_type}".'
            )
        record = _serialize_source(source)
        record["uploaded_file_name"] = source.uploaded_file.name
        jobs.append((source, loader, record))
    if not jobs:
        return []

    pool = ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_FETCHES, len(jobs)))
    try:
        futures = [
            (source, pool.submit(loader, record)) for source, loader, record in jobs
        ]
        done, pending = wait(
            [future for _, future in futures],
            timeout=max(0, deadline - time.monotonic()),
            return_when=FIRST_EXCEPTION,
        )
        for source, future in futures:
            if future in done and future.exception() is not None:
                raise KnowledgeBaseError(
                    f'{source.title}: {future.exception()}'
                ) from future.exception()
        if pending:
            waiting_on = ', '.join(
                source.title for source, future in futures if future in pending
            )
            raise KnowledgeBaseError(
                f'Reload exceeded its {budget}-second limit while loading: '
                f'{waiting_on}. The previously indexed content is unchanged.'
            )
        return [future.result() for _, future in futures]
    finally:
        # Don't block the request on abandoned fetches; their timeouts end them.
        pool.shutdown(wait=False, cancel_futures=True)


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
