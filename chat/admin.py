from django.contrib import admin

from .models import DocumentChunk, KnowledgeBaseState, KnowledgeSource


@admin.register(KnowledgeSource)
class KnowledgeSourceAdmin(admin.ModelAdmin):
    list_display = ('title', 'source_type', 'location', 'enabled', 'updated_at')
    list_filter = ('source_type', 'enabled')
    search_fields = ('title', 'location')


@admin.register(DocumentChunk)
class DocumentChunkAdmin(admin.ModelAdmin):
    list_display = ('source', 'position', 'created_at')
    list_filter = ('source',)
    search_fields = ('content', 'source__title')
    readonly_fields = ('source', 'position', 'content', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(KnowledgeBaseState)
class KnowledgeBaseStateAdmin(admin.ModelAdmin):
    list_display = ('status', 'generation', 'last_reloaded_at')
    readonly_fields = (
        'status',
        'generation',
        'last_reload_started_at',
        'last_reloaded_at',
        'error',
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
