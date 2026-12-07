import json
import logging
import os
import re
import time
from decimal import Decimal
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import user_passes_test
from django.core.paginator import Paginator
from django.core.files.storage import FileSystemStorage, default_storage
from django.db.models import Avg, Sum
from django.http import FileResponse, Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from . import assembly, knowledge_base, recommendations
from .models import KnowledgeSource, UsageLog
from .monitoring import timed_call
from .services import GeminiError, generate_reply, route_query

logger = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 2000
MAX_HISTORY_CHARS = 200_000
RETRIEVAL_LIMIT = 20  # dataset chunks passed to the model per question

# Questions from chat/evaluation_questions.json (mc-003, mc-007, mc-010,
# mc-019) that the dataset is known to answer, so each one returns cited sources.
SUGGESTIONS = [
    'Which CPU socket do Ryzen 7000 series processors use?',
    'What type of memory do AM5 motherboards use?',
    'What is thermal paste for, and why does it go between the CPU and cooler?',
    "Why should two RAM sticks go in the motherboard's recommended slots?",
]


def _clean_history(raw):
    """Validate client-supplied turns; return a clean list, or None if malformed.

    The oldest turns are dropped if the history exceeds MAX_HISTORY_CHARS, and
    leading assistant turns are dropped so the conversation sent to Gemini
    always starts with a user turn.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        return None
    turns = []
    for turn in raw:
        if (
            not isinstance(turn, dict)
            or turn.get('role') not in ('user', 'assistant')
            or not isinstance(turn.get('content'), str)
        ):
            return None
        turns.append({'role': turn['role'], 'content': turn['content']})
    total = sum(len(t['content']) for t in turns)
    while turns and (total > MAX_HISTORY_CHARS or turns[0]['role'] == 'assistant'):
        total -= len(turns.pop(0)['content'])
    return turns


@require_GET
def index(request):
    return render(
        request,
        'chat/index.html',
        {'suggestions': SUGGESTIONS, 'topics': knowledge_base.list_topics()},
    )


@require_GET
def build_form(request):
    """Form where users enter the parts they bought (prefilled from the query string)."""
    build = assembly.normalize_build(request.GET)
    fields = [
        {
            'key': key,
            'label': label,
            'options': [
                {'value': value, 'label': option_label, 'checked': build[key] == value}
                for value, option_label in options
            ],
        }
        for key, label, options in assembly.CHOICE_FIELDS
    ]
    names = [
        {'key': key, 'label': label, 'placeholder': placeholder, 'value': build[key]}
        for key, label, placeholder in assembly.NAME_FIELDS
    ]
    return render(
        request,
        'chat/build_form.html',
        {'fields': fields, 'names': names, 'prefilled': bool(request.GET)},
    )


@require_GET
def assembly_guide(request):
    """Interactive, step-by-step 3D assembly guide for the build in the query string."""
    build = assembly.normalize_build(request.GET)
    steps = assembly.generate_steps(build)
    query = urlencode({k: v for k, v in build.items() if v})
    return render(
        request,
        'chat/assembly_guide.html',
        {
            'build': build,
            'steps': steps,
            'summary': assembly.build_summary(build),
            'issues': assembly.compatibility_issues(build),
            'scene': {'build': build, 'ram_sticks': assembly.ram_sticks(build), 'steps': steps},
            'query': query,
        },
    )


@require_GET
def topics(request):
    return render(request, 'chat/topics.html', {'topics': knowledge_base.list_topics()})


@require_POST
def send_message(request):
    try:
        payload = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid JSON.'}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({'error': 'JSON body must be an object.'}, status=400)

    message = str(payload.get('message', '')).strip()
    if not message:
        return JsonResponse({'error': 'Message cannot be empty.'}, status=400)
    if len(message) > MAX_MESSAGE_LENGTH:
        return JsonResponse(
            {'error': f'Message must be under {MAX_MESSAGE_LENGTH} characters.'},
            status=400,
        )

    history = _clean_history(payload.get('history'))
    if history is None:
        return JsonResponse({'error': 'history must be a list of {role, content} turns.'}, status=400)

    started_at = time.perf_counter()
    category = ''
    query_type = ''
    status_code = 500
    outcome = UsageLog.Outcome.FAILED
    input_tokens = output_tokens = None
    reply_text = ''
    citations = []
    try:
        # One lightweight call picks the intent category (which selects the system
        # prompt) and rewrites the search query, so only related earlier keywords
        # reach retrieval.
        category, query_type, search_query = timed_call(
            request, 'routing', route_query, message, history,
        )

        component_request = recommendations.resolve_component_request(
            message,
            history,
            query_type=query_type,
        )

        if (
            category == "RECOMMENDATION"
            and component_request["component_type"] is not None
        ):
            clarification = recommendations.recommendation_clarification(component_request)
            if clarification:
                status_code = 200
                outcome = UsageLog.Outcome.SUCCESS
                reply_text = clarification
                return JsonResponse({
                    'reply': clarification,
                    'sources': [],
                    'usage': None,
                    'truncated': False,
                    'category': category,
                    'query_type': query_type,
                })

            budget = (
                component_request["budget_amount"]
                if component_request["budget_scope"] == "component"
                else None
            )
            storage_options = {}
            if component_request["component_type"] == "storage":
                requirements = recommendations.resolve_storage_requirements(
                    message, history, query_type=query_type,
                )
                if requirements["minimum_gb"] is not None or requirements["require_ssd"]:
                    storage_options = requirements
            chunks = timed_call(
                request,
                'retrieval',
                knowledge_base.retrieve_recommendation_context,
                component_request["component_type"],
                budget=budget,
                query=search_query,
                limit=3,
                **storage_options,
            )
            if storage_options and not chunks:
                reply_text = (
                    'The indexed dataset has no verified priced storage options '
                    'that meet all your stated budget, capacity, and drive-type '
                    'requirements. This does not mean no such products exist; '
                    'the dataset may lack capacity, SSD identification, or pricing '
                    'evidence. I have not substituted smaller or unverified drives.'
                )
                status_code = 200
                outcome = UsageLog.Outcome.NOT_COVERED
                return JsonResponse({
                    'reply': reply_text,
                    'sources': [],
                    'usage': None,
                    'truncated': False,
                    'category': category,
                    'query_type': query_type,
                })
        else:
            chunks = timed_call(
                request,
                'retrieval',
                knowledge_base.retrieve,
                search_query,
                limit=RETRIEVAL_LIMIT,
            )

        result = timed_call(
            request,
            'generation',
            generate_reply,
            message,
            history,
            chunks,
            category=category,
        )
    except GeminiError as exc:
        status_code = exc.status
        reply_text = str(exc)
        return JsonResponse({'error': str(exc)}, status=exc.status)
    except Exception:
        # Preserve the normal server error response while still logging the attempt.
        raise
    else:
        status_code = 200
        input_tokens = result.get('usage', {}).get('input_tokens')
        output_tokens = result.get('usage', {}).get('output_tokens')
        reply_text = result.get('reply', '')
        citations = result.get('sources', [])
        if not citations and _is_not_covered_reply(reply_text):
            outcome = UsageLog.Outcome.NOT_COVERED
        else:
            outcome = UsageLog.Outcome.SUCCESS
        return JsonResponse({**result, 'category': category, 'query_type': query_type})
    finally:
        try:
            UsageLog.objects.create(
                question=message,
                response_time_seconds=Decimal(
                    str(max(0, time.perf_counter() - started_at))
                ).quantize(Decimal('0.001')),
                outcome=outcome,
                status_code=status_code,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                response=reply_text,
                citations=citations,
            )
        except Exception:
            logger.warning('Could not persist chat usage log.')


def _is_not_covered_reply(reply):
    """Recognize the explicit dataset-coverage response directed by the prompt."""
    return bool(re.search(
        r'\b(?:provided\s+)?dataset\s+(?:does\s+not|doesn\'t)\s+cover\b',
        reply,
        flags=re.IGNORECASE,
    ))


@user_passes_test(lambda user: user.is_superuser, login_url='/admin/login/')
@require_GET
def usage_logs(request):
    logs = UsageLog.objects.all()
    total_queries = logs.count()
    successful_queries = logs.filter(outcome=UsageLog.Outcome.SUCCESS).count()
    failed_queries = logs.filter(outcome=UsageLog.Outcome.FAILED).count()
    not_covered_queries = logs.filter(outcome=UsageLog.Outcome.NOT_COVERED).count()
    measurable_queries = successful_queries + failed_queries
    aggregates = logs.aggregate(
        average_response_time=Avg('response_time_seconds'),
        input_tokens=Sum('input_tokens'),
        output_tokens=Sum('output_tokens'),
    )
    input_tokens = aggregates['input_tokens'] or 0
    output_tokens = aggregates['output_tokens'] or 0
    return render(
        request,
        'chat/usage_logs.html',
        {
            'page_obj': Paginator(logs, 50).get_page(request.GET.get('page')),
            'total_queries': total_queries,
            'successful_queries': successful_queries,
            'failed_queries': failed_queries,
            'not_covered_queries': not_covered_queries,
            'success_rate': (
                successful_queries / measurable_queries * 100 if measurable_queries else None
            ),
            'average_response_time': aggregates['average_response_time'],
            'input_tokens': input_tokens,
            'output_tokens': output_tokens,
            'total_tokens': input_tokens + output_tokens,
        },
    )


@user_passes_test(lambda user: user.is_superuser, login_url='/admin/login/')
@require_POST
def usage_log_delete(request, log_id):
    log = get_object_or_404(UsageLog, pk=log_id)
    log.delete()
    messages.success(request, 'Usage log entry deleted.')
    return redirect('chat:usage_logs')


@user_passes_test(lambda user: user.is_superuser, login_url='/admin/login/')
@require_POST
def usage_logs_clear(request):
    UsageLog.objects.all().delete()
    messages.success(request, 'All usage logs were cleared.')
    return redirect('chat:usage_logs')


@staff_member_required
@require_GET
def knowledge_base_dashboard(request):
    return render(
        request,
        'chat/knowledge_base.html',
        {
            'kb_status': knowledge_base.get_knowledge_base_status(),
            'sources': knowledge_base.list_sources(),
        },
    )


@staff_member_required
@require_POST
def knowledge_base_clear(request):
    knowledge_base.clear_knowledge_base()
    messages.success(request, 'The indexed knowledge base was cleared.')
    return redirect('chat:knowledge_base_dashboard')


@staff_member_required
@require_POST
def knowledge_base_reload(request):
    try:
        result = knowledge_base.reload_knowledge_base()
    except knowledge_base.KnowledgeBaseError as exc:
        messages.error(request, f'Knowledge-base reload failed: {exc}')
    else:
        skipped = result.get('skipped', [])
        loaded = result['source_count'] - len(skipped)
        messages.success(
            request,
            f'Reloaded {result["chunk_count"]} chunks from {loaded} of '
            f'{result["source_count"]} enabled sources.',
        )
        if skipped:
            messages.warning(
                request,
                f'Partial reload: skipped {len(skipped)} source(s) that could not be loaded: '
                + '; '.join(item['title'] for item in skipped[:10])
                + ('...' if len(skipped) > 10 else ''),
            )
    return redirect('chat:knowledge_base_dashboard')


@staff_member_required
@require_GET
def knowledge_base_status_api(request):
    return JsonResponse(knowledge_base.get_knowledge_base_status())


@staff_member_required
@require_POST
def knowledge_base_clear_api(request):
    return JsonResponse(knowledge_base.clear_knowledge_base())


@staff_member_required
@require_POST
def knowledge_base_reload_api(request):
    try:
        result = knowledge_base.reload_knowledge_base()
    except knowledge_base.KnowledgeBaseError as exc:
        return JsonResponse(
            {
                'error': str(exc),
                'knowledge_base': knowledge_base.get_knowledge_base_status(),
            },
            status=(
                409
                if isinstance(exc, knowledge_base.ReloadInProgressError)
                else 500
            ),
        )
    return JsonResponse(result)


@require_GET
def knowledge_source_file(request, source_id):
    """Open an uploaded knowledge-source file; chat citations link here.

    Public because citations are shown to every chat user. Bucket storage gets
    a redirect to a fresh signed URL (browsers keep the #page=N fragment across
    the redirect); local storage streams the file directly.
    """
    source = get_object_or_404(KnowledgeSource, pk=source_id)
    if not source.uploaded_file:
        raise Http404('This source has no uploaded file.')
    if isinstance(default_storage, FileSystemStorage):
        try:
            return FileResponse(
                default_storage.open(source.uploaded_file.name, 'rb'),
                filename=os.path.basename(source.uploaded_file.name),
            )
        except FileNotFoundError as exc:
            raise Http404('The uploaded file is missing.') from exc
    return HttpResponseRedirect(default_storage.url(source.uploaded_file.name))
