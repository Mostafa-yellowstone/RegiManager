from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "RegiManager Core"

    def ready(self):
        from core.index_ops import install_idempotent_add_index

        install_idempotent_add_index()
        import core.signals  # noqa: F401
        import core.agent_portal_signals  # noqa: F401
        from core.quote_engine.adapters.progressive_wiring import install
        install()
