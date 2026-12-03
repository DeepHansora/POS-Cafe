"""Admin portal router package."""

from fastapi import APIRouter, Depends

from app.core.deps import require_any_permission
from app.routes.admin.catalog import router as catalog_router
from app.routes.admin.dashboard import router as dashboard_router
from app.routes.admin.operations import router as operations_router
from app.routes.admin.staff import router as staff_router

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[
        Depends(
            require_any_permission(
                "dashboard.view",
                "reports.view",
                "products.manage",
                "categories.manage",
                "employees.manage",
                "roles.manage",
                "refunds.manage",
                "settings.manage",
            )
        )
    ],
)
router.include_router(dashboard_router)
router.include_router(catalog_router)
router.include_router(staff_router)
router.include_router(operations_router)
