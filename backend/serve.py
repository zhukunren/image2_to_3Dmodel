"""Environment-aware production server launcher."""

from __future__ import annotations

import os

import uvicorn

from .config import Settings


def main() -> None:
    settings = Settings.from_env()
    settings.validate()
    uvicorn.run(
        "backend.app:app",
        host=settings.host,
        port=settings.port,
        log_level=os.getenv("LOG_LEVEL", "info"),
    )


if __name__ == "__main__":
    main()
