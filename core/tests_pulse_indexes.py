"""Pulse query indexes must survive a migrate that finds them already created."""

from django.db import connection, models
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase

from core.index_ops import EnsureIndex, index_exists


class PulseIndexMigrationTests(TestCase):
    def test_ensure_index_leaves_an_existing_bank_transaction_index_alone(self):
        state = MigrationExecutor(connection).loader.project_state()
        operation = EnsureIndex(
            model_name="banktransaction",
            index=models.Index(
                fields=["bank_account", "date"],
                name="core_banktx_acct_date_idx",
            ),
        )
        editor = type("Editor", (), {"connection": connection})()
        self.assertTrue(
            index_exists(editor, "core_banktransaction", "core_banktx_acct_date_idx")
        )
        operation.database_forwards("core", editor, state, state)
        self.assertTrue(
            index_exists(editor, "core_banktransaction", "core_banktx_acct_date_idx")
        )
