import json
import os

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.files.storage import FileSystemStorage, default_storage
from django.http import FileResponse, Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from . import knowledge_base
from .models import KnowledgeSource
from .services import generate_reply

MAX_MESSAGE_LENGTH = 2000

SUGGESTIONS = [
    'What GPU fits a $1,200 build for 1440p gaming?',
    'Is a 650W PSU enough for an RTX 4070 and a Ryzen 7?',
    'DDR4 or DDR5 for a new AM5 build?',
    'My PC powers on but shows no display. What should I check?',
]


@require_GET
def index(request):
    return render(request, 'chat/index.html', {'suggestions': SUGGESTIONS})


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

    return JsonResponse(generate_reply(message, payload.get('history')))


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
        messages.success(
            request,
            f'Reloaded {result["chunk_count"]} chunks from '
            f'{result["source_count"]} enabled sources.',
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
