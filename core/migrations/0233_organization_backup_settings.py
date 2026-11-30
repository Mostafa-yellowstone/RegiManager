# No-op leaf for environments that still expect this migration name.
# Real CreateModel is in 0226_organization_backup_settings; merge is 0235.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0235_merge_20261130_1124"),
    ]

    operations = []
