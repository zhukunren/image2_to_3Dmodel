"""Feature router factories for the modular API surface."""

from .accounts import create_router as create_accounts_router
from .admin import create_router as create_admin_router
from .assets import create_router as create_assets_router
from .auth import create_router as create_auth_router
from .history import create_router as create_history_router
from .images import create_router as create_images_router
from .sub2api import create_router as create_sub2api_router
from .three_d import create_router as create_three_d_router
from .usage import create_router as create_usage_router
from .works import create_router as create_works_router

__all__ = [
    "create_accounts_router",
    "create_admin_router",
    "create_assets_router",
    "create_auth_router",
    "create_history_router",
    "create_images_router",
    "create_sub2api_router",
    "create_three_d_router",
    "create_usage_router",
    "create_works_router",
]
