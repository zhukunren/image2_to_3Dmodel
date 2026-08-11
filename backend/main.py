"""Compatibility entry point for the legacy IMAGE2 Studio application.

The implementation moved to :mod:`backend.legacy_app` so the canonical ASGI
entry point no longer depends on this compatibility module.  The module alias
below is intentional: existing tests and integrations that patch
``backend.main.database`` continue to patch the live legacy module object.
New code must use :mod:`backend.app`, :mod:`backend.context`, or the domain
services instead.
"""

from __future__ import annotations

import sys


if __package__:
    from . import legacy_app as _legacy_app
else:  # Supports ``python backend/main.py`` from the project root.
    from pathlib import Path

    project_root = str(Path(__file__).resolve().parents[1])
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    from backend import legacy_app as _legacy_app


# Replace this compatibility module with the implementation module so attribute
# patches such as ``backend.main.database = fake`` remain behaviorally intact.
sys.modules[__name__] = _legacy_app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(_legacy_app.app, host=_legacy_app.HOST, port=_legacy_app.PORT, log_level="info")
