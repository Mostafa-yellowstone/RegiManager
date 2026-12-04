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


class EnsureIndex(migrations.AddIndex):
    """Create a named index only when the database does not already have it.

    Migration 0192 adds these Pulse indexes, and 0199 adds them again for
    databases that lost them. Either step must succeed when the index is
    already present, which happens after a migrate that created the index
    and then failed before Django recorded the migration.
    """

    def state_forwards(self, app_label, state):
        model_state = state.models[app_label, self.model_name_lower]
        names = {index.name for index in model_state.options.get("indexes", [])}
        if self.index.name in names:
            return
        super().state_forwards(app_label, state)

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        model = to_state.apps.get_model(app_label, self.model_name)
        if not self.allow_migrate_model(schema_editor.connection.alias, model):
            return
        if index_exists(schema_editor, model._meta.db_table, self.index.name):
            return
        connection = schema_editor.connection
        sid = connection.savepoint()
        try:
            schema_editor.add_index(model, self.index)
        except (OperationalError, ProgrammingError) as exc:
            connection.savepoint_rollback(sid)
            if _already_exists(exc):
                return
            raise
        else:
            connection.savepoint_commit(sid)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        return
