"""FastAPI application entry point for POS-Cafe."""

from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from app.core.config import get_settings
from app.core.deps import (
    get_current_user,
    get_employee_permissions,
    get_or_create_csrf_token,
    get_portal_url,
    require_permission,
)
from app.core.security import set_csrf_cookie
from app.core.templating import templates
from app.database.connection import check_database_connection
from app.models.auth import Employee
from app.routes.auth import router as auth_router

settings = get_settings()

app = FastAPI(
    title=settings.APP_NAME,
    debug=settings.DEBUG,
)

app.mount("/static", StaticFiles(directory="app/static"), name="static")
app.include_router(auth_router)


def _wants_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "").lower()


def _base_context(request: Request, user: Employee | None) -> dict:
    csrf_token = get_or_create_csrf_token(request)
    permissions = get_employee_permissions(user) if user else set()
    return {
        "app_name": settings.APP_NAME,
        "current_user": user,
        "user_permissions": permissions,
        "csrf_token": csrf_token,
    }


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> Response:
    """Render HTML error pages or redirect unauthenticated browser requests to /login."""
    if exc.status_code == status.HTTP_401_UNAUTHORIZED:
        if _wants_html(request):
            next_path = quote(request.url.path, safe="/")
            return RedirectResponse(
                url=f"/login?next={next_path}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        return JSONResponse(status_code=401, content={"detail": exc.detail})

    if exc.status_code == status.HTTP_403_FORBIDDEN:
        user = getattr(request.state, "user", None)
        ctx = _base_context(request, user)
        ctx["detail"] = exc.detail
        return templates.TemplateResponse(
            request=request,
            name="errors/403.html",
            context=ctx,
            status_code=status.HTTP_403_FORBIDDEN,
        )

    if exc.status_code == status.HTTP_404_NOT_FOUND:
        user = getattr(request.state, "user", None)
        return templates.TemplateResponse(
            request=request,
            name="errors/404.html",
            context=_base_context(request, user),
            status_code=status.HTTP_404_NOT_FOUND,
        )

    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(404)
async def not_found_handler(request: Request, _exc: Exception) -> Response:
    """Render 404 error page."""
    user = getattr(request.state, "user", None)
    return templates.TemplateResponse(
        request=request,
        name="errors/404.html",
        context=_base_context(request, user),
        status_code=status.HTTP_404_NOT_FOUND,
    )


@app.exception_handler(500)
async def internal_error_handler(request: Request, _exc: Exception) -> Response:
    """Render 500 error page without leaking internal details."""
    user = getattr(request.state, "user", None)
    return templates.TemplateResponse(
        request=request,
        name="errors/500.html",
        context=_base_context(request, user),
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


@app.get("/", response_class=HTMLResponse)
def home(
    request: Request,
    user: Employee | None = Depends(get_current_user),
) -> Response:
    """Redirect authenticated employees to their portal, or unauthenticated users to /login."""
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    portal = get_portal_url(user)
    if portal != "/":
        return RedirectResponse(url=portal, status_code=status.HTTP_303_SEE_OTHER)

    ctx = _base_context(request, user)
    response = templates.TemplateResponse(request=request, name="index.html", context=ctx)
    set_csrf_cookie(response, ctx["csrf_token"])
    return response


@app.get("/admin/dashboard", response_class=HTMLResponse)
def admin_dashboard_placeholder(
    request: Request,
    user: Employee = Depends(require_permission("dashboard.view")),
) -> Response:
    """Placeholder Admin portal landing page protected by dashboard.view."""
    ctx = _base_context(request, user)
    ctx["portal_title"] = "Admin Dashboard"
    response = templates.TemplateResponse(
        request=request,
        name="portal_placeholder.html",
        context=ctx,
    )
    set_csrf_cookie(response, ctx["csrf_token"])
    return response


@app.get("/pos", response_class=HTMLResponse)
def pos_placeholder(
    request: Request,
    user: Employee = Depends(require_permission("pos.use")),
) -> Response:
    """Placeholder Cashier POS landing page protected by pos.use."""
    ctx = _base_context(request, user)
    ctx["portal_title"] = "Cashier POS"
    response = templates.TemplateResponse(
        request=request,
        name="portal_placeholder.html",
        context=ctx,
    )
    set_csrf_cookie(response, ctx["csrf_token"])
    return response


@app.get("/kitchen", response_class=HTMLResponse)
def kitchen_placeholder(
    request: Request,
    user: Employee = Depends(require_permission("kitchen.view")),
) -> Response:
    """Placeholder Kitchen Display landing page protected by kitchen.view."""
    ctx = _base_context(request, user)
    ctx["portal_title"] = "Kitchen Queue"
    response = templates.TemplateResponse(
        request=request,
        name="portal_placeholder.html",
        context=ctx,
    )
    set_csrf_cookie(response, ctx["csrf_token"])
    return response


@app.get("/health")
def health_check() -> dict[str, str]:
    """Report basic application and database connectivity status."""
    db_status = "connected" if check_database_connection() else "disconnected"
    return {"status": "ok", "database": db_status}
