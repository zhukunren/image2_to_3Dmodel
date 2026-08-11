"""Command-line database migration and legacy JSON importer.

Examples::

    python -m backend.db.migrate check
    python -m backend.db.migrate upgrade
    python -m backend.db.migrate migrate-legacy .image2-data/state.json --dry-run
    python -m backend.db.migrate migrate-legacy .image2-data/state.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Sequence

from .migrations import check, migrate_legacy_json, upgrade


_URL_CREDENTIALS = re.compile(r"(?P<prefix>\b[a-z][a-z0-9+.-]*://)(?P<user>[^\s/@:]+)(?::[^\s/@]*)?@", re.IGNORECASE)


def _safe_error(exc: BaseException) -> str:
    """Return a bounded migration error without URLs or configured secrets."""

    message = str(exc) or exc.__class__.__name__
    message = _URL_CREDENTIALS.sub(r"\g<prefix>[redacted]@", message)
    # Connection errors and driver exceptions do not consistently redact the
    # original URL.  Replace values sourced from the process environment as a
    # second defensive layer before the message reaches a terminal/log sink.
    for name in (
        "DATABASE_URL",
        "IMAGE2_DB_ENCRYPTION_KEY",
        "IMAGE2_CREDENTIAL_KEY",
        "IMAGE2_ADMIN_TOKEN",
        "ADMIN_TOKEN",
        "IMAGE2API_UPSTREAM_TOKEN",
        "THREE_D_PROVIDER_TOKEN",
    ):
        value = os.getenv(name, "")
        if value:
            message = message.replace(value, "[redacted]")
    return message[:240]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m backend.db.migrate")
    parser.add_argument(
        "command",
        choices=("check", "upgrade", "migrate-legacy", "migrate-json"),
        help="read migration status, apply schema, or import legacy JSON",
    )
    parser.add_argument("source", nargs="?", help="legacy state JSON path for migrate-legacy")
    parser.add_argument("--database-url", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--user-id", default="legacy_admin", help=argparse.SUPPRESS)
    parser.add_argument("--dry-run", action="store_true", help="validate and report counts without writes")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "check":
            result = check(args.database_url)
        elif args.command == "upgrade":
            result = upgrade(args.database_url)
        else:
            if not args.source:
                _parser().error("migrate-legacy requires a JSON source path")
            result = migrate_legacy_json(
                args.source,
                args.database_url,
                user_id=args.user_id,
                encryption_key=os.getenv("IMAGE2_DB_ENCRYPTION_KEY") or None,
                dry_run=args.dry_run,
            ).as_dict()
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        # Keep the JSON report useful for humans and CI while making a stale
        # schema an actionable deployment failure.  ``check()`` itself still
        # returns a report for callers that need to inspect partial state.
        if args.command == "check" and not bool(result.get("current")):
            return 1
        return 0
    except Exception as exc:
        # Avoid dumping SQLAlchemy URLs or provider/credential details into
        # shell output.  The stable category is enough for operators; full
        # diagnostics belong in server-side structured logs.
        print(f"migration_failed: {exc.__class__.__name__}: {_safe_error(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
