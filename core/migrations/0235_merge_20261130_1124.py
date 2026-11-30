# Server-created merge name. Keep as a no-op after 0233 so both names resolve.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0233_organization_backup_settings"),
    ]

    operations = []
