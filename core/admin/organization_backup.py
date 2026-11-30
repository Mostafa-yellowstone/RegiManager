from django.contrib import admin

from ..models import OrganizationBackupSettings


@admin.register(OrganizationBackupSettings)
class OrganizationBackupSettingsAdmin(admin.ModelAdmin):
    list_display = (
        "organization",
        "enabled",
        "schedule_hour",
        "last_status",
        "last_finished_at",
        "destination_path",
    )
    list_filter = ("enabled", "last_status")
    search_fields = ("organization__name", "destination_path")
    readonly_fields = (
        "last_started_at",
        "last_finished_at",
        "last_status",
        "last_error",
        "last_bytes",
        "last_file_count",
        "updated_at",
    )
