"""Tenant-aware persistence adapters.

Repositories require an explicit database instance and therefore cannot
accidentally read process globals. Core user, work, account, and asset
metadata queries use the canonical SQLAlchemy models directly; the remaining
compatibility adapters and the asset delete path retain narrow facade calls
where they still own legacy transaction behavior.
"""

from .accounts import AccountRepository
from .assets import AssetRepository
from .history import HistoryRepository
from .jobs import JobRepository
from .users import UserRepository
from .works import WorkRepository
from .sub2api import Sub2APIRepository

__all__ = [
    "AccountRepository",
    "AssetRepository",
    "HistoryRepository",
    "JobRepository",
    "UserRepository",
    "WorkRepository",
    "Sub2APIRepository",
]
