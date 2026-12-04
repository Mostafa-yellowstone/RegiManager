from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0236_quote_runner"),
    ]

    operations = [
        migrations.AddField(
            model_name="spacedocumentrecord",
            name="label",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Name shown for this document. Renaming also saves the attached file under this name.",
                max_length=200,
            ),
        ),
    ]
