import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0245_quote_automation_policy"),
    ]

    operations = [
        migrations.AddField(
            model_name="quoteenginejob",
            name="automatic",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="quoteautomationoutbox",
            name="ack_code",
            field=models.CharField(blank=True, default="", max_length=40),
        ),
        migrations.AddField(
            model_name="quoteautomationoutbox",
            name="attempt_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="quoteautomationoutbox",
            name="last_attempt_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="quoteautomationoutbox",
            name="lease_expires_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="quoteautomationoutbox",
            name="next_attempt_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="quoteautomationoutbox",
            name="job",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="automation_events",
                to="core.quoteenginejob",
            ),
        ),
        migrations.AddIndex(
            model_name="quoteautomationoutbox",
            index=models.Index(fields=["status", "next_attempt_at"], name="quote_auto_outbox_due"),
        ),
    ]
