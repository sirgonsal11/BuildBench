"""Performance collection and statistics shared by the dashboard and future logs."""

import logging
import math
from datetime import UTC, timedelta
from time import perf_counter

from django.conf import settings
from django.db.models import Avg, Count, Q
from django.db.models.functions import TruncHour
from django.utils import timezone

from .models import ChatRequestMetric

logger = logging.getLogger(__name__)
FAILURES = Q(status_code=429) | Q(status_code__gte=500)
CLIENT_ERRORS = Q(status_code__gte=400, status_code__lt=500) & ~Q(status_code=429)
SUCCESS = Q(status_code__gte=200, status_code__lt=300)
STAGES = ('routing', 'retrieval', 'generation')


def classify_error(status_code):
    return {
        429: 'rate_limit',
        502: 'upstream_error',
        503: 'service_unavailable',
        504: 'timeout',
    }.get(status_code, 'internal_error' if status_code >= 500 else 'client_error')


def timed_call(request, stage, function, *args, **kwargs):
    """Measure one existing call without changing its return value or exception."""
    start = perf_counter()
    try:
        return function(*args, **kwargs)
    finally:
        metric = getattr(request, '_chat_metric', None)
        if metric is not None:
            metric[f'{stage}_ms'] = (perf_counter() - start) * 1000


def record_chat_metric(**values):
    """Best-effort persistence; a metrics outage must not break chat responses."""
    try:
        ChatRequestMetric.objects.create(**values)
    except Exception:
        # Don't expose response bodies, credentials, or database connection strings.
        logger.warning('Could not persist chat performance metric.')


def _window(now):
    return ChatRequestMetric.objects.filter(
        started_at__gte=now - timedelta(hours=24), started_at__lte=now,
    )


def get_performance_summary(*, now=None):
    now = now or timezone.now()
    metrics = _window(now)
    threshold_ms = settings.CHAT_SLOW_REQUEST_MS
    summary = metrics.aggregate(
        request_count=Count('pk'),
        success_count=Count('pk', filter=SUCCESS),
        failure_count=Count('pk', filter=FAILURES),
        client_error_count=Count('pk', filter=CLIENT_ERRORS),
        slow_count=Count('pk', filter=Q(total_ms__gt=threshold_ms)),
        average_ms=Avg('total_ms'),
        **{f'average_{stage}_ms': Avg(f'{stage}_ms') for stage in STAGES},
    )
    count = summary['request_count']
    for kind in ('success', 'failure'):
        summary[f'{kind}_rate'] = (
            round(summary[f'{kind}_count'] / count * 100, 2) if count else None
        )
    # Nearest-rank percentile, selecting just one row instead of loading all timings.
    summary['p95_ms'] = (
        metrics.order_by('total_ms', 'pk').values_list('total_ms', flat=True)[
            math.ceil(count * 0.95) - 1
        ] if count else None
    )
    summary.update(window_hours=24, slow_threshold_ms=threshold_ms, generated_at=now)
    return summary


def get_hourly_metrics(*, now=None):
    now = now or timezone.now()
    buckets = {
        row['hour']: row for row in _window(now).order_by().annotate(
            hour=TruncHour('started_at', tzinfo=UTC),
        ).values('hour').annotate(
            request_count=Count('pk'),
            failure_count=Count('pk', filter=FAILURES),
            client_error_count=Count('pk', filter=CLIENT_ERRORS),
            average_ms=Avg('total_ms'),
        )
    }
    # Include partial first and current hours; these sum to the same 24h window.
    hour = (now - timedelta(hours=24)).astimezone(UTC).replace(
        minute=0, second=0, microsecond=0,
    )
    end = now.astimezone(UTC).replace(
        minute=0, second=0, microsecond=0,
    )
    result = []
    while hour <= end:
        result.append(buckets.get(hour, {
            'hour': hour, 'request_count': 0, 'failure_count': 0,
            'client_error_count': 0, 'average_ms': None,
        }))
        hour += timedelta(hours=1)
    return result


def get_recent_failures(*, now=None):
    now = now or timezone.now()
    return list(_window(now).filter(FAILURES).values(
        'request_id', 'started_at', 'total_ms', 'status_code', 'error_type',
    )[:20])


def group_hourly_activity(rows):
    """Group consecutive idle hours for presentation; keep every underlying row."""
    groups = []
    for row in rows:
        idle = row['request_count'] == 0
        if not groups or groups[-1]['idle'] != idle:
            groups.append({'idle': idle, 'rows': []})
        groups[-1]['rows'].append(row)
    for group in groups:
        group['start'] = group['rows'][0]['hour']
        group['end'] = group['rows'][-1]['hour']
        group['hour_count'] = len(group['rows'])
    return groups


def get_traffic_status(*, now=None):
    """Approximate recent traffic/health, not a live concurrency measurement."""
    now = now or timezone.now()
    minutes = 5
    metrics = ChatRequestMetric.objects.filter(
        started_at__gte=now - timedelta(minutes=minutes), started_at__lte=now,
    )
    counts = metrics.aggregate(request_count=Count('pk'), failure_count=Count('pk', filter=FAILURES))
    count = counts['request_count']
    rpm = count / minutes
    failure_rate = counts['failure_count'] / count * 100 if count else 0
    p95 = (
        metrics.order_by('total_ms', 'pk').values_list('total_ms', flat=True)[
            math.ceil(count * 0.95) - 1
        ] if count else None
    )
    warning_rpm = settings.CHAT_TRAFFIC_WARNING_RPM
    critical_rpm = settings.CHAT_TRAFFIC_CRITICAL_RPM
    target = settings.CHAT_SLOW_REQUEST_MS
    level = 'green'
    reasons = []
    if rpm >= critical_rpm or failure_rate >= 20 or (p95 is not None and p95 > 2 * target):
        level = 'red'
    elif rpm >= warning_rpm or failure_rate >= 5 or (p95 is not None and p95 > target):
        level = 'yellow'
    if rpm >= warning_rpm:
        reasons.append('High request volume')
    if failure_rate >= 5:
        reasons.append('System failures detected')
    if p95 is not None and p95 > target:
        reasons.append('Response time above target')
    return {
        **counts,
        'level': level,
        'label': {'green': 'Normal', 'yellow': 'Elevated', 'red': 'High / degraded'}[level],
        'message': '; '.join(reasons) if reasons else (
            'Recent requests are within thresholds.' if count else 'No recent requests.'
        ),
        'window_minutes': minutes,
        'requests_per_minute': round(rpm, 2),
        'failure_rate': round(failure_rate, 2),
        'p95_ms': p95,
        'warning_rpm': warning_rpm,
        'critical_rpm': critical_rpm,
        'slow_threshold_ms': target,
        'critical_latency_ms': 2 * target,
    }
