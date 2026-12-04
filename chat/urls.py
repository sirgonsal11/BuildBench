from django.urls import path

from . import views
from . import monitoring_views

app_name = 'chat'

urlpatterns = [
    path('system-performance/', monitoring_views.performance_dashboard, name='performance_dashboard'),
    path('api/admin/performance/', monitoring_views.performance_api, name='performance_api'),
    path('', views.index, name='index'),
    path('topics/', views.topics, name='topics'),
    path('build/', views.build_form, name='build_form'),
    path('build/guide/', views.assembly_guide, name='assembly_guide'),
    path('api/chat/', views.send_message, name='send_message'),
    path('usage-logs/', views.usage_logs, name='usage_logs'),
    path('usage-logs/<int:log_id>/delete/', views.usage_log_delete, name='usage_log_delete'),
    path('usage-logs/clear/', views.usage_logs_clear, name='usage_logs_clear'),
    path(
        'knowledge-base/',
        views.knowledge_base_dashboard,
        name='knowledge_base_dashboard',
    ),
    path(
        'knowledge-base/clear/',
        views.knowledge_base_clear,
        name='knowledge_base_clear',
    ),
    path(
        'knowledge-base/reload/',
        views.knowledge_base_reload,
        name='knowledge_base_reload',
    ),
    path(
        'api/admin/knowledge-base/status/',
        views.knowledge_base_status_api,
        name='knowledge_base_status_api',
    ),
    path(
        'api/admin/knowledge-base/clear/',
        views.knowledge_base_clear_api,
        name='knowledge_base_clear_api',
    ),
    path(
        'api/admin/knowledge-base/reload/',
        views.knowledge_base_reload_api,
        name='knowledge_base_reload_api',
    ),
    path(
        'knowledge-sources/<int:source_id>/file/',
        views.knowledge_source_file,
        name='knowledge_source_file',
    ),
]
