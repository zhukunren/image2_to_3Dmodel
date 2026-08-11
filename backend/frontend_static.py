"""Whitelisted browser asset serving.

The application root contains databases, migration inputs, logs and local
exports. Only the explicit browser entry points and module directories are
mounted here; the project root is never served as a static directory.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles


def register_frontend(app: FastAPI, root: Path) -> None:
    @app.get("/", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    async def index_page():
        return FileResponse(root / "index.html", media_type="text/html; charset=utf-8")

    @app.get("/accounts.html", include_in_schema=False)
    async def accounts_page():
        return FileResponse(root / "accounts.html", media_type="text/html; charset=utf-8")

    @app.get("/styles.css", include_in_schema=False)
    async def styles_page():
        return FileResponse(root / "styles.css", media_type="text/css; charset=utf-8")

    source_root = root / "src"
    if source_root.is_dir():
        app.mount("/src", StaticFiles(directory=str(source_root), html=False), name="frontend-src")

    three_root = root / "node_modules" / "three"
    if not three_root.is_dir():
        return
    addons_root = three_root / "examples" / "jsm"
    build_root = three_root / "build"
    if addons_root.is_dir():
        app.mount("/vendor/three/addons", StaticFiles(directory=str(addons_root), html=False), name="three-addons")
    if build_root.is_dir():
        app.mount("/vendor/three", StaticFiles(directory=str(build_root), html=False), name="three-build")


__all__ = ["register_frontend"]
