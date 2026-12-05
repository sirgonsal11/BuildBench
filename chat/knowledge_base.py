"""Stable service boundary for knowledge-base consumers.

Views and future user stories should call this module instead of querying
knowledge-base models directly. The storage and retrieval implementation can
then be replaced without changing those callers.
"""

import logging
import re
import socket
import threading
import time
from concurrent.futures import ALL_COMPLETED, FIRST_EXCEPTION, ThreadPoolExecutor, wait
from datetime import timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from .models import DocumentChunk, KnowledgeBaseState, KnowledgeSource
from ingestion.readers import parse_article
from ingestion.preprocessing import clean_text, split_passages
from django.core.files.storage import default_storage
from ingestion import readers

from .recommendations import (
    BENCHMARK_FIELDS,
    filter_storage_records,
    parse_component_rows,
    select_component_candidates,
)

FETCH_TIMEOUT_SECONDS = 10
# Kept modest: some sites drop connections when hit with many requests at once.
MAX_PARALLEL_FETCHES = 4
MAX_DOCUMENT_BYTES = 6_000_000
CHUNK_SIZE = 2_000
CHUNK_OVERLAP = 250
DEFAULT_RELOAD_BUDGET_SECONDS = 25
# Filler words ignored by retrieve(); they match almost every chunk.
STOPWORDS = frozenset(
    'a an and are as at be but by can do does for from has have how i if in is it its '
    'me my of on or should so than that the their then there this to was we what when '
    'where which who why will with would you your about after all also any been being '
    'did get more most not our out over some such they them these those too up use '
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
        'description': source.description,
        'configuration': source.configuration,
        'enabled': source.enabled,
        'created_at': source.created_at,
        'updated_at': source.updated_at,
    }


def list_sources():
    """Return storage-agnostic source records in a predictable order."""
    return [_serialize_source(source) for source in KnowledgeSource.objects.all()]


def source_link(source):
    """Document-level link for a source, used for citations and the topics page.

    Web pages link to their URL. PDFs link to their original ``.pdf`` URL when
    there is one, otherwise to the app's file view (bucket URLs are signed and
    expire). Unlike a chunk's ``citation_url`` this never points at one page.
    """
    if source.source_type == 'web':
        return source.location
    if source.source_type == 'pdf':
        if urlparse(source.location).path.lower().endswith('.pdf'):
            return source.location
        if source.uploaded_file:
            return reverse('chat:knowledge_source_file', args=[source.pk])
    return None


def list_topics():
    """Public view of the dataset: enabled sources that have indexed content.

    Only what a user needs to know what they can ask about: title, a one-line
    description and the source's link. Chunk text is never exposed.
    """
    sources = KnowledgeSource.objects.filter(enabled=True, chunks__isnull=False).distinct()
    return [
        {
            'title': source.title,
            'description': source.description,
            'url': source_link(source),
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
            raise KnowledgeBaseError('The source is larger than the 6 MB limit.')
        charset = response.headers.get_content_charset() or 'utf-8'

    html = raw.decode(charset, errors="replace")
    document = parse_article(html, url)
    return document["text"]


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
        # A ready index with a note means some sources were skipped on reload.
        'partial': status == KnowledgeBaseState.Status.READY and bool(error),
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


def reload_knowledge_base(
    *, loaders=None, preprocessor=preprocess_text, skip_failures=True, budget=None
):
    """Atomically replace indexed content from all enabled sources.

    With ``skip_failures`` (the default) a source that fails to download, times
    out or has no readable text is skipped and listed in the result's
    ``skipped`` entry, and the rest are indexed. If *no* source could be
    loaded, or ``skip_failures`` is False and any one fails, the reload fails
    and the existing chunks remain available.
    A reload that skipped anything is *partial*: the result's ``partial`` is
    True and the status keeps a note listing what was left out.

    ``budget`` overrides KNOWLEDGE_BASE_RELOAD_BUDGET_SECONDS for this run (the
    CLI isn't bound by a web request's timeout). Loader and preprocessing
    registries are injectable for tests and future ingestion methods.
    """
    loaders = SOURCE_LOADERS if loaders is None else loaders
    budget = _reload_budget_seconds() if budget is None else budget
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
        loaded_sources, skipped = _load_sources(
            sources, loaders, deadline, budget, skip_failures=skip_failures
        )
        for source, loaded in zip(sources, loaded_sources):
            if loaded is None:
                continue  # Failed to load; already listed in ``skipped``.
            if isinstance(loaded, str):
                documents = [{"text": loaded, "source_url": ""}]
            else:
                documents = loaded

            source_chunks = []
            for document in documents:
                for passage in chunk_text(preprocessor(document["text"])):
                    source_chunks.append(
                        DocumentChunk(
                            source=source,
                            position=len(source_chunks),
                            content=passage,
                            citation_url=document["source_url"],
                        )
                    )

            if not source_chunks:
                if not skip_failures:
                    raise KnowledgeBaseError(f"{source.title} produced no searchable text.")
                skipped.append({'title': source.title, 'reason': 'no searchable text'})
                continue
            prepared.extend(source_chunks)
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
                f'Partial reload: skipped {len(skipped)} of {len(sources)} '
                'source(s) that could not be loaded: '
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
    result['partial'] = bool(skipped)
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
        record = _serialize_source(source)
        record["uploaded_file_name"] = source.uploaded_file.name
        jobs.append((position, source, loader, record))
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


MAX_RETRIEVAL_RESULTS = 20
logger = logging.getLogger(__name__)
_TFIDF_TOKEN = r'(?u)\b\w[\w.+-]*\w\b'  # keeps tokens like "DDR5", "M.2", "PCIe-4"
_tfidf_cache = {'key': None, 'index': None}
_tfidf_lock = threading.Lock()


class _TfidfIndex:
    def __init__(self, vectorizer, matrix):
        self.vectorizer = vectorizer
        self.matrix = matrix


def _tfidf_index(chunks):
    """Fit TF-IDF on the stored chunk texts (cached until the texts change)."""
    key = hash(tuple(chunk.content for chunk in chunks))
    with _tfidf_lock:
        if _tfidf_cache['key'] == key:
            return _tfidf_cache['index']
        vectorizer = TfidfVectorizer(
            lowercase=True,
            token_pattern=_TFIDF_TOKEN,
            stop_words=sorted(STOPWORDS),
            ngram_range=(1, 2),  # phrases like "ram slots" outrank scattered words
            sublinear_tf=True,   # repeated words don't swamp the score
        )
        try:
            matrix = vectorizer.fit_transform([chunk.content for chunk in chunks])
        except ValueError:
            # Empty vocabulary (e.g. every chunk is only stopwords/punctuation).
            vectorizer = TfidfVectorizer(token_pattern=r'(?u)\b\w+\b')
            matrix = vectorizer.fit_transform(['placeholder'])
        index = _TfidfIndex(vectorizer, matrix)
        _tfidf_cache.update(key=key, index=index)
        return index


def _log_retrieval(query, count, started):
    elapsed_ms = (time.perf_counter() - started) * 1000
    logger.info('retrieval: %.1f ms, %d chunks, query=%r', elapsed_ms, count, query[:80])


def retrieve(query, limit=MAX_RETRIEVAL_RESULTS, *, source_ids=None):
    """Rank stored chunks against ``query`` by TF-IDF cosine similarity.

    Returns at most ``limit`` (max 20) dicts, best first, each with the
    existing citation metadata and a float ``score``. Empty queries, an empty
    knowledge base and queries with no vocabulary overlap return ``[]``.
    """
    started = time.perf_counter()
    limit = max(1, min(int(limit), MAX_RETRIEVAL_RESULTS))
    query = (query or '').strip()
    if not query:
        return []

    queryset = DocumentChunk.objects.select_related("source").order_by("pk")

    if source_ids is not None:
        queryset = queryset.filter(
            source_id__in=source_ids,
            source__enabled=True,
        )

    chunks = list(queryset)
    if not chunks:
        return []

    index = _tfidf_index(chunks)
    try:
        query_vector = index.vectorizer.transform([query])
    except ValueError:  # pragma: no cover - defensive; transform rarely raises
        return []
    if query_vector.nnz == 0:
        # No query term appears in the corpus vocabulary.
        _log_retrieval(query, 0, started)
        return []

    scores = cosine_similarity(query_vector, index.matrix).ravel()
    # Highest score first; ties broken by chunk order for stable results.
    ranked = sorted(
        (i for i in range(len(chunks)) if scores[i] > 0),
        key=lambda i: (-scores[i], chunks[i].pk),
    )[:limit]
    matches = [(float(scores[i]), chunks[i]) for i in ranked]
    _log_retrieval(query, len(matches), started)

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
            'source_link': source_link(chunk.source),
            'score': score,
        }
        for score, chunk in matches[:limit]
    ]

def retrieve_component_candidates(
    component_type, budget, limit=3, *, minimum_gb=None, require_ssd=False
):
    """Return priced CPU, GPU or storage evidence, preserving citations.

    Scores rank candidates only within the requested component category. They
    do not establish workload suitability or compatibility. Storage constraints
    are optional and must be explicitly supplied by the caller.
    """
    if component_type not in BENCHMARK_FIELDS:
        raise ValueError(
            "Structured price retrieval supports CPU, GPU and storage."
        )

    records = []

    chunks = (
        DocumentChunk.objects
        .select_related("source")
        .filter(source__enabled=True)
        .order_by("pk")
    )

    for chunk in chunks:
        for record in parse_component_rows(chunk.content, component_type):
            record["chunk"] = {
                "chunk_id": chunk.pk,
                "source_id": chunk.source_id,
                "content": record["row"],
                "source_title": chunk.source.title,
                "source_type": chunk.source.source_type,
                "source_reference": chunk.source.location,
                "source_url": chunk.citation_url or (
                    chunk.source.location
                    if chunk.source.source_type == "web"
                    else None
                ),
                "source_link": source_link(chunk.source),
                "score": float(record["score"]),
            }
            records.append(record)

    if component_type == "storage":
        if minimum_gb is not None:
            records = filter_storage_records(
                records, minimum_gb, require_ssd=require_ssd
            )
        elif require_ssd:
            records = [
                record for record in records
                if record["specifications"].get("drive_type") == "ssd"
            ]

    limit = max(1, min(int(limit), 20))
    selected = select_component_candidates(records, budget, limit)

    return [record["chunk"] for record in selected]


def retrieve_gpu_candidates(budget, limit=3):
    """Keep existing GPU-specific callers working."""
    return retrieve_component_candidates("gpu", budget, limit)

def _recommendation_labels(configuration, key):
    """Ignore malformed optional source labels instead of breaking chat."""
    if not isinstance(configuration, dict):
        return []
    values = configuration.get(key, [])
    if not isinstance(values, list):
        return []
    return [value.strip().casefold() for value in values
            if isinstance(value, str) and value.strip()]


def retrieve_recommendation_context(
    component_type, budget, query, limit=3, *, minimum_gb=None,
    require_ssd=False,
):
    """Combine optional priced rows with component-relevant source evidence.

    ``budget`` is a confirmed allowance for this component, or None. Never
    pass a whole-build allowance here as a component budget. Reviews and
    guides remain available without priced candidates. Other component types
    use document evidence; this does not imply that their prices, compatibility
    or workload suitability have been verified.
    """
    candidates = []
    if component_type in BENCHMARK_FIELDS and budget is not None:
        kwargs = {}
        if component_type == "storage":
            kwargs = {"minimum_gb": minimum_gb, "require_ssd": require_ssd}
        candidates = retrieve_component_candidates(
            component_type, budget, limit, **kwargs
        )

        # A broad fallback can reintroduce drives rejected by the filters.
        # Let the caller report missing verified evidence instead.
        if (component_type == "storage" and not candidates
                and (minimum_gb is not None or require_ssd)):
            return []

    sources = list(KnowledgeSource.objects.filter(enabled=True))
    memory_query = "system memory RAM DIMM compatibility capacity speed"
    document_query = f"{query} system memory DIMM" if component_type == "ram" else query
    guide_query = memory_query if component_type == "ram" else query
    manual_ids = []
    if component_type == "ram":
        # A source's full model title must appear in the request. Do not infer
        # the board's memory generation from its name or from another manual.
        normalized_query = " ".join(re.findall(r"[a-z0-9]+", query.casefold()))
        for source in sources:
            title = getattr(source, "title", "")
            if not re.search(r"\b(?:manual|user guide)\b", title, re.IGNORECASE):
                continue
            model = re.sub(r"\b(?:manual|user guide)\b", "", title, flags=re.IGNORECASE)
            normalized_model = " ".join(re.findall(r"[a-z0-9]+", model.casefold()))
            if (re.search(r"\d", normalized_model) and normalized_model
                    and f" {normalized_model} " in f" {normalized_query} "):
                manual_ids.append(source.pk)
    guide_ids = []
    detail_ids = []
    model_source_ids = {}
    for source in sources:
        config = source.configuration
        components = _recommendation_labels(config, "recommendation_components")
        if component_type and component_type not in components:
            continue
        if not isinstance(config, dict):
            continue
        role = config.get("recommendation_role")
        if role == "buying_guide":
            guide_ids.append(source.pk)
        elif role in ("review", "specifications"):
            detail_ids.append(source.pk)
            for name in _recommendation_labels(config, "recommendation_models"):
                model_source_ids.setdefault(name, []).append(source.pk)

    supporting = []
    seen = {chunk["chunk_id"] for chunk in candidates}

    def add_one(results):
        for chunk in results:
            if chunk["chunk_id"] not in seen:
                supporting.append(chunk)
                seen.add(chunk["chunk_id"])
                return

    # With priced candidates, prefer evidence about those exact models.
    for candidate in candidates:
        records = parse_component_rows(candidate["content"], component_type)
        if not records:
            continue
        name = records[0]["name"]
        ids = model_source_ids.get(name.casefold(), [])
        if ids:
            add_one(retrieve(f"{name} {query}", limit=5, source_ids=ids))
        if len(supporting) >= 2:
            break

    # Without a shortlist, reviews/specifications can still supply supported
    # options or explain what information is missing. They are not price-filtered.
    if not candidates and detail_ids:
        add_one(retrieve(document_query, limit=5, source_ids=detail_ids))
    if len(supporting) < 2 and guide_ids:
        add_one(retrieve(guide_query, limit=5, source_ids=guide_ids))

    if not candidates:
        # Component labels are retrieval hints, not an exclusive allowlist.
        # Search enabled sources even when a tagged guide was found: an
        # untagged motherboard manual can answer a RAM compatibility question.
        # Use several chunks so a highly ranked cover page cannot occupy the
        # sole slot for that manual. Keep broad results ahead of generic advice.
        document_limit = max(5, min(int(limit), MAX_RETRIEVAL_RESULTS))
        manual_chunks = (
            retrieve(memory_query, limit=2, source_ids=manual_ids)
            if manual_ids else []
        )
        ranked = retrieve(
            document_query, limit=document_limit, source_ids=[s.pk for s in sources]
        )
        combined = []
        included = set()
        # Keep model-specific evidence and focused guide text ahead of broad
        # matches, so the generation context limit does not bury them.
        ordered = ([*manual_chunks, *supporting, *ranked]
                   if component_type == "ram" else [*ranked, *supporting])
        for chunk in ordered:
            if chunk["chunk_id"] not in included:
                combined.append(chunk)
                included.add(chunk["chunk_id"])
            if len(combined) >= document_limit:
                break
        return combined
    return candidates + supporting[:2]
