import json
import logging
import random
import re
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from django.conf import settings

GEMINI_URL_TEMPLATE = 'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
REQUEST_TIMEOUT_SECONDS = 30

MAX_CONTEXT_CHARS = 6_000
HISTORY_WINDOW = 4  # most recent plain-text messages sent to the main generation call
REWRITE_TIMEOUT_SECONDS = 15
REWRITE_MAX_TOKENS = 70
REWRITE_CONTEXT_MESSAGES = 2
REWRITE_MESSAGE_CHARS = 500
QUERY_TYPES = ('NEW', 'FOLLOW_UP', 'HYBRID')

logger = logging.getLogger(__name__)

_key_lock = threading.Lock()
# Random start so separate processes/serverless instances don't all begin on key 1.
_key_counter = random.randrange(1000)


def api_keys():
    """The configured Gemini key pool (any size); empty if none is set."""
    return list(getattr(settings, 'GEMINI_API_KEYS', None) or [])


def rotated_keys():
    """The key pool as a list starting at the next key in round-robin order.

    Each call advances the rotation by one, so consecutive requests start on
    different keys. The remaining keys follow, for retrying after a rate limit.
    """
    global _key_counter
    keys = api_keys()
    if not keys:
        return []
    with _key_lock:
        start = _key_counter % len(keys)
        _key_counter += 1
    return keys[start:] + keys[:start]

# Protected fallback used whenever no category matches (or categories.json is missing/
# broken). Keep it here, not in categories.json, so it can't be edited away by accident.
DEFAULT_PROMPT = (
    'You are Buildbench, an assistant for custom PC building. Answer ONLY from the '
    'numbered sources in the CONTEXT section below. Do not use outside knowledge, and '
    'you have no internet access or search tools. If the context does not contain the '
    'answer, say that the provided dataset does not cover it; do not guess. Every time '
    'you use any information from a source, even a small detail, cite it inline as [1] '
    'or [2], matching the numbers in the context. Do not cite a source you did not use. '
    'Never invent sources, links or references.'
)

# Always appended after a category's own instructions, so editing categories.json can
# never remove source grounding or citations.
GROUNDING_RULES = (
    'Answer ONLY from the numbered sources in the CONTEXT section below. Do not use '
    'outside knowledge, and you have no internet access or search tools. If the context '
    'does not contain the answer, say that the provided dataset does not cover it; do not '
    'guess. Every time you use any information from a source, even a small detail, cite it '
    'inline as [1] or [2], matching the numbers in the context. Do not cite a source you '
    'did not use. Never invent sources, links or references.'
)

_CITATION = re.compile(r'\[(\d+(?:\s*,\s*\d+)*)\]')


def cited_sources(reply, sources):
    """Keep only the sources the reply cites with ``[n]``.

    Numbers that don't match a source in the prompt are ignored, so the model
    can't introduce a source that wasn't in the dataset context.
    """
    cited = {
        int(number)
        for group in _CITATION.findall(reply)
        for number in re.split(r'\s*,\s*', group)
    }
    return [source for source in sources if source['number'] in cited]


def build_context(chunks, max_chars=MAX_CONTEXT_CHARS):
    """Turn retrieved chunks into ``(context_text, sources)``.

    Chunks are grouped by their dataset source and numbered by first appearance,
    so the ``[n]`` the model cites matches the ``sources`` list sent to the
    browser. Chunks past ``max_chars`` are dropped (best matches come first), and
    ``sources`` only lists sources whose text was actually included.
    """
    numbers, sources, blocks = {}, [], []
    used = 0
    for chunk in chunks:
        text = chunk['content']
        if blocks and used + len(text) > max_chars:
            break
        source_id = chunk['source_id']
        if source_id not in numbers:
            numbers[source_id] = len(numbers) + 1
            sources.append({
                'number': numbers[source_id],
                'title': chunk['source_title'],
                # The document-level link: chunks from one PDF can carry
                # different #page=N citation URLs, but they share one [n].
                'url': chunk.get('source_link', chunk.get('source_url')),
            })
        blocks.append(f'[{numbers[source_id]}] {chunk["source_title"]}\n{text}')
        used += len(text)
    return '\n\n'.join(blocks), sources


def build_system_prompt(context_text, instructions=None):
    """System prompt: ``DEFAULT_PROMPT``, or a category's instructions plus the grounding rules."""
    base = DEFAULT_PROMPT if not instructions else instructions + '\n\n' + GROUNDING_RULES
    if not context_text:
        return base + '\n\nCONTEXT:\n(no relevant sources were found in the dataset)'
    return base + '\n\nCONTEXT:\n' + context_text


class GeminiError(Exception):
    """A failure talking to Gemini. ``status`` is the HTTP status to return to the browser."""

    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def _error_message(body):
    """Pull Gemini's own error text out of an error response body, if present."""
    try:
        return json.loads(body)['error']['message']
    except (ValueError, KeyError, TypeError):
        return None


def _timeout_error():
    """Gemini answered too slowly; this is not a network problem on our side."""
    return GeminiError(
        f'Gemini took longer than {REQUEST_TIMEOUT_SECONDS} seconds to answer, so the request '
        f'was stopped. The model ({settings.GEMINI_MODEL}) is probably overloaded. Try again, '
        'or set GEMINI_MODEL to a faster model such as gemini-3.1-flash-lite.',
        status=504,
    )


def gemini_url():
    return GEMINI_URL_TEMPLATE.format(model=urllib.parse.quote(settings.GEMINI_MODEL, safe=''))


def window_history(history, size=HISTORY_WINDOW):
    """Keep only the last ``size`` plain-text messages, starting on a user turn.

    Only ``role`` and ``content`` are passed on, so no retrieved chunk text or
    other metadata from earlier turns can reach the prompt.
    """
    turns = [{'role': t['role'], 'content': t['content']} for t in history][-size:]
    while turns and turns[0]['role'] == 'assistant':
        turns.pop(0)
    return turns


CATEGORIES_PATH = Path(__file__).resolve().parent / 'categories.json'
RESERVED_CATEGORIES = ('NONE', 'DEFAULT')


def load_categories(path=None):
    """Load the developer-editable intent categories from ``categories.json``.

    Read on every call so edits apply without restarting. A missing, empty or
    malformed file (or entry) never raises: bad entries are skipped and, in the
    worst case, ``{}`` is returned so the hardcoded ``DEFAULT_PROMPT`` is used.
    Returns ``{NAME: {'description': str, 'system_prompt': str}}``.
    """
    path = CATEGORIES_PATH if path is None else Path(path)
    try:
        raw = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        logger.warning('categories.json could not be loaded (%s); using DEFAULT_PROMPT', exc)
        return {}
    if not isinstance(raw, dict):
        logger.warning('categories.json must be a JSON object; using DEFAULT_PROMPT')
        return {}
    categories = {}
    for key, entry in raw.items():
        name = str(key).strip().upper().replace(' ', '_')
        if not name or '|' in name or name in RESERVED_CATEGORIES or not isinstance(entry, dict):
            continue
        description, prompt = entry.get('description'), entry.get('system_prompt')
        if not (isinstance(description, str) and description.strip()):
            continue
        if not (isinstance(prompt, str) and prompt.strip()):
            continue
        categories[name] = {'description': description.strip(), 'system_prompt': prompt.strip()}
    return categories


def system_prompt_for(category):
    """The category's tailored instructions, or ``None`` to use ``DEFAULT_PROMPT``."""
    entry = load_categories().get(str(category or '').strip().upper())
    return entry['system_prompt'] if entry else None


def build_router_prompt(categories):
    """The router's system instruction, with the live categories injected."""
    if categories:
        listing = '\n'.join(f'- {name}: {info["description"]}' for name, info in categories.items())
    else:
        listing = '(none defined; always answer NONE)'
    return (
        'You route questions for a PC-building assistant. Given the recent messages and the '
        'CURRENT question, answer in exactly this format and nothing else:\n'
        'CATEGORY | QUERY_TYPE | SEARCH_QUERY\n\n'
        'CATEGORY is one of these, or NONE:\n'
        f'{listing}\n'
        'Answer NONE if the question is ambiguous or does not strongly match one category; '
        'never force a fit.\n\n'
        'QUERY_TYPE is one of:\n'
        'NEW: unrelated to the recent messages (or there are none). SEARCH_QUERY is the '
        'current question unchanged.\n'
        'FOLLOW_UP: depends on the previous turn (e.g. "why?", "clarify that"). SEARCH_QUERY is '
        'concrete topic keywords from the previous turn, with pronouns resolved.\n'
        'HYBRID: continues the same subject but adds a new angle, part or constraint. '
        'SEARCH_QUERY merges the subject keywords from the previous turn with the new keywords.\n'
        'SEARCH_QUERY must be short keywords with no explanation.'
    )


def _normalize(value):
    return value.strip().strip('`').strip().upper().replace(' ', '_').replace('-', '_')


def parse_route(text, message, categories, has_history=True):
    """Parse ``CATEGORY | QUERY_TYPE | SEARCH_QUERY`` defensively.

    Returns ``(category, query_type, search_query)`` where category is a key of
    ``categories`` or ``'NONE'``. Anything unexpected degrades to ``NONE`` /
    ``NEW`` / the raw ``message`` instead of raising.
    """
    parts = [part.strip() for part in (text or '').strip().strip('`').split('|', 2)]
    category_raw, kind_raw, query_raw = '', 'NEW', ''
    if len(parts) == 3:
        category_raw, kind_raw, query_raw = parts
    elif len(parts) == 2:
        if _normalize(parts[0]) in QUERY_TYPES:  # category missing: "TYPE | QUERY"
            kind_raw, query_raw = parts
        else:  # query type missing: "CATEGORY | QUERY"
            category_raw, query_raw = parts
    elif parts and _normalize(parts[0]) in categories:  # just a category name
        category_raw = parts[0]

    category = _normalize(category_raw)
    if category not in categories:
        category = 'NONE'
    kind = _normalize(kind_raw)
    query = ' '.join(query_raw.split())
    if not has_history or kind not in QUERY_TYPES or kind == 'NEW' or not query:
        # NEW means no earlier keywords: always use the user's own words.
        return category, 'NEW', message
    return category, kind, query


def _call_rewriter(prompt, categories=None):
    """One short, deterministic router call; returns the model's raw text."""
    if categories is None:
        categories = load_categories()
    body = json.dumps({
        'systemInstruction': {'parts': [{'text': build_router_prompt(categories)}]},
        'contents': [{'role': 'user', 'parts': [{'text': prompt}]}],
        'generationConfig': {
            'temperature': 0,
            'maxOutputTokens': REWRITE_MAX_TOKENS,
            # Thinking tokens count against maxOutputTokens and would leave no room.
            'thinkingConfig': {'thinkingBudget': 0},
        },
    }).encode('utf-8')
    model = settings.GEMINI_REWRITE_MODEL or settings.GEMINI_MODEL
    api_key = rotated_keys()[0]
    request = urllib.request.Request(
        GEMINI_URL_TEMPLATE.format(model=urllib.parse.quote(model, safe='')),
        data=body,
        method='POST',
        headers={
            'x-goog-api-key': api_key,
            'Content-Type': 'application/json',
            'User-Agent': 'buildbench-chat/1.0',
        },
    )
    with urllib.request.urlopen(request, timeout=REWRITE_TIMEOUT_SECONDS) as response:
        data = json.load(response)
    parts = data['candidates'][0]['content']['parts']
    return ''.join(p.get('text', '') for p in parts if not p.get('thought'))


def route_query(message, history=()):
    """Classify intent and rewrite the search query in one lightweight call.

    Returns ``(category, query_type, search_query)``. ``category`` is a key of
    ``categories.json`` or ``'DEFAULT'`` (no strong match, no categories, or any
    failure), so the caller can always pick a prompt. ``search_query`` is the
    raw question for ``NEW`` and on any failure. The model is called even on
    the first turn, so first questions still get an intent category.
    """
    categories = load_categories()
    recent = list(history)[-REWRITE_CONTEXT_MESSAGES:]
    category, kind, query = 'NONE', 'NEW', message
    if api_keys():
        lines = [
            f'{"User" if t["role"] == "user" else "Assistant"}: '
            f'{t["content"][:REWRITE_MESSAGE_CHARS]}'
            for t in recent
        ] or ['(none)']
        prompt = 'RECENT MESSAGES:\n' + '\n'.join(lines) + f'\n\nCURRENT: {message}'
        try:
            category, kind, query = parse_route(
                _call_rewriter(prompt, categories), message, categories, bool(recent)
            )
        except Exception as exc:  # noqa: BLE001 - the pipeline must never break here
            logger.warning('query routing failed (%s); using DEFAULT / NEW', exc)
            category, kind, query = 'NONE', 'NEW', message
    category = 'DEFAULT' if category == 'NONE' else category
    logger.info('CATEGORY=%s QUERY_TYPE=%s SEARCH_QUERY=%r', category, kind, query)
    return category, kind, query


def generate_reply(message, history=(), chunks=(), category=None):
    """Send ``message`` to Gemini, grounded in retrieved dataset ``chunks``.

    ``history`` is a list of ``{'role': 'user' | 'assistant', 'content': str}``
    turns, oldest first. ``chunks`` are results from
    ``knowledge_base.retrieve``. The request contains a system instruction with
    the numbered context, the history and the current message. No tools are
    enabled, so Gemini cannot search the web.

    Returns ``{'reply', 'sources': [{'number', 'title', 'url'}], 'usage': {...},
    'truncated': bool}`` where ``sources`` are the dataset sources the reply
    cites (a subset of those placed in the prompt) and ``truncated`` means the
    reply hit the output-token limit. Raises ``GeminiError`` on any failure,
    including a blocked prompt or an empty reply.
    """
    context_text, sources = build_context(chunks)
    instructions = system_prompt_for(category) if category else None
    logger.info('PROMPT=%s', category if instructions else 'DEFAULT')
    keys = rotated_keys()
    if not keys:
        raise GeminiError(
            'GEMINI_API_KEY is not set. Add it to the .env file or your environment '
            'and restart the server.',
            status=500,
        )

    body = json.dumps(
        {
            'systemInstruction': {'parts': [{'text': build_system_prompt(context_text, instructions)}]},
            'contents': [
                {
                    'role': 'model' if turn['role'] == 'assistant' else 'user',
                    'parts': [{'text': turn['content']}],
                }
                for turn in [*window_history(history), {'role': 'user', 'content': message}]
            ],
            'generationConfig': {'maxOutputTokens': settings.GEMINI_MAX_OUTPUT_TOKENS},
        }
    ).encode('utf-8')
    for attempt, api_key in enumerate(keys):
        request = urllib.request.Request(
            gemini_url(),
            data=body,
            method='POST',
            headers={
                'x-goog-api-key': api_key,
                'Content-Type': 'application/json',
                'User-Agent': 'buildbench-chat/1.0',
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                data = json.load(response)
            break
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 401, 403) and attempt < len(keys) - 1:
                # Rate-limited or bad key: try the next key in the pool.
                logger.warning(
                    'Gemini key %d of %d returned HTTP %d; trying the next key',
                    attempt + 1, len(keys), exc.code,
                )
                continue
            _raise_gemini_http_error(exc)
        except (socket.timeout, TimeoutError) as exc:
            raise _timeout_error() from exc
        except urllib.error.URLError as exc:
            # A timeout while connecting arrives wrapped in a URLError.
            if isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise _timeout_error() from exc
            raise GeminiError('Could not reach Gemini. Check your connection and try again.') from exc
        except ValueError as exc:
            raise GeminiError('Gemini returned a response that could not be read.') from exc

    if not isinstance(data, dict):
        raise GeminiError('Gemini returned an unexpected response shape.')
    if not data.get('candidates'):
        block_reason = (data.get('promptFeedback') or {}).get('blockReason')
        if block_reason:
            raise GeminiError(
                f'Gemini declined to answer this question ({block_reason}). '
                'Try rephrasing it.',
                status=422,
            )
        raise GeminiError('Gemini returned no answer. Try again.')
    return _parse_reply(data, sources)


def _raise_gemini_http_error(exc):
    detail = _error_message(exc.read().decode('utf-8', 'replace'))
    if exc.code == 429:
        raise GeminiError(
            'Gemini rate limit reached. ' + (detail or 'Wait a moment and try again.'),
            status=429,
        ) from exc
    if exc.code in (401, 403):
        raise GeminiError(
            'Gemini rejected the API key. ' + (detail or 'Check GEMINI_API_KEY.'),
            status=502,
        ) from exc
    if exc.code == 503:
        raise GeminiError(
            f'Gemini is overloaded right now ({settings.GEMINI_MODEL}). Try again in a '
            'minute, or set GEMINI_MODEL to a less busy model.',
            status=503,
        ) from exc
    raise GeminiError(detail or f'Gemini returned HTTP {exc.code}.') from exc


def _parse_reply(data, sources):
    try:
        candidate = data['candidates'][0]
        finish_reason = candidate.get('finishReason', '')
        parts = (candidate.get('content') or {}).get('parts') or []
        # Skip thought summaries if the model ever includes them.
        reply = ''.join(
            part.get('text', '') for part in parts if not part.get('thought')
        )
        usage = data['usageMetadata']
        input_tokens = int(usage['promptTokenCount'])
        # Thinking tokens are billed as output but reported separately.
        output_tokens = int(usage.get('candidatesTokenCount', 0)) + int(
            usage.get('thoughtsTokenCount', 0)
        )
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise GeminiError('Gemini returned an unexpected response shape.') from exc

    if not reply.strip():
        # An empty reply must never reach the chat history (Gemini rejects
        # empty turns), so report why instead of returning it.
        if finish_reason == 'MAX_TOKENS':
            detail = 'it ran out of output tokens before writing an answer'
        elif finish_reason:
            detail = f'it stopped early ({finish_reason})'
        else:
            detail = 'it returned no text'
        raise GeminiError(f'Gemini did not answer: {detail}. Try again or rephrase.')

    return {
        'reply': reply,
        'sources': cited_sources(reply, sources),
        'truncated': finish_reason == 'MAX_TOKENS',
        'usage': {
            'input_tokens': input_tokens,
            'output_tokens': output_tokens,
            'total_tokens': input_tokens + output_tokens,
        },
    }
