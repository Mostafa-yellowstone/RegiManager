"""Pulse query indexes must survive a migrate that finds them already created."""

from django.db import connection, migrations, models
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase

from core.index_ops import EnsureIndex, index_exists, install_idempotent_add_index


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

    def test_stock_add_index_skips_an_index_the_database_already_has(self):
        install_idempotent_add_index()
        state = MigrationExecutor(connection).loader.project_state()
        operation = migrations.AddIndex(
            model_name="banktransaction",
            index=models.Index(
                fields=["bank_account", "date"],
                name="core_banktx_acct_date_idx",
            ),
        )
        editor = type("Editor", (), {"connection": connection})()
        names_before = [
            index.name
            for index in state.models["core", "banktransaction"].options["indexes"]
            if index.name == "core_banktx_acct_date_idx"
        ]
        operation.state_forwards("core", state)
        names_after = [
            index.name
            for index in state.models["core", "banktransaction"].options["indexes"]
            if index.name == "core_banktx_acct_date_idx"
        ]
        self.assertEqual(names_before, names_after)
        operation.database_forwards("core", editor, state, state)
        self.assertTrue(
            index_exists(editor, "core_banktransaction", "core_banktx_acct_date_idx")
        )
