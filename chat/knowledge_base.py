"""Stable service boundary for knowledge-base consumers.

Views and future user stories should call this module instead of querying
knowledge-base models directly. The storage and retrieval implementation can
then be replaced without changing those callers.
"""

import re
import socket
import time
from concurrent.futures import ALL_COMPLETED, FIRST_EXCEPTION, ThreadPoolExecutor, wait
from datetime import timedelta
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import DocumentChunk, KnowledgeBaseState, KnowledgeSource

FETCH_TIMEOUT_SECONDS = 10
# Kept modest: some sites drop connections when hit with many requests at once.
MAX_PARALLEL_FETCHES = 4
MAX_DOCUMENT_BYTES = 6_000_000
CHUNK_SIZE = 1_000
CHUNK_OVERLAP = 150
DEFAULT_RELOAD_BUDGET_SECONDS = 25
# Filler words ignored by retrieve(); they match almost every chunk.
STOPWORDS = frozenset(
    'a an and are as at be but by can do does for from has have how i if in is it its '
    'me my of on or should so than that the their then there this to was we what when '
    'where which who why will with would you your about after all also any been being '
    'did get more most not our out over some such they them these those too up use was '
    'were into just like'.split()
)
# A reload still marked "loading" this long after its budget ran out was
# killed (e.g. by a serverless timeout) and will never finish on its own.
STALE_RELOAD_GRACE = timedelta(seconds=60)
STALE_RELOAD_MESSAGE = (
    'The previous reload did not finish (it timed out or was interrupted). '
    'The previously indexed content is unchanged.'
)


class KnowledgeBaseError(Exception):
    """A recoverable failure while rebuilding the knowledge base."""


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
        'description': source.description,
        'configuration': source.configuration,
        'enabled': source.enabled,
        'created_at': source.created_at,
        'updated_at': source.updated_at,
    }


def list_sources():
    """Return storage-agnostic source records in a predictable order."""
    return [_serialize_source(source) for source in KnowledgeSource.objects.all()]


def list_topics():
    """Public view of the dataset: enabled sources that have indexed content.

    Only what a user needs to know what they can ask about: title, a one-line
    description and (for web sources) the link. Chunk text is never exposed.
    """
    sources = KnowledgeSource.objects.filter(enabled=True, chunks__isnull=False).distinct()
    return [
        {
            'title': source.title,
            'description': source.description,
            'url': source.location if source.source_type == 'web' else None,
        }
        for source in sources
    ]


def add_source(
    *,
    title,
    source_type,
    location,
    description='',
    configuration=None,
    enabled=True,
):
    source = KnowledgeSource(
        title=title,
        source_type=source_type,
        location=location,
        description=description,
        configuration=configuration or {},
        enabled=enabled,
    )
    source.full_clean()
    source.save()
    return _serialize_source(source)


def update_source(source_id, **changes):
    allowed = {'title', 'source_type', 'location', 'description', 'configuration', 'enabled'}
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
            raise KnowledgeBaseError('The source is larger than the 6 MB limit.')
        charset = response.headers.get_content_charset() or 'utf-8'

    parser = _TextExtractor()
    parser.feed(raw.decode(charset, errors='replace'))
    text = parser.text().strip()
    if not text:
        raise KnowledgeBaseError('The source did not contain readable text.')
    return text


def load_web_source(source):
    """Load a source record whose location is an HTTP(S) URL.

    A dropped connection or timeout is retried once; HTTP errors (403, 404, ...)
    are not, since asking again won't change the answer.
    """
    try:
        return fetch_source_text(source['location'])
    except HTTPError:
        raise
    except (URLError, ConnectionError, TimeoutError, socket.timeout):
        time.sleep(1)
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


def reload_knowledge_base(*, loaders=None, preprocessor=preprocess_text, skip_failures=True):
    """Atomically replace indexed content from all enabled sources.

    With ``skip_failures`` (the default) a source that fails to download, times
    out or has no readable text is skipped and listed in the result's
    ``skipped`` entry, and the rest are indexed. If *no* source could be
    loaded, or ``skip_failures`` is False and any one fails, the reload fails
    and the existing chunks remain available.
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
        loaded, skipped = _load_sources(
            sources, loaders, deadline, budget, skip_failures=skip_failures
        )
        for source, text in zip(sources, loaded):
            if text is None:
                continue
            chunks = chunk_text(preprocessor(text))
            if not chunks:
                if not skip_failures:
                    raise KnowledgeBaseError(f'{source.title} produced no searchable text.')
                skipped.append({'title': source.title, 'reason': 'no searchable text'})
                continue
            prepared.extend(
                DocumentChunk(source=source, position=index, content=content)
                for index, content in enumerate(chunks)
            )
        if sources and not prepared:
            raise KnowledgeBaseError(
                'No source could be loaded, so the previously indexed content is '
                'unchanged. ' + _describe_skipped(skipped, limit=5)
            )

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
            # Not an error: a note that some sources were left out of this index.
            state.error = (
                f'Skipped {len(skipped)} source(s) that could not be loaded: '
                + _describe_skipped(skipped, limit=20)
                if skipped else ''
            )[:2000]
            state.save()
    except Exception as exc:
        owned_state.update(
            status=KnowledgeBaseState.Status.ERROR,
            error=str(exc)[:2000],
        )
        if isinstance(exc, KnowledgeBaseError):
            raise
        raise KnowledgeBaseError(str(exc)) from exc

    result = get_knowledge_base_status()
    result['skipped'] = skipped
    return result


def _describe_skipped(skipped, limit):
    shown = '; '.join(f'{item["title"]} ({item["reason"]})' for item in skipped[:limit])
    extra = len(skipped) - limit
    return shown + (f'; and {extra} more' if extra > 0 else '')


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


def _load_sources(sources, loaders, deadline, budget, skip_failures=True):
    """Run each source's loader in parallel.

    Returns ``(texts, failures)``: ``texts`` is aligned with ``sources`` (``None``
    where a source failed) and ``failures`` is a list of ``{'title', 'reason'}``.

    With ``skip_failures`` False it instead fails fast on the first loader
    error. Either way it gives up on loaders still running when the reload
    budget runs out, so the request ends before the platform kills it.
    """
    jobs, failures = [], []
    texts = [None] * len(sources)
    for position, source in enumerate(sources):
        loader = loaders.get(source.source_type)
        if loader is None:
            message = f'No loader is registered for source type "{source.source_type}".'
            if not skip_failures:
                raise KnowledgeBaseError(message)
            failures.append({'title': source.title, 'reason': message})
            continue
        jobs.append((position, source, loader, _serialize_source(source)))
    if not jobs:
        return texts, failures

    pool = ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_FETCHES, len(jobs)))
    try:
        futures = [
            (position, source, pool.submit(loader, record))
            for position, source, loader, record in jobs
        ]
        done, pending = wait(
            [future for _, _, future in futures],
            timeout=max(0, deadline - time.monotonic()),
            return_when=ALL_COMPLETED if skip_failures else FIRST_EXCEPTION,
        )
        for position, source, future in futures:
            if future not in done:
                continue
            if future.exception() is None:
                texts[position] = future.result()
            elif skip_failures:
                failures.append(
                    {'title': source.title, 'reason': str(future.exception())[:150]}
                )
            else:
                raise KnowledgeBaseError(
                    f'{source.title}: {future.exception()}'
                ) from future.exception()
        if pending:
            waiting_on = ', '.join(
                source.title for _, source, future in futures if future in pending
            )
            if not skip_failures:
                raise KnowledgeBaseError(
                    f'Reload exceeded its {budget}-second limit while loading: '
                    f'{waiting_on}. The previously indexed content is unchanged.'
                )
            failures.extend(
                {
                    'title': source.title,
                    'reason': f'still loading after the {budget}-second limit',
                }
                for _, source, future in futures
                if future in pending
            )
        return texts, failures
    finally:
        # Don't block the request on abandoned fetches; their timeouts end them.
        pool.shutdown(wait=False, cancel_futures=True)


def retrieve(query, limit=5):
    """Return a storage-agnostic retrieval result for future chat stories."""
    limit = max(1, min(int(limit), 20))
    terms = {term.lower() for term in re.findall(r'[\w-]{2,}', query)} - STOPWORDS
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
