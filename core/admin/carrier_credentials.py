from django import forms
from django.contrib import admin

from django.contrib import messages

from ..carrier_credentials_models import CarrierCredential, CarrierCredentialLog
from ..quote_engine_models import RunnerDevice


class CarrierCredentialForm(forms.ModelForm):
    new_password = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        help_text="Write-only. Leave empty to keep the saved password.",
    )

    class Meta:
        model = CarrierCredential
        exclude = ("password_enc", "consecutive_failures", "last_checked_at", "last_error")

    def clean(self):
        data = super().clean()
        if data.get("enabled") and not (data.get("new_password") or data.get("password_on_runner") or (self.instance and self.instance.has_password())):
            raise forms.ValidationError("Cannot enable a login that has no password saved.")
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self.cleaned_data.get("new_password"):
            obj.set_password(self.cleaned_data["new_password"])
            obj.consecutive_failures = 0
        if commit:
            obj.save()
        return obj


class LogInline(admin.TabularInline):
    model = CarrierCredentialLog
    extra = 0
    can_delete = False
    readonly_fields = ("action", "actor", "detail", "created_at")
    max_num = 0

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(CarrierCredential)
class CarrierCredentialAdmin(admin.ModelAdmin):
    form = CarrierCredentialForm
    list_display = ("carrier_key", "line", "label", "organization", "otp_email", "enabled", "status", "password_saved", "last_checked_at")
    list_filter = ("enabled", "status", "line", "carrier_key", "organization")
    search_fields = ("carrier_key", "label", "username")
    readonly_fields = ("last_checked_at", "last_error", "consecutive_failures")
    inlines = [LogInline]
    actions = ["enable_selected", "disable_selected"]

    @admin.display(boolean=True, description="Password saved")
    def password_saved(self, obj):
        return obj.has_password()

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        CarrierCredentialLog.objects.create(
            credential=obj, action="updated" if change else "created", actor=str(request.user)[:100],
            detail="password changed" if form.cleaned_data.get("new_password") else "",
        )

    @admin.action(description="Enable selected logins")
    def enable_selected(self, request, qs):
        for c in qs.exclude(password_enc=""):
            c.enabled = True
            c.save(update_fields=["enabled", "updated_at"])
            CarrierCredentialLog.objects.create(credential=c, action="enabled", actor=str(request.user)[:100])

    @admin.action(description="Disable selected logins")
    def disable_selected(self, request, qs):
        for c in qs:
            c.enabled = False
            c.save(update_fields=["enabled", "updated_at"])
            CarrierCredentialLog.objects.create(credential=c, action="disabled", actor=str(request.user)[:100])


def _token_message(token: str, request=None):
    """One click selects the whole token (a double click would stop at the first '-')."""
    from django.utils.html import format_html
    return format_html('Runner token, shown once. Click it once to select all, then copy: '
                       '<code style="user-select:all;-webkit-user-select:all;padding:4px 8px;background:#fff;color:#000;font-size:15px">{}</code> ({} characters). This device is created on: {}', token, len(token), request.build_absolute_uri("/").rstrip("/") if request else "")


@admin.register(RunnerDevice)
class RunnerDeviceAdmin(admin.ModelAdmin):
    """Create a device to get its token. The token is shown once, right after saving. Untick Enabled to cut a PC off."""

    list_display = ("name", "organization", "enabled", "last_seen_at", "created_at")
    list_filter = ("enabled",)
    readonly_fields = ("token_hash", "last_seen_at", "created_at")
    actions = ["reset_token"]

    @admin.action(description="Reset token (old one stops working, new one is shown once)")
    def reset_token(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(request, "Select exactly one device.", level=messages.ERROR)
            return
        device = queryset.get()
        messages.warning(request, _token_message(device.reset_token(), request))

    def save_model(self, request, obj, form, change):
        if not change:
            import secrets
            token = "rgr_" + secrets.token_urlsafe(32)
            obj.token_hash = RunnerDevice.hash_token(token)
            super().save_model(request, obj, form, change)
            messages.warning(request, _token_message(token, request))
            return
        super().save_model(request, obj, form, change)
