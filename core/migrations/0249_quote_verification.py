from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0248_coverage_template"),
    ]

    operations = [
        migrations.AddField(
            model_name="quoteenginejob",
            name="otp_verification_requested_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="quoteenginejob",
            name="otp_verification_used_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
