"""Story 10: verify actual HTTP outcomes and statistics without provider calls."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import OperationalError
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import ChatRequestMetric
from .monitoring import (
    get_hourly_metrics, get_performance_summary, get_recent_failures, timed_call,
    get_traffic_status, group_hourly_activity,
)
from .services import GeminiError


class PerformanceCaptureTests(TestCase):
    def post_chat(self):
        return self.client.post(
            reverse('chat:send_message'),
            {'message': 'Which CPU?'}, content_type='application/json',
        )

    def test_success_retains_response_and_measures_each_stage(self):
        reply = {'reply': 'Example answer', 'sources': [], 'usage': {}}
        with (
            patch('chat.views.route_query', return_value=('factual', 'NEW', 'CPU')),
            patch('chat.views.knowledge_base.retrieve', return_value=[]) as retrieve,
            patch('chat.views.generate_reply', return_value=reply) as generate,
        ):
            response = self.post_chat()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {**reply, 'category': 'factual', 'query_type': 'NEW'})
        retrieve.assert_called_once_with('CPU', limit=20)
        generate.assert_called_once_with('Which CPU?', [], [], category='factual')
        metric = ChatRequestMetric.objects.get()
        self.assertEqual(metric.status_code, 200)
        self.assertEqual(metric.error_type, '')
        stage_total = sum((metric.routing_ms, metric.retrieval_ms, metric.generation_ms))
        self.assertGreaterEqual(metric.total_ms, stage_total)
        self.assertGreaterEqual(stage_total, 0)

    def test_provider_failures_are_recorded_without_changing_error_response(self):
        for status, kind in [(429, 'rate_limit'), (504, 'timeout'), (502, 'upstream_error')]:
            with (
                self.subTest(status=status),
                patch('chat.views.route_query', return_value=('default', 'NEW', 'CPU')),
                patch('chat.views.knowledge_base.retrieve', return_value=[]),
                patch('chat.views.generate_reply', side_effect=GeminiError('provider failure', status=status)),
            ):
                response = self.post_chat()
                metric = ChatRequestMetric.objects.first()
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json(), {'error': 'provider failure'})
                self.assertEqual(metric.error_type, kind)
                self.assertIsNotNone(metric.generation_ms)
        self.assertEqual(ChatRequestMetric.objects.count(), 3)

    def test_unexpected_routing_or_retrieval_errors_are_recorded(self):
        self.client.raise_request_exception = False
        for stage in ('routing', 'retrieval'):
            with (
                self.subTest(stage=stage),
                patch('chat.views.route_query', return_value=('default', 'NEW', 'CPU')) as route,
                patch('chat.views.knowledge_base.retrieve', return_value=[]) as retrieve,
            ):
                (route if stage == 'routing' else retrieve).side_effect = RuntimeError('private detail')
                response = self.post_chat()
                metric = ChatRequestMetric.objects.first()
                self.assertEqual(response.status_code, 500)
                self.assertEqual(metric.error_type, 'internal_error')
                self.assertIsNotNone(getattr(metric, f'{stage}_ms'))
                self.assertIsNone(metric.generation_ms)

    def test_validation_and_early_middleware_rejections_are_recorded(self):
        self.client.post(reverse('chat:send_message'), '{}', content_type='application/json')
        self.client.get(reverse('chat:send_message'))
        Client(enforce_csrf_checks=True).post(reverse('chat:send_message'), {})
        self.assertEqual(
            set(ChatRequestMetric.objects.values_list('status_code', flat=True)),
            {400, 403, 405},
        )
        self.assertFalse(ChatRequestMetric.objects.exclude(routing_ms=None).exists())

    def test_other_pages_are_not_measured(self):
        self.client.get(reverse('chat:index'))
        self.assertFalse(ChatRequestMetric.objects.exists())

    def test_database_metrics_failure_does_not_change_chat_response(self):
        with patch('chat.monitoring.ChatRequestMetric.objects.create', side_effect=OperationalError('unavailable')):
            with self.assertLogs('chat.monitoring', level='WARNING'):
                response = self.client.get(reverse('chat:send_message'))
        self.assertEqual(response.status_code, 405)

    def test_stage_timer_uses_milliseconds(self):
        request = RequestFactory().get('/')
        request._chat_metric = {}
        with patch('chat.monitoring.perf_counter', side_effect=[1.0, 1.25]):
            result = timed_call(request, 'routing', lambda: 'result')
        self.assertEqual(result, 'result')
        self.assertEqual(request._chat_metric['routing_ms'], 250)


@override_settings(CHAT_SLOW_REQUEST_MS=500)
class PerformanceSummaryTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 1, 18, 30, tzinfo=UTC)

    def add_metric(self, status, duration, **kwargs):
        return ChatRequestMetric.objects.create(
            started_at=kwargs.pop('started_at', self.now - timedelta(minutes=10)),
            status_code=status, total_ms=duration, **kwargs,
        )

    def test_summary_window_rates_percentile_and_missing_stage_values(self):
        self.add_metric(200, 100, routing_ms=10)
        self.add_metric(200, 300)
        self.add_metric(429, 500)
        self.add_metric(504, 1100, routing_ms=20)
        self.add_metric(400, 50)
        self.add_metric(500, 5000, started_at=self.now - timedelta(hours=25))
        summary = get_performance_summary(now=self.now)
        self.assertEqual(summary['request_count'], 5)
        self.assertEqual(summary['success_rate'], 40)
        self.assertEqual(summary['failure_rate'], 40)
        self.assertEqual(summary['client_error_count'], 1)
        self.assertEqual(summary['average_ms'], 410)
        self.assertEqual(summary['p95_ms'], 1100)
        self.assertEqual(summary['slow_count'], 1)
        self.assertEqual(summary['average_routing_ms'], 15)
        self.assertIsNone(summary['average_generation_ms'])
        self.assertEqual(len(get_recent_failures(now=self.now)), 2)

    def test_hourly_counts_include_empty_buckets_and_match_summary(self):
        self.add_metric(200, 100)
        self.add_metric(504, 200, started_at=self.now - timedelta(hours=23))
        hours = get_hourly_metrics(now=self.now)
        self.assertEqual(len(hours), 25)
        self.assertEqual(sum(row['request_count'] for row in hours), 2)
        self.assertEqual(sum(row['failure_count'] for row in hours), 1)
        self.assertEqual(sum(row['request_count'] == 0 for row in hours), 23)

    def test_empty_window_has_no_misleading_zero_latency(self):
        summary = get_performance_summary(now=self.now)
        self.assertEqual(summary['request_count'], 0)
        self.assertIsNone(summary['success_rate'])
        self.assertIsNone(summary['average_ms'])
        self.assertIsNone(summary['p95_ms'])

    def test_idle_groups_preserve_rows_and_do_not_hide_active_hours(self):
        self.add_metric(200, 100, started_at=self.now - timedelta(hours=12))
        rows = get_hourly_metrics(now=self.now)
        groups = group_hourly_activity(rows)
        self.assertEqual([group['idle'] for group in groups], [True, False, True])
        self.assertEqual([row for group in groups for row in group['rows']], rows)
        self.assertEqual(groups[1]['hour_count'], 1)
        self.assertEqual(group_hourly_activity([]), [])


@override_settings(CHAT_SLOW_REQUEST_MS=1000, CHAT_TRAFFIC_WARNING_RPM=10, CHAT_TRAFFIC_CRITICAL_RPM=30)
class TrafficIndicatorTests(TestCase):
    def setUp(self):
        self.now = timezone.now()

    def seed(self, count, failures=0, duration=100):
        ChatRequestMetric.objects.bulk_create([
            ChatRequestMetric(
                started_at=self.now - timedelta(minutes=1), total_ms=duration,
                status_code=504 if index < failures else 200,
            ) for index in range(count)
        ])

    def test_idle_is_explicit_and_old_requests_are_excluded(self):
        ChatRequestMetric.objects.create(
            started_at=self.now - timedelta(minutes=6), total_ms=5000, status_code=504,
        )
        traffic = get_traffic_status(now=self.now)
        self.assertEqual(traffic['level'], 'green')
        self.assertEqual(traffic['message'], 'No recent requests.')
        self.assertIsNone(traffic['p95_ms'])

    def test_volume_boundaries_and_configurable_thresholds(self):
        for count, level in [(1, 'green'), (50, 'yellow'), (150, 'red')]:
            with self.subTest(count=count):
                ChatRequestMetric.objects.all().delete()
                self.seed(count)
                self.assertEqual(get_traffic_status(now=self.now)['level'], level)
        with self.settings(CHAT_TRAFFIC_WARNING_RPM=40, CHAT_TRAFFIC_CRITICAL_RPM=50):
            self.assertEqual(get_traffic_status(now=self.now)['level'], 'green')

    def test_failure_rate_and_latency_can_raise_level_despite_low_volume(self):
        for count, failures, duration, level in [
            (20, 1, 100, 'yellow'), (20, 4, 100, 'red'),
            (1, 0, 1001, 'yellow'), (1, 0, 2001, 'red'),
        ]:
            with self.subTest(failures=failures, duration=duration):
                ChatRequestMetric.objects.all().delete()
                self.seed(count, failures=failures, duration=duration)
                self.assertEqual(get_traffic_status(now=self.now)['level'], level)


class PerformanceDashboardTests(TestCase):
    def test_admin_home_links_to_monitoring_and_keeps_existing_app_list(self):
        user = get_user_model().objects.create_superuser('admin', password='test-password')
        self.client.force_login(user)
        response = self.client.get(reverse('admin:index'))
        self.assertContains(response, 'System monitoring')
        self.assertContains(response, reverse('chat:performance_dashboard'))
        self.assertContains(response, reverse('admin:chat_knowledgesource_changelist'))

    def test_dashboard_and_api_reject_anonymous_and_nonstaff_users(self):
        user = get_user_model().objects.create_user('user')
        for logged_in in (False, True):
            if logged_in:
                self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('chat:performance_dashboard')).status_code, 302)
            self.assertEqual(self.client.get(reverse('chat:performance_api')).status_code, 403)

    def test_staff_sees_empty_state_then_metrics_and_json(self):
        user = get_user_model().objects.create_user('staff', is_staff=True)
        self.client.force_login(user)
        response = self.client.get(reverse('chat:performance_dashboard'))
        self.assertContains(response, 'No chat requests recorded')
        self.assertContains(response, 'traffic-green')
        self.assertContains(response, '25 idle hours')
        ChatRequestMetric.objects.create(
            started_at=timezone.now(), total_ms=1234, status_code=504, error_type='timeout',
        )
        response = self.client.get(reverse('chat:performance_dashboard'))
        self.assertContains(response, 'timeout')
        self.assertContains(response, '1234 ms')
        data = self.client.get(reverse('chat:performance_api')).json()
        self.assertEqual(data['summary']['failure_count'], 1)
        self.assertEqual(data['recent_failures'][0]['error_type'], 'timeout')
        self.assertEqual(data['traffic']['level'], 'red')
        self.assertEqual(sum(row['request_count'] for row in data['hourly_metrics']), 1)
        self.assertEqual(ChatRequestMetric.objects.count(), 1)
