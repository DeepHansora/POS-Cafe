"""Admin product and category management routes."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.deps import require_csrf, require_permission
from app.database.connection import get_db
from app.models.auth import Employee
from app.models.catalog import Category, Product
from app.routes.admin.helpers import parse_decimal, render_admin

router = APIRouter()


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------


@router.get("/products", response_class=HTMLResponse)
def list_products(
    request: Request,
    q: str = "",
    category_id: str = "",
    status_filter: str = "all",
    user: Employee = Depends(require_permission("products.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """List products with optional search, category, and active-status filters."""
    stmt = select(Product).options(joinedload(Product.category)).order_by(Product.name.asc())

    search_term = q.strip()
    if search_term:
        stmt = stmt.where(Product.name.ilike(f"%{search_term}%"))

    selected_cat_id: int | None = None
    if category_id.strip().isdigit():
        selected_cat_id = int(category_id.strip())
        stmt = stmt.where(Product.category_id == selected_cat_id)

    if status_filter == "active":
        stmt = stmt.where(Product.is_active.is_(True))
    elif status_filter == "inactive":
        stmt = stmt.where(Product.is_active.is_(False))

    products = list(db.scalars(stmt).all())
    categories = list(
        db.scalars(select(Category).order_by(Category.display_order.asc(), Category.name.asc())).all()
    )

    return render_admin(
        request,
        "admin/products/list.html",
        user,
        active_nav="products",
        context={
            "products": products,
            "categories": categories,
            "q": search_term,
            "selected_category_id": selected_cat_id,
            "status_filter": status_filter,
        },
    )


@router.get("/products/new", response_class=HTMLResponse)
def new_product_form(
    request: Request,
    user: Employee = Depends(require_permission("products.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Render the create product form."""
    categories = list(
        db.scalars(
            select(Category)
            .where(Category.is_active.is_(True))
            .order_by(Category.display_order.asc(), Category.name.asc())
        ).all()
    )
    return render_admin(
        request,
        "admin/products/form.html",
        user,
        active_nav="products",
        context={
            "product": None,
            "categories": categories,
            "form_data": {"name": "", "category_id": "", "price": "", "description": ""},
            "error": None,
        },
    )


@router.post("/products/new", response_class=HTMLResponse)
def create_product(
    request: Request,
    _: None = Depends(require_csrf),
    name: str = Form(""),
    category_id: str = Form(""),
    price: str = Form(""),
    description: str = Form(""),
    user: Employee = Depends(require_permission("products.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Validate and create a new product."""
    cleaned_name = name.strip()
    cleaned_desc = description.strip() or None
    categories = list(
        db.scalars(
            select(Category)
            .where(Category.is_active.is_(True))
            .order_by(Category.display_order.asc(), Category.name.asc())
        ).all()
    )

    def _error(msg: str) -> Response:
        return render_admin(
            request,
            "admin/products/form.html",
            user,
            active_nav="products",
            context={
                "product": None,
                "categories": categories,
                "form_data": {
                    "name": cleaned_name,
                    "category_id": category_id,
                    "price": price,
                    "description": description,
                },
                "error": msg,
            },
            status_code=422,
        )

    if not cleaned_name:
        return _error("Product name is required.")

    if not category_id.strip().isdigit():
        return _error("Please select a valid active category.")
    cat = db.get(Category, int(category_id.strip()))
    if cat is None or not cat.is_active:
        return _error("Selected category does not exist or is inactive.")

    try:
        parsed_price = parse_decimal(price, "Price")
    except ValueError as exc:
        return _error(str(exc))
    if parsed_price < 0:
        return _error("Price cannot be negative.")

    existing = db.scalar(select(Product).where(Product.name.ilike(cleaned_name)))
    if existing is not None:
        return _error("A product with this name already exists.")

    db.add(
        Product(
            name=cleaned_name,
            category_id=cat.id,
            price=parsed_price,
            description=cleaned_desc,
            is_active=True,
        )
    )
    db.commit()
    return RedirectResponse(
        url="/admin/products?msg=Product+created",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.get("/products/{product_id}/edit", response_class=HTMLResponse)
def edit_product_form(
    product_id: int,
    request: Request,
    user: Employee = Depends(require_permission("products.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Render the edit product form."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found.")

    categories = list(
        db.scalars(
            select(Category)
            .where(Category.is_active.is_(True))
            .order_by(Category.display_order.asc(), Category.name.asc())
        ).all()
    )
    return render_admin(
        request,
        "admin/products/form.html",
        user,
        active_nav="products",
        context={
            "product": product,
            "categories": categories,
            "form_data": {
                "name": product.name,
                "category_id": str(product.category_id),
                "price": f"{product.price:.2f}",
                "description": product.description or "",
            },
            "error": None,
        },
    )


@router.post("/products/{product_id}/edit", response_class=HTMLResponse)
def update_product(
    product_id: int,
    request: Request,
    _: None = Depends(require_csrf),
    name: str = Form(""),
    category_id: str = Form(""),
    price: str = Form(""),
    description: str = Form(""),
    user: Employee = Depends(require_permission("products.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Validate and update an existing product."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found.")

    cleaned_name = name.strip()
    cleaned_desc = description.strip() or None
    categories = list(
        db.scalars(
            select(Category)
            .where(Category.is_active.is_(True))
            .order_by(Category.display_order.asc(), Category.name.asc())
        ).all()
    )

    def _error(msg: str) -> Response:
        return render_admin(
            request,
            "admin/products/form.html",
            user,
            active_nav="products",
            context={
                "product": product,
                "categories": categories,
                "form_data": {
                    "name": cleaned_name,
                    "category_id": category_id,
                    "price": price,
                    "description": description,
                },
                "error": msg,
            },
            status_code=422,
        )

    if not cleaned_name:
        return _error("Product name is required.")

    if not category_id.strip().isdigit():
        return _error("Please select a valid active category.")
    cat = db.get(Category, int(category_id.strip()))
    if cat is None or not cat.is_active:
        return _error("Selected category does not exist or is inactive.")

    try:
        parsed_price = parse_decimal(price, "Price")
    except ValueError as exc:
        return _error(str(exc))
    if parsed_price < 0:
        return _error("Price cannot be negative.")

    duplicate = db.scalar(
        select(Product).where(Product.name.ilike(cleaned_name), Product.id != product.id)
    )
    if duplicate is not None:
        return _error("Another product with this name already exists.")

    product.name = cleaned_name
    product.category_id = cat.id
    product.price = parsed_price
    product.description = cleaned_desc
    db.commit()

    return RedirectResponse(
        url="/admin/products?msg=Product+updated",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/products/{product_id}/toggle")
def toggle_product(
    product_id: int,
    _: None = Depends(require_csrf),
    _user: Employee = Depends(require_permission("products.manage")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Activate or deactivate a product without deleting historical records."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found.")

    product.is_active = not product.is_active
    db.commit()
    return RedirectResponse(
        url="/admin/products?msg=Product+status+updated",
        status_code=status.HTTP_303_SEE_OTHER,
    )


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------


@router.get("/categories", response_class=HTMLResponse)
def list_categories(
    request: Request,
    user: Employee = Depends(require_permission("categories.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """List all menu categories ordered by display_order."""
    categories = list(
        db.scalars(
            select(Category)
            .options(joinedload(Category.products))
            .order_by(Category.display_order.asc(), Category.name.asc())
        ).unique().all()
    )
    return render_admin(
        request,
        "admin/categories/list.html",
        user,
        active_nav="categories",
        context={"categories": categories},
    )


@router.get("/categories/new", response_class=HTMLResponse)
def new_category_form(
    request: Request,
    user: Employee = Depends(require_permission("categories.manage")),
) -> Response:
    """Render the create category form."""
    return render_admin(
        request,
        "admin/categories/form.html",
        user,
        active_nav="categories",
        context={
            "category": None,
            "form_data": {"name": "", "description": "", "display_order": "0"},
            "error": None,
        },
    )


@router.post("/categories/new", response_class=HTMLResponse)
def create_category(
    request: Request,
    _: None = Depends(require_csrf),
    name: str = Form(""),
    description: str = Form(""),
    display_order: str = Form("0"),
    user: Employee = Depends(require_permission("categories.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Validate and create a new category."""
    cleaned_name = name.strip()
    cleaned_desc = description.strip() or None

    def _error(msg: str) -> Response:
        return render_admin(
            request,
            "admin/categories/form.html",
            user,
            active_nav="categories",
            context={
                "category": None,
                "form_data": {
                    "name": cleaned_name,
                    "description": description,
                    "display_order": display_order,
                },
                "error": msg,
            },
            status_code=422,
        )

    if not cleaned_name:
        return _error("Category name is required.")

    try:
        parsed_order = int(display_order.strip() or "0")
    except ValueError:
        return _error("Display order must be an integer.")

    if db.scalar(select(Category).where(Category.name.ilike(cleaned_name))) is not None:
        return _error("A category with this name already exists.")

    db.add(
        Category(
            name=cleaned_name,
            description=cleaned_desc,
            display_order=parsed_order,
            is_active=True,
        )
    )
    db.commit()
    return RedirectResponse(
        url="/admin/categories?msg=Category+created",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.get("/categories/{category_id}/edit", response_class=HTMLResponse)
def edit_category_form(
    category_id: int,
    request: Request,
    user: Employee = Depends(require_permission("categories.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Render the edit category form."""
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="Category not found.")

    return render_admin(
        request,
        "admin/categories/form.html",
        user,
        active_nav="categories",
        context={
            "category": category,
            "form_data": {
                "name": category.name,
                "description": category.description or "",
                "display_order": str(category.display_order),
            },
            "error": None,
        },
    )


@router.post("/categories/{category_id}/edit", response_class=HTMLResponse)
def update_category(
    category_id: int,
    request: Request,
    _: None = Depends(require_csrf),
    name: str = Form(""),
    description: str = Form(""),
    display_order: str = Form("0"),
    user: Employee = Depends(require_permission("categories.manage")),
    db: Session = Depends(get_db),
) -> Response:
    """Validate and update an existing category."""
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="Category not found.")

    cleaned_name = name.strip()
    cleaned_desc = description.strip() or None

    def _error(msg: str) -> Response:
        return render_admin(
            request,
            "admin/categories/form.html",
            user,
            active_nav="categories",
            context={
                "category": category,
                "form_data": {
                    "name": cleaned_name,
                    "description": description,
                    "display_order": display_order,
                },
                "error": msg,
            },
            status_code=422,
        )

    if not cleaned_name:
        return _error("Category name is required.")

    try:
        parsed_order = int(display_order.strip() or "0")
    except ValueError:
        return _error("Display order must be an integer.")

    duplicate = db.scalar(
        select(Category).where(Category.name.ilike(cleaned_name), Category.id != category.id)
    )
    if duplicate is not None:
        return _error("Another category with this name already exists.")

    category.name = cleaned_name
    category.description = cleaned_desc
    category.display_order = parsed_order
    db.commit()

    return RedirectResponse(
        url="/admin/categories?msg=Category+updated",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/categories/{category_id}/toggle")
def toggle_category(
    category_id: int,
    _: None = Depends(require_csrf),
    _user: Employee = Depends(require_permission("categories.manage")),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Activate or deactivate a category without deleting referenced products."""
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="Category not found.")

    category.is_active = not category.is_active
    db.commit()
    return RedirectResponse(
        url="/admin/categories?msg=Category+status+updated",
        status_code=status.HTTP_303_SEE_OTHER,
    )
