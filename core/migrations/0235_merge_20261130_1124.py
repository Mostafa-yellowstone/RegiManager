# Applied on production as the merge of backup-settings + quote/IMAP branch.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0226_organization_backup_settings"),
        ("core", "0232_drop_imap_otp"),
    ]

    operations = []
