"""Central API route registry.

The compatibility registry still points at the legacy application module,
but route ownership is explicit and independent from module import order.
New deployments use the feature routers below without importing the legacy
entry point, while the public path contract remains unchanged.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI


ROUTES: tuple[tuple[str, str, str], ...] = (
    ("GET", "/api/health", "health"),
    ("POST", "/api/auth/register", "register"),
    ("POST", "/api/auth/login", "login"),
    ("POST", "/api/auth/logout", "logout"),
    ("GET", "/api/auth/me", "auth_me"),
    ("POST", "/api/admin/migrate-json", "migrate_json"),
    ("GET", "/api/works", "list_works"),
    ("GET", "/api/works/{work_id}", "get_work"),
    ("POST", "/api/works", "create_work"),
    ("PATCH", "/api/works/{work_id}", "patch_work"),
    ("PATCH", "/api/works", "patch_work_by_body"),
    ("POST", "/api/works/{work_id}/favorite", "favorite_work"),
    ("DELETE", "/api/works/{work_id}", "delete_work"),
    ("GET", "/api/assets", "list_assets"),
    ("POST", "/api/assets", "create_asset"),
    ("POST", "/api/assets/upload", "upload_asset"),
    ("GET", "/api/assets/{asset_id}", "get_asset"),
    ("GET", "/api/assets/{asset_id}/content", "get_asset_content"),
    ("DELETE", "/api/assets/{asset_id}", "delete_asset"),
    ("POST", "/api/admin/storage/orphans", "storage_orphans"),
    ("POST", "/api/admin/storage/cleanup", "storage_orphans"),
    ("GET", "/api/history", "list_history"),
    ("GET", "/api/generation-history", "list_generation_history"),
    ("DELETE", "/api/generation-history/{history_id}", "delete_generation_history"),
    ("DELETE", "/api/history/{history_id}", "delete_generation_history"),
    ("POST", "/api/generation-history", "create_generation_history"),
    ("POST", "/api/history", "create_generation_history"),
    ("GET", "/api/usage", "get_usage"),
    ("GET", "/api/quota", "get_usage"),
    ("GET", "/api/me", "me"),
    ("GET", "/api/accounts", "list_accounts"),
    ("POST", "/api/accounts", "create_accounts"),
    ("DELETE", "/api/accounts", "delete_accounts"),
    ("POST", "/api/accounts/refresh", "refresh_accounts"),
    ("POST", "/api/accounts/update", "update_account"),
    ("GET", "/api/sub2api/servers", "list_servers"),
    ("POST", "/api/sub2api/servers", "create_server"),
    ("POST", "/api/sub2api/servers/{server_id}", "update_server"),
    ("DELETE", "/api/sub2api/servers/{server_id}", "delete_server"),
    ("GET", "/api/sub2api/servers/{server_id}/groups", "list_server_groups"),
    ("GET", "/api/sub2api/servers/{server_id}/accounts", "list_server_accounts"),
    ("POST", "/api/sub2api/servers/{server_id}/import", "start_server_import"),
    ("GET", "/api/sub2api/servers/{server_id}/import", "get_server_import"),
    ("POST", "/v1/images/generations", "generate_images"),
    ("POST", "/api/images/generations", "generate_images_alias"),
    ("POST", "/v1/images/edits", "edit_images"),
    ("POST", "/api/image-prompts/standardize", "standardize_image_prompt"),
    ("GET", "/v1/models", "list_image_models"),
    ("GET", "/api/three-d/capabilities", "three_d_capabilities"),
    ("POST", "/api/three-d/jobs", "create_three_d_job"),
    ("GET", "/api/three-d/jobs/{job_id}", "get_three_d_job"),
    ("POST", "/api/three-d/jobs/{job_id}/cancel", "cancel_three_d_job"),
    ("POST", "/api/three-d/jobs/{job_id}/retry", "retry_three_d_job"),
    ("GET", "/api/assets/{asset_id}/download", "download_asset"),
)


def register_api_routes(app: FastAPI, handlers: Any) -> None:
    for index, (method, path, handler_name) in enumerate(ROUTES):
        app.add_api_route(
            path,
            getattr(handlers, handler_name),
            methods=[method],
            name=f"{handler_name}_{index}",
        )


def register_modular_routes(app: FastAPI, context: Any) -> None:
    """Mount dependency-injected domain routers for new deployments.

    The compatibility registry above remains the default until all legacy
    handlers have moved.  This explicit opt-in makes the modular boundary
    usable by workers/tests without importing ``backend.main`` and avoids
    silently registering duplicate public paths in the existing app.
    """

    from .routers import (
        create_accounts_router,
        create_admin_router,
        create_assets_router,
        create_auth_router,
        create_history_router,
        create_images_router,
        create_sub2api_router,
        create_three_d_router,
        create_usage_router,
        create_works_router,
    )

    for factory in (
        create_auth_router,
        create_admin_router,
        create_works_router,
        create_assets_router,
        create_history_router,
        create_usage_router,
        create_accounts_router,
        create_sub2api_router,
        create_images_router,
        create_three_d_router,
    ):
        app.include_router(factory(context))


__all__ = ["ROUTES", "register_api_routes", "register_modular_routes"]
