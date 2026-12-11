from django.contrib import admin

from ..voice_models import PhoneCall


@admin.register(PhoneCall)
class PhoneCallAdmin(admin.ModelAdmin):
    list_display = ("id", "organization", "caller_digits", "intent", "outcome", "zoom_result", "duration_seconds", "client", "task", "created_at")
    list_filter = ("organization", "intent", "outcome")
    search_fields = ("caller_digits", "caller_number", "zoom_call_id", "client__first_name", "client__last_name")
    raw_id_fields = ("client", "intake", "task", "note")
