from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0240_clientintake_license_and_title_images"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="HqQuoteRelay",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("status", models.CharField(choices=[("checking", "Checking"), ("running", "Running"), ("stopped", "Stopped"), ("briefed", "Briefed")], default="checking", max_length=20)),
                ("blocked", models.BooleanField(default=False)),
                ("steps", models.JSONField(blank=True, default=list)),
                ("brief", models.TextField(blank=True, default="")),
                ("brief_spoken", models.BooleanField(default=False)),
                ("portal_code", models.CharField(blank=True, default="", max_length=80)),
                ("portal_name", models.CharField(blank=True, default="", max_length=80)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("actor", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="hq_quote_relays", to=settings.AUTH_USER_MODEL)),
                ("job", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="hq_quote_relays", to="core.quoteenginejob")),
                ("lead", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="hq_quote_relays", to="core.insurancequotelead")),
                ("organization", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="hq_quote_relays", to="core.organization")),
            ],
            options={
                "ordering": ["-created_at", "-id"],
                "indexes": [models.Index(fields=["organization", "created_at"], name="hq_quote_relay_org_created")],
            },
        ),
    ]
