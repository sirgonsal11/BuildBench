import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

GEMINI_URL_TEMPLATE = 'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
REQUEST_TIMEOUT_SECONDS = 30

MAX_CONTEXT_CHARS = 6_000

GROUNDING_PROMPT = (
    'You are Buildbench, an assistant for custom PC building. Answer ONLY from the '
    'numbered sources in the CONTEXT section below. Do not use outside knowledge, and '
    'you have no internet access or search tools. If the context does not contain the '
    'answer, say that the provided dataset does not cover it; do not guess. Every time '
    'you use any information from a source, even a small detail, cite it inline as [1] '
    'or [2], matching the numbers in the context. Do not cite a source you did not use. '
    'Never invent sources, links or references.'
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


def build_system_prompt(context_text):
    if not context_text:
        return GROUNDING_PROMPT + '\n\nCONTEXT:\n(no relevant sources were found in the dataset)'
    return f'{GROUNDING_PROMPT}\n\nCONTEXT:\n{context_text}'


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


def generate_reply(message, history=(), chunks=()):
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
    api_key = settings.GEMINI_API_KEY
    if not api_key:
        raise GeminiError(
            'GEMINI_API_KEY is not set. Add it to the .env file or your environment '
            'and restart the server.',
            status=500,
        )

    body = json.dumps(
        {
            'systemInstruction': {'parts': [{'text': build_system_prompt(context_text)}]},
            'contents': [
                {
                    'role': 'model' if turn['role'] == 'assistant' else 'user',
                    'parts': [{'text': turn['content']}],
                }
                for turn in [*history, {'role': 'user', 'content': message}]
            ],
            'generationConfig': {'maxOutputTokens': settings.GEMINI_MAX_OUTPUT_TOKENS},
        }
    ).encode('utf-8')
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
    except urllib.error.HTTPError as exc:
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
