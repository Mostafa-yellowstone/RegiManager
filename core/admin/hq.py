from django.contrib import admin

from ..hq_models import (
    HqAgentTurn,
    HqDepartment,
    HqDepartmentMembership,
    HqFoundationEvent,
    HqOfficeSettings,
    HqWorkforceMember,
    HqWorkforceRole,
)


class HqValidatedAdmin(admin.ModelAdmin):
    def save_model(self, request, obj, form, change):
        obj.full_clean()
        super().save_model(request, obj, form, change)


@admin.register(HqOfficeSettings)
class HqOfficeSettingsAdmin(HqValidatedAdmin):
    list_display = ("organization", "ai_paused", "provider", "updated_at")
    list_filter = ("ai_paused", "provider")


@admin.register(HqDepartment)
class HqDepartmentAdmin(HqValidatedAdmin):
    list_display = ("code", "name", "organization", "manager_membership", "is_active", "display_order")
    list_filter = ("organization", "is_active")
    search_fields = ("name", "code", "organization__name")


@admin.register(HqDepartmentMembership)
class HqDepartmentMembershipAdmin(HqValidatedAdmin):
    list_display = ("job_title", "department", "organization_membership", "employment_status", "is_active")
    list_filter = ("organization", "employment_status", "is_active")
    search_fields = ("job_title", "organization_membership__user__username")


@admin.register(HqWorkforceRole)
class HqWorkforceRoleAdmin(HqValidatedAdmin):
    list_display = ("title", "code", "department", "autonomy", "is_active", "organization")
    list_filter = ("organization", "autonomy", "is_active")
    search_fields = ("title", "code")


@admin.register(HqWorkforceMember)
class HqWorkforceMemberAdmin(HqValidatedAdmin):
    list_display = ("display_name", "kind", "department", "role", "is_active", "organization", "id")
    list_filter = ("organization", "kind", "is_active", "department")
    search_fields = ("display_name", "role__title", "department__name")


@admin.register(HqAgentTurn)
class HqAgentTurnAdmin(admin.ModelAdmin):
    list_display = ("member", "status", "actor", "created_at", "organization")
    list_filter = ("status", "organization")
    search_fields = ("request_text", "response_text", "member__display_name")
    readonly_fields = ("organization", "member", "actor", "request_text", "response_text", "status", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(HqFoundationEvent)
class HqFoundationEventAdmin(admin.ModelAdmin):
    list_display = ("event_type", "organization", "actor", "created_at")
    list_filter = ("event_type", "organization")
    readonly_fields = ("organization", "actor", "event_type", "payload", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
