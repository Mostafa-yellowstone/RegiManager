"""Migration helpers that tolerate an index the database already has."""

from django.db import migrations
from django.db.utils import OperationalError, ProgrammingError


def _already_exists(exc):
    message = str(exc).lower()
    return "already exists" in message or "duplicate" in message


def index_exists(schema_editor, table_name, index_name):
    """True when this index name is already in the database catalog.

    SQLite's constraint introspection skips some indexes, then a later
    CREATE INDEX fails with "index ... already exists". Ask the catalog
    by name before trusting that introspection.
    """
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        if connection.vendor == "sqlite":
            cursor.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = %s",
                [index_name],
            )
            return cursor.fetchone() is not None
        if connection.vendor == "postgresql":
            cursor.execute(
                "SELECT 1 FROM pg_indexes WHERE indexname = %s",
                [index_name],
            )
            return cursor.fetchone() is not None
        try:
            constraints = connection.introspection.get_constraints(cursor, table_name)
        except Exception:
            return False
    return index_name in constraints


def _index_already_in_state(operation, app_label, state):
    model_state = state.models[app_label, operation.model_name_lower]
    names = {index.name for index in model_state.options.get("indexes", [])}
    return operation.index.name in names


def add_index_if_missing(operation, app_label, schema_editor, from_state, to_state):
    """Create operation.index unless this database already has that name."""
    model = to_state.apps.get_model(app_label, operation.model_name)
    if not operation.allow_migrate_model(schema_editor.connection.alias, model):
        return
    if index_exists(schema_editor, model._meta.db_table, operation.index.name):
        return
    connection = schema_editor.connection
    sid = connection.savepoint()
    try:
        schema_editor.add_index(model, operation.index)
    except (OperationalError, ProgrammingError) as exc:
        connection.savepoint_rollback(sid)
        if _already_exists(exc):
            return
        raise
    else:
        connection.savepoint_commit(sid)


_installed = False


def install_idempotent_add_index():
    """Make Django's AddIndex skip an index the database already has.

    The server has an untracked migration,
    0239_alter_dailypaymenttransaction_payment_method_and_more, that is not
    in git. It uses Django's stock AddIndex and crashes with
    "index core_banktx_acct_date_idx already exists". Patching the operation
    covers that file and any later migration that tries the same CREATE INDEX.
    """
    global _installed
    if _installed:
        return
    from django.db.migrations.operations.models import AddIndex

    original_state_forwards = AddIndex.state_forwards

    def state_forwards(self, app_label, state):
        if _index_already_in_state(self, app_label, state):
            return
        original_state_forwards(self, app_label, state)

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        add_index_if_missing(self, app_label, schema_editor, from_state, to_state)

    AddIndex.state_forwards = state_forwards
    AddIndex.database_forwards = database_forwards
    _installed = True


class EnsureIndex(migrations.AddIndex):
    """Create a named index only when the database does not already have it.

    Migration 0192 adds these Pulse indexes, and 0199 adds them again for
    databases that lost them. Either step must succeed when the index is
    already present, which happens after a migrate that created the index
    and then failed before Django recorded the migration.
    """

    def state_forwards(self, app_label, state):
        if _index_already_in_state(self, app_label, state):
            return
        super().state_forwards(app_label, state)

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        add_index_if_missing(self, app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        return
