"""Domain services used by the modular API routers.

Services depend on :class:`backend.context.AppContext` and repositories, never
on HTTP modules or the compatibility ``backend.main`` module.
"""

from .account_service import AccountService
from .asset_service import AssetService
from .auth_service import AuthService
from .image_service import ImageService
from .image_provider import ImageProviderClient, ImageProviderError
from .history_service import HistoryService
from .sub2api_service import Sub2APIService
from .three_d_service import ThreeDService
from .three_d_provider import ThreeDProviderService
from .work_service import WorkService

SERVICE_TYPES = {
    "auth": AuthService,
    "auth_service": AuthService,
    "account": AccountService,
    "account_service": AccountService,
    "asset": AssetService,
    "asset_service": AssetService,
    "work": WorkService,
    "work_service": WorkService,
    "history": HistoryService,
    "history_service": HistoryService,
    "usage": HistoryService,
    "usage_service": HistoryService,
    "image": ImageService,
    "image_service": ImageService,
    "sub2api": Sub2APIService,
    "sub2api_service": Sub2APIService,
    "three_d": ThreeDService,
    "three_d_service": ThreeDService,
    "three_d_provider": ThreeDProviderService,
    "three_d_provider_service": ThreeDProviderService,
}

__all__ = [
    "AccountService",
    "AssetService",
    "AuthService",
    "ImageService",
    "ImageProviderClient",
    "ImageProviderError",
    "HistoryService",
    "Sub2APIService",
    "ThreeDService",
    "ThreeDProviderService",
    "WorkService",
    "SERVICE_TYPES",
]
