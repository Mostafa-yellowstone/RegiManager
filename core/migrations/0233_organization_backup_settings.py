# Merge node (and legacy name for DBs that already recorded this migration).
# CreateModel for OrganizationBackupSettings lives in 0226_organization_backup_settings.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0226_organization_backup_settings"),
        ("core", "0232_drop_imap_otp"),
    ]

    operations = []
