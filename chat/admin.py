from django.conf import settings
from django.contrib import admin
from django.utils.html import format_html

from .models import DocumentChunk, KnowledgeBaseState, KnowledgeSource
from urllib.error import HTTPError
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from django import forms
from . import knowledge_base

class KnowledgeSourceAdminForm(forms.ModelForm):
    class Meta:
        model = KnowledgeSource
        fields = "__all__"

    def clean_uploaded_file(self):
        uploaded = self.cleaned_data.get("uploaded_file")
        if not uploaded or "uploaded_file" not in self.changed_data:
            return uploaded

        if settings.UPLOADS_NEED_BUCKET:
            raise forms.ValidationError(
                "File uploads aren't configured on this deployment. Set "
                "AWS_STORAGE_BUCKET_NAME and its credentials (see the README)."
            )

        if self.cleaned_data.get("source_type") != "pdf":
            return uploaded

        limit = settings.MAX_PDF_UPLOAD_BYTES
        if uploaded.size > limit:
            raise forms.ValidationError(
                f"Choose a PDF no larger than {limit / (1024 * 1024):g} MiB."
            )

        if not uploaded.name.lower().endswith(".pdf"):
            raise forms.ValidationError("Choose a file with a .pdf extension.")

        try:
            uploaded.seek(0)
            reader = PdfReader(uploaded)
            if reader.is_encrypted:
                raise forms.ValidationError("Upload a PDF without password protection.")
            if len(reader.pages) == 0:
                raise forms.ValidationError("Choose a PDF with at least one page.")
        except (PdfReadError, ValueError, OSError) as error:
            raise forms.ValidationError("Choose a readable PDF file.") from error
        finally:
            uploaded.seek(0)

        return uploaded

    def clean(self):
        data = super().clean()
        if not data.get("enabled"):
            return data

        source_type = data.get("source_type")
        if source_type == "pdf" and not data.get("uploaded_file"):
            if "uploaded_file" not in self.errors:
                self.add_error("uploaded_file", "Choose a PDF file to upload.")
            return data

        url = data.get("location")
        needs_url_check = self.instance._state.adding or any(
            field in self.changed_data
            for field in ("location", "source_type", "enabled")
        )
        if source_type == "web" and url and needs_url_check:
            try:
                knowledge_base.fetch_source_text(url)
            except HTTPError as error:
                if error.code == 403:
                    message = format_html(
                        "{}<br>{} <strong>or</strong> {}<br>{}",
                        "This site blocked Buildbench from reading the article (403).",
                        "You can use a different article",
                        "upload a PDF instead.",
                        "To upload the PDF, set Source type to pdf, keep the original URL "
                        "in Location, then click Choose File and save.",
                    )
                else:
                    message = f"The website returned HTTP {error.code}."
                self.add_error("location", message)
            except knowledge_base.HumanVerificationRequired as error:
                self.add_error("location", str(error))
            except (OSError, ValueError, knowledge_base.KnowledgeBaseError):
                self.add_error("location", "Could not read an article from this URL.")

        return data
    
@admin.register(KnowledgeSource)
class KnowledgeSourceAdmin(admin.ModelAdmin):
    list_display = ('title', 'source_type', 'location', 'enabled', 'updated_at')
    list_filter = ('source_type', 'enabled')
    search_fields = ('title', 'location')
    form = KnowledgeSourceAdminForm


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
