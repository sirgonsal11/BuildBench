import json

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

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

    message = str(payload.get('message', '')).strip()
    if not message:
        return JsonResponse({'error': 'Message cannot be empty.'}, status=400)
    if len(message) > MAX_MESSAGE_LENGTH:
        return JsonResponse(
            {'error': f'Message must be under {MAX_MESSAGE_LENGTH} characters.'},
            status=400,
        )

    return JsonResponse(generate_reply(message, payload.get('history')))
