import uuid

from django.db import models


class ChatRequestMetric(models.Model):
    """Content-free performance record, independent of indexed knowledge."""

    request_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    started_at = models.DateTimeField(db_index=True)
    total_ms = models.FloatField()
    routing_ms = models.FloatField(null=True, blank=True)
    retrieval_ms = models.FloatField(null=True, blank=True)
    generation_ms = models.FloatField(null=True, blank=True)
    status_code = models.PositiveSmallIntegerField()
    error_type = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ['-started_at', '-pk']


class KnowledgeSource(models.Model):
    """A developer-maintained document that can be loaded into the knowledge base."""

    title = models.CharField(max_length=200)
    source_type = models.CharField(max_length=50, default='web')
    location = models.CharField(max_length=1000)
    uploaded_file = models.FileField(upload_to="knowledge_sources/", blank=True)
    description = models.CharField(
        max_length=300,
        blank=True,
        help_text='One line shown to users on the topics page: what questions this source can answer.',
    )
    configuration = models.JSONField(default=dict, blank=True)
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['title', 'source_type', 'location']
        constraints = [
            models.UniqueConstraint(
                fields=['source_type', 'location'],
                name='unique_knowledge_source_location',
            ),
        ]

    def __str__(self):
        return self.title


class DocumentChunk(models.Model):
    """A searchable piece of a loaded knowledge source."""

    source = models.ForeignKey(
        KnowledgeSource,
        on_delete=models.CASCADE,
        related_name='chunks',
    )
    position = models.PositiveIntegerField()
    content = models.TextField()
    citation_url = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['source_id', 'position']
        constraints = [
            models.UniqueConstraint(
                fields=['source', 'position'],
                name='unique_chunk_position_per_source',
            ),
        ]

    def __str__(self):
        return f'{self.source} — chunk {self.position}'


class KnowledgeBaseState(models.Model):
    """Singleton record describing the latest knowledge-base operation."""

    class Status(models.TextChoices):
        EMPTY = 'empty', 'Empty'
        LOADING = 'loading', 'Loading'
        READY = 'ready', 'Ready'
        ERROR = 'error', 'Error'

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.EMPTY,
    )
    generation = models.PositiveIntegerField(default=0)
    last_reload_started_at = models.DateTimeField(null=True, blank=True)
    last_reloaded_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)

    def __str__(self):
        return f'Knowledge base: {self.get_status_display()}'


class UsageLog(models.Model):
    """Metadata for one validated chatbot question and its response."""

    class Outcome(models.TextChoices):
        SUCCESS = 'success', 'Success'
        FAILED = 'failed', 'Failed'
        NOT_COVERED = 'not_covered', 'Not covered'

    question = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    response_time_seconds = models.DecimalField(max_digits=12, decimal_places=3)
    outcome = models.CharField(max_length=16, choices=Outcome.choices, default=Outcome.FAILED)
    status_code = models.PositiveSmallIntegerField()
    input_tokens = models.PositiveIntegerField(null=True, blank=True)
    output_tokens = models.PositiveIntegerField(null=True, blank=True)
    response = models.TextField(blank=True)
    citations = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']

    def __str__(self):
        return f'Usage log {self.pk} ({self.created_at})'
