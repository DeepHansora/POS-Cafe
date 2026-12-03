"""Admin dashboard and reports routes."""

from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.core.deps import require_permission
from app.database.connection import get_db
from app.models.auth import Employee
from app.routes.admin.helpers import render_admin
from app.services.admin_analytics import (
    get_dashboard_metrics,
    get_report_analytics,
    resolve_report_range,
)

router = APIRouter()


@router.get("/dashboard", response_class=HTMLResponse)
def admin_dashboard(
    request: Request,
    user: Employee = Depends(require_permission("dashboard.view")),
    db: Session = Depends(get_db),
) -> Response:
    """Render the Admin dashboard with today's metrics and recent transactions."""
    metrics = get_dashboard_metrics(db)
    return render_admin(
        request,
        "admin/dashboard.html",
        user,
        active_nav="dashboard",
        context={"metrics": metrics},
    )


@router.get("/reports", response_class=HTMLResponse)
def admin_reports(
    request: Request,
    period: str = "daily",
    start_date: str | None = None,
    end_date: str | None = None,
    user: Employee = Depends(require_permission("reports.view")),
    db: Session = Depends(get_db),
) -> Response:
    """Render daily, weekly, monthly, or custom date-range sales reports."""
    parsed_start: date | None = None
    parsed_end: date | None = None
    date_error: str | None = None

    try:
        if start_date:
            parsed_start = date.fromisoformat(start_date)
        if end_date:
            parsed_end = date.fromisoformat(end_date)
    except ValueError:
        date_error = "Invalid date format. Please use YYYY-MM-DD."

    resolved_period, s_date, e_date, range_error = resolve_report_range(
        period, parsed_start, parsed_end
    )
    error_msg = date_error or range_error

    analytics = (
        {
            "total_revenue": 0,
            "total_orders": 0,
            "average_order_value": 0,
            "completed_count": 0,
            "cancelled_count": 0,
            "best_sellers": [],
            "payment_breakdown": [],
        }
        if error_msg
        else get_report_analytics(db, s_date, e_date)
    )

    return render_admin(
        request,
        "admin/reports.html",
        user,
        active_nav="reports",
        context={
            "period": resolved_period,
            "start_date": s_date.isoformat(),
            "end_date": e_date.isoformat(),
            "error": error_msg,
            "analytics": analytics,
        },
        status_code=422 if error_msg else 200,
    )
