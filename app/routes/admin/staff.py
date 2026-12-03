"""Admin employee and role/permission management routes."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.deps import require_csrf, require_permission
from app.core.security import hash_password
from app.database.connection import get_db
from app.models.auth import Employee, Permission, Role
from app.routes.admin.helpers import render_admin

router = APIRouter()
ADMIN_CRITICAL_PERMS = {"employees.manage", "roles.manage"}


def _employee_has_admin_access(employee: Employee) -> bool:
    perms = {p.code for r in employee.roles for p in r.permissions}
    return ADMIN_CRITICAL_PERMS.issubset(perms)


def _count_other_active_admins(db: Session, exclude_employee_id: int) -> int:
    active_employees = list(
        db.scalars(
            select(Employee)
            .options(selectinload(Employee.roles).selectinload(Role.permissions))
            .where(Employee.is_active.is_(True), Employee.id != exclude_employee_id)
        ).all()
    )
    return sum(1 for emp in active_employees if _employee_has_admin_access(emp))


# ---------------------------------------------------------------------------
# Employees
# ---------------------------------------------------------------------------


@router.get("/employees", response_class=HTMLResponse)
def list_employees(
    request: Request,
    user: Employee = Depends(require_permission("employees.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """List all employees and their assigned roles."""
    employees = list(
        db.scalars(
            select(Employee)
            .options(selectinload(Employee.roles))
            .order_by(Employee.full_name.asc())
        ).all()
    )
    return render_admin(
        request,
        "admin/employees/list.html",
        user,
        active_nav="employees",
        context={"employees": employees},
    )


@router.get("/employees/new", response_class=HTMLResponse)
def new_employee_form(
    request: Request,
    user: Employee = Depends(require_permission("employees.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Render create employee form."""
    roles = list(db.scalars(select(Role).order_by(Role.name.asc())).all())
    return render_admin(
        request,
        "admin/employees/form.html",
        user,
        active_nav="employees",
        context={
            "employee": None,
            "roles": roles,
            "selected_role_ids": set(),
            "form_data": {"username": "", "email": "", "full_name": "", "is_active": True},
            "error": None,
        },
    )


@router.post("/employees/new", response_class=HTMLResponse)
async def create_employee(
    request: Request,
    _: None = Depends(require_csrf),
    user: Employee = Depends(require_permission("employees.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Validate and create a new employee with bcrypt-hashed password and roles."""
    form = await request.form()
    username = str(form.get("username", "")).strip()
    email = str(form.get("email", "")).strip().lower()
    full_name = str(form.get("full_name", "")).strip()
    password = str(form.get("password", ""))
    raw_role_ids = [str(v) for v in form.getlist("role_ids")]
    selected_role_ids = {int(v) for v in raw_role_ids if v.isdigit()}

    roles = list(db.scalars(select(Role).order_by(Role.name.asc())).all())

    def _error(msg: str) -> Response:
        return render_admin(
            request,
            "admin/employees/form.html",
            user,
            active_nav="employees",
            context={
                "employee": None,
                "roles": roles,
                "selected_role_ids": selected_role_ids,
                "form_data": {
                    "username": username,
                    "email": email,
                    "full_name": full_name,
                    "is_active": True,
                },
                "error": msg,
            },
            status_code=422,
        )

    if not username or not email or not full_name:
        return _error("Username, email, and full name are required.")
    if len(password) < 8:
        return _error("Password must be at least 8 characters long.")
    if not selected_role_ids:
        return _error("Select at least one role for the employee.")

    assigned_roles = list(db.scalars(select(Role).where(Role.id.in_(selected_role_ids))).all())
    if len(assigned_roles) != len(selected_role_ids):
        return _error("One or more selected roles are invalid.")

    if db.scalar(select(Employee).where(Employee.username == username)) is not None:
        return _error("Username is already taken.")
    if db.scalar(select(Employee).where(Employee.email == email)) is not None:
        return _error("Email is already registered.")

    emp = Employee(
        username=username,
        email=email,
        full_name=full_name,
        password_hash=hash_password(password),
        is_active=True,
    )
    emp.roles = assigned_roles
    db.add(emp)
    db.commit()

    return RedirectResponse(
        url="/admin/employees?msg=Employee+created",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.get("/employees/{employee_id}/edit", response_class=HTMLResponse)
def edit_employee_form(
    employee_id: int,
    request: Request,
    user: Employee = Depends(require_permission("employees.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Render edit employee form."""
    employee = db.scalar(
        select(Employee).options(selectinload(Employee.roles)).where(Employee.id == employee_id)
    )
    if employee is None:
        raise HTTPException(status_code=404, detail="Employee not found.")

    roles = list(db.scalars(select(Role).order_by(Role.name.asc())).all())
    return render_admin(
        request,
        "admin/employees/form.html",
        user,
        active_nav="employees",
        context={
            "employee": employee,
            "roles": roles,
            "selected_role_ids": {r.id for r in employee.roles},
            "form_data": {
                "username": employee.username,
                "email": employee.email,
                "full_name": employee.full_name,
                "is_active": employee.is_active,
            },
            "error": None,
        },
    )


@router.post("/employees/{employee_id}/edit", response_class=HTMLResponse)
async def update_employee(
    employee_id: int,
    request: Request,
    _: None = Depends(require_csrf),
    user: Employee = Depends(require_permission("employees.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Update employee details, roles, active status, and optional password reset."""
    employee = db.scalar(
        select(Employee)
        .options(selectinload(Employee.roles).selectinload(Role.permissions))
        .where(Employee.id == employee_id)
    )
    if employee is None:
        raise HTTPException(status_code=404, detail="Employee not found.")

    form = await request.form()
    username = str(form.get("username", "")).strip()
    email = str(form.get("email", "")).strip().lower()
    full_name = str(form.get("full_name", "")).strip()
    new_password = str(form.get("new_password", ""))
    new_is_active = form.get("is_active") == "on"
    raw_role_ids = [str(v) for v in form.getlist("role_ids")]
    selected_role_ids = {int(v) for v in raw_role_ids if v.isdigit()}

    roles = list(db.scalars(select(Role).options(selectinload(Role.permissions)).order_by(Role.name.asc())).all())

    def _error(msg: str) -> Response:
        return render_admin(
            request,
            "admin/employees/form.html",
            user,
            active_nav="employees",
            context={
                "employee": employee,
                "roles": roles,
                "selected_role_ids": selected_role_ids,
                "form_data": {
                    "username": username,
                    "email": email,
                    "full_name": full_name,
                    "is_active": new_is_active,
                },
                "error": msg,
            },
            status_code=422,
        )

    if not username or not email or not full_name:
        return _error("Username, email, and full name are required.")
    if new_password and len(new_password) < 8:
        return _error("New password must be at least 8 characters long.")
    if not selected_role_ids:
        return _error("Select at least one role for the employee.")

    assigned_roles = [r for r in roles if r.id in selected_role_ids]
    if len(assigned_roles) != len(selected_role_ids):
        return _error("One or more selected roles are invalid.")

    if employee.id == user.id and not new_is_active:
        return _error("You cannot deactivate your own account.")

    # Last active administrator protection
    if _employee_has_admin_access(employee):
        new_perms = {p.code for r in assigned_roles for p in r.permissions}
        keeps_admin = new_is_active and ADMIN_CRITICAL_PERMS.issubset(new_perms)
        if not keeps_admin and _count_other_active_admins(db, employee.id) == 0:
            return _error("Cannot deactivate or remove ADMIN access from the last active administrator.")

    if db.scalar(select(Employee).where(Employee.username == username, Employee.id != employee.id)):
        return _error("Username is already taken by another employee.")
    if db.scalar(select(Employee).where(Employee.email == email, Employee.id != employee.id)):
        return _error("Email is already registered to another employee.")

    was_active = employee.is_active
    employee.username = username
    employee.email = email
    employee.full_name = full_name
    employee.is_active = new_is_active
    employee.roles = assigned_roles

    if new_password:
        employee.password_hash = hash_password(new_password)
        employee.token_version += 1
    elif was_active and not new_is_active:
        employee.token_version += 1

    db.commit()
    return RedirectResponse(
        url="/admin/employees?msg=Employee+updated",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/employees/{employee_id}/toggle")
def toggle_employee(
    employee_id: int,
    _: None = Depends(require_csrf),
    user: Employee = Depends(require_permission("employees.manage")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Activate or deactivate an employee account with safety checks."""
    employee = db.scalar(
        select(Employee)
        .options(selectinload(Employee.roles).selectinload(Role.permissions))
        .where(Employee.id == employee_id)
    )
    if employee is None:
        raise HTTPException(status_code=404, detail="Employee not found.")

    if employee.id == user.id:
        return RedirectResponse(
            url="/admin/employees?err=You+cannot+deactivate+your+own+account.",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    if employee.is_active and _employee_has_admin_access(employee):
        if _count_other_active_admins(db, employee.id) == 0:
            return RedirectResponse(
                url="/admin/employees?err=Cannot+deactivate+the+last+active+administrator.",
                status_code=status.HTTP_303_SEE_OTHER,
            )

    employee.is_active = not employee.is_active
    if not employee.is_active:
        employee.token_version += 1
    db.commit()

    return RedirectResponse(
        url="/admin/employees?msg=Employee+status+updated",
        status_code=status.HTTP_303_SEE_OTHER,
    )


# ---------------------------------------------------------------------------
# Roles & Permissions
# ---------------------------------------------------------------------------


@router.get("/roles", response_class=HTMLResponse)
def list_roles(
    request: Request,
    user: Employee = Depends(require_permission("roles.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Display all roles, their permissions, and a form to create custom roles."""
    roles = list(
        db.scalars(
            select(Role)
            .options(selectinload(Role.permissions), selectinload(Role.employees))
            .order_by(Role.is_system.desc(), Role.name.asc())
        ).all()
    )
    return render_admin(
        request,
        "admin/roles/list.html",
        user,
        active_nav="roles",
        context={"roles": roles},
    )


@router.post("/roles/new")
def create_role(
    _: None = Depends(require_csrf),
    name: str = Form(""),
    description: str = Form(""),
    _user: Employee = Depends(require_permission("roles.manage")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Create a new custom (non-system) role."""
    cleaned_name = name.strip().upper().replace(" ", "_")
    if not cleaned_name:
        return RedirectResponse(
            url="/admin/roles?err=Role+name+is+required.",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    if db.scalar(select(Role).where(Role.name == cleaned_name)) is not None:
        return RedirectResponse(
            url="/admin/roles?err=A+role+with+this+name+already+exists.",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    db.add(
        Role(
            name=cleaned_name,
            description=description.strip() or None,
            is_system=False,
        )
    )
    db.commit()
    return RedirectResponse(
        url="/admin/roles?msg=Custom+role+created",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.get("/roles/{role_id}/permissions", response_class=HTMLResponse)
def edit_role_permissions_form(
    role_id: int,
    request: Request,
    user: Employee = Depends(require_permission("roles.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Render permission checkboxes for a role."""
    role = db.scalar(
        select(Role).options(selectinload(Role.permissions)).where(Role.id == role_id)
    )
    if role is None:
        raise HTTPException(status_code=404, detail="Role not found.")

    all_permissions = list(db.scalars(select(Permission).order_by(Permission.code.asc())).all())
    return render_admin(
        request,
        "admin/roles/permissions.html",
        user,
        active_nav="roles",
        context={
            "role": role,
            "all_permissions": all_permissions,
            "assigned_permission_ids": {p.id for p in role.permissions},
            "error": None,
        },
    )


@router.post("/roles/{role_id}/permissions", response_class=HTMLResponse)
async def update_role_permissions(
    role_id: int,
    request: Request,
    _: None = Depends(require_csrf),
    user: Employee = Depends(require_permission("roles.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Validate and update permissions assigned to a role."""
    role = db.scalar(
        select(Role)
        .options(selectinload(Role.permissions), selectinload(Role.employees))
        .where(Role.id == role_id)
    )
    if role is None:
        raise HTTPException(status_code=404, detail="Role not found.")

    form = await request.form()
    raw_perm_ids = [str(v) for v in form.getlist("permission_ids")]
    selected_perm_ids = {int(v) for v in raw_perm_ids if v.isdigit()}

    all_permissions = list(db.scalars(select(Permission).order_by(Permission.code.asc())).all())
    valid_perms = [p for p in all_permissions if p.id in selected_perm_ids]

    def _error(msg: str) -> Response:
        return render_admin(
            request,
            "admin/roles/permissions.html",
            user,
            active_nav="roles",
            context={
                "role": role,
                "all_permissions": all_permissions,
                "assigned_permission_ids": selected_perm_ids,
                "error": msg,
            },
            status_code=422,
        )

    if len(valid_perms) != len(selected_perm_ids):
        return _error("One or more submitted permission IDs are invalid.")

    # Ensure updating this role does not remove effective admin access from the last active admin
    new_perm_codes = {p.code for p in valid_perms}
    if not ADMIN_CRITICAL_PERMS.issubset(new_perm_codes):
        active_employees = list(
            db.scalars(
                select(Employee)
                .options(selectinload(Employee.roles).selectinload(Role.permissions))
                .where(Employee.is_active.is_(True))
            ).all()
        )
        remaining_admins = 0
        for emp in active_employees:
            emp_perms: set[str] = set()
            for r in emp.roles:
                if r.id == role.id:
                    emp_perms.update(new_perm_codes)
                else:
                    emp_perms.update(p.code for p in r.permissions)
            if ADMIN_CRITICAL_PERMS.issubset(emp_perms):
                remaining_admins += 1
        if remaining_admins == 0:
            return _error(
                "Cannot remove administrative permissions because no active administrator would remain."
            )

    role.permissions = valid_perms
    db.commit()
    return RedirectResponse(
        url="/admin/roles?msg=Role+permissions+updated",
        status_code=status.HTTP_303_SEE_OTHER,
    )
