from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0243_phone_call_zoom_log"),
    ]

    operations = [
        migrations.CreateModel(
            name="AutomationService",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=80)),
                ("token_hash", models.CharField(max_length=64, unique=True)),
                ("enabled", models.BooleanField(default=True)),
                ("can_resolve", models.BooleanField(default=False)),
                ("can_enqueue", models.BooleanField(default=False)),
                ("can_read_status", models.BooleanField(default=False)),
                ("revoked_at", models.DateTimeField(blank=True, null=True)),
                ("rotated_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("organization", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="automation_services", to="core.organization")),
            ],
            options={"ordering": ["organization_id", "name"]},
        ),
        migrations.AddConstraint(
            model_name="automationservice",
            constraint=models.UniqueConstraint(fields=("organization", "name"), name="uniq_automation_service_name"),
        ),
        migrations.CreateModel(
            name="AutomationIdempotencyKey",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.CharField(max_length=80)),
                ("payload_hash", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("job", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="core.quoteenginejob")),
                ("service", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="idempotency_keys", to="core.automationservice")),
            ],
        ),
        migrations.AddConstraint(
            model_name="automationidempotencykey",
            constraint=models.UniqueConstraint(fields=("service", "key"), name="uniq_automation_idempotency_key"),
        ),
    ]
