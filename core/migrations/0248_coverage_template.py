from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0247_expand_legacy_field_lengths"),
    ]

    operations = [
        migrations.AddField(
            model_name="quoteautomationpolicy",
            name="coverage_template",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="quoteautomationpolicy",
            name="coverage_template_approved_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
