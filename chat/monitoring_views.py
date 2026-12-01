from django.contrib.admin.views.decorators import staff_member_required
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from .monitoring import (
    get_hourly_metrics, get_performance_summary, get_recent_failures,
    get_traffic_status, group_hourly_activity,
)


def _dashboard_data():
    now = timezone.now()
    return {
        'summary': get_performance_summary(now=now),
        'hourly_metrics': get_hourly_metrics(now=now),
        'recent_failures': get_recent_failures(now=now),
        'traffic': get_traffic_status(now=now),
    }


@staff_member_required
@require_GET
def performance_dashboard(request):
    data = _dashboard_data()
    data['hourly_groups'] = group_hourly_activity(data['hourly_metrics'])
    return render(request, 'chat/performance.html', data)


@require_GET
def performance_api(request):
    if not (request.user.is_active and request.user.is_staff):
        return JsonResponse({'error': 'Administrator access required.'}, status=403)
    return JsonResponse(_dashboard_data())
