from django.contrib import admin, messages

from ..models import EZPassTag, Space


def _sync_ezpass_stock(space_ids):
    """Keep catalog quantities in step after in-stock tags are removed."""
    if not space_ids:
        return
    from ..ezpass_views import _ensure_ezpass_products_in_sync

    for space in Space.objects.filter(id__in=space_ids):
        _ensure_ezpass_products_in_sync(space)


@admin.register(EZPassTag)
class EZPassTagAdmin(admin.ModelAdmin):
    list_display = (
        "tag_number",
        "status",
        "tag_type",
        "organization",
        "space",
        "customer_name",
        "plate_number",
        "created_at",
    )
    list_filter = ("status", "tag_type", "organization")
    search_fields = ("tag_number", "customer_name", "plate_number", "customer_phone")
    actions = ("remove_in_stock_tags",)

    @admin.action(description="Remove selected in-stock E-ZPass tags")
    def remove_in_stock_tags(self, request, queryset):
        in_stock = queryset.filter(status=EZPassTag.Status.IN_STOCK)
        kept = queryset.exclude(status=EZPassTag.Status.IN_STOCK).count()
        tag_count = in_stock.count()
        space_ids = list(in_stock.values_list("space_id", flat=True).distinct())
        in_stock.delete()
        _sync_ezpass_stock(space_ids)
        if tag_count:
            self.message_user(request, f"Removed {tag_count} in-stock E-ZPass tag(s).")
        else:
            self.message_user(request, "No in-stock tags were selected.", level=messages.WARNING)
        if kept:
            self.message_user(
                request,
                f"Left {kept} tag(s) that are sold, defective, or lost.",
                level=messages.WARNING,
            )

    def delete_model(self, request, obj):
        space_id = obj.space_id
        super().delete_model(request, obj)
        _sync_ezpass_stock([space_id])

    def delete_queryset(self, request, queryset):
        space_ids = list(queryset.values_list("space_id", flat=True).distinct())
        super().delete_queryset(request, queryset)
        _sync_ezpass_stock(space_ids)
