# Kept for environments that already recorded this migration name.
# The real CreateModel lives in 0226_organization_backup_settings;
# this node is a no-op after the 0235 merge of that branch with 0232.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0235_merge_20261130_1124"),
    ]

    operations = []
