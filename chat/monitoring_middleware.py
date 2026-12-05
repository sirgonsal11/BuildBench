"""Collect final HTTP outcomes, including errors returned before the chat view."""

from time import perf_counter

from django.urls import reverse
from django.utils import timezone

from .monitoring import classify_error, record_chat_metric


class ChatPerformanceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info != reverse('chat:send_message'):
            return self.get_response(request)

        request._chat_metric = {'started_at': timezone.now()}
        start = perf_counter()
        status_code = 500
        try:
            response = self.get_response(request)
            status_code = response.status_code
            return response
        finally:
            record_chat_metric(
                **request._chat_metric,
                total_ms=(perf_counter() - start) * 1000,
                status_code=status_code,
                error_type=classify_error(status_code) if status_code >= 400 else '',
            )
