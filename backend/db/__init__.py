"""Database models, session helpers, migrations, and repositories.

Model classes are imported eagerly because Alembic needs one canonical
metadata registry.  Session and repository helpers are resolved lazily so
``backend.storage`` can re-export the models without an import cycle during
the compatibility transition.
"""

from .models import (
    Account,
    Asset,
    AuthSession,
    Base,
    GenerationHistory,
    MAX_ID_LENGTH,
    MODEL_BY_NAME,
    SCHEMA_VERSION,
    SchemaMigration,
    Sub2APIImportJob,
    Sub2APIServer,
    ThreeDJob,
    TimestampMixin,
    UsageEvent,
    User,
    Work,
    utc_now,
)


_LAZY_EXPORTS = {
    "DatabaseSession": (".session", "DatabaseSession"),
    "create_database": (".session", "create_database"),
    "session_scope": (".session", "session_scope"),
    "ALEMBIC_HEAD": (".migrations", "ALEMBIC_HEAD"),
    "assert_current": (".migrations", "assert_current"),
    "check": (".migrations", "check"),
    "migrate_legacy_json": (".migrations", "migrate_legacy_json"),
    "upgrade": (".migrations", "upgrade"),
    "AccountRepository": (".repositories", "AccountRepository"),
    "AssetRepository": (".repositories", "AssetRepository"),
    "HistoryRepository": (".repositories", "HistoryRepository"),
    "JobRepository": (".repositories", "JobRepository"),
    "UserRepository": (".repositories", "UserRepository"),
    "WorkRepository": (".repositories", "WorkRepository"),
    "Sub2APIRepository": (".repositories", "Sub2APIRepository"),
}


def __getattr__(name: str):
    """Load compatibility exports only when a caller asks for them."""

    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(name)
    import importlib

    module = importlib.import_module(target[0], __name__)
    value = getattr(module, target[1])
    globals()[name] = value
    return value


__all__ = [
    "Account",
    "Asset",
    "AuthSession",
    "Base",
    "GenerationHistory",
    "MAX_ID_LENGTH",
    "MODEL_BY_NAME",
    "SCHEMA_VERSION",
    "SchemaMigration",
    "Sub2APIImportJob",
    "Sub2APIServer",
    "ThreeDJob",
    "TimestampMixin",
    "UsageEvent",
    "User",
    "Work",
    "utc_now",
    "DatabaseSession",
    "create_database",
    "session_scope",
    "ALEMBIC_HEAD",
    "assert_current",
    "check",
    "migrate_legacy_json",
    "upgrade",
    "AccountRepository",
    "AssetRepository",
    "HistoryRepository",
    "JobRepository",
    "UserRepository",
    "WorkRepository",
    "Sub2APIRepository",
]
