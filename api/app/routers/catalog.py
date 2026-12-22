import math
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import Select, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from ..config import get_settings
from ..db.categories import tree_order, with_subcategories
from ..db.engine import get_session
from ..ai import variants
from ..ai.cart import rate_on, to_rub
from ..db.models import Brand, Category, Product
from ..schemas.catalog import (
    BrandOut, CategoryOut, LoupeDemoOut, ProductDetailOut, ProductListItemOut, ProductPageOut, VariantGroupOut,
    VariantOptionOut,
)

router = APIRouter(prefix="/api/catalog", tags=["catalog"])

SortOption = Literal["priority", "price_asc", "price_desc", "new"]
TopCategory = aliased(Category)


def _apply_filters(
    stmt: Select,
    category: str | None,
    brand: str | None,
    price_min: float | None,
    price_max: float | None,
    q: str | None,
) -> Select:
    stmt = stmt.where(Product.is_active.is_(True))
    if category:
        # Верхняя категория показывает и товары своих подкатегорий: «Оптика» — лупы, осветители, микроскопы
        stmt = stmt.where(Product.category_id.in_(with_subcategories(Category.slug == category)))
    if brand:
        stmt = stmt.join(Product.brand).where(Brand.slug == brand)
    # Цены сравниваются в рублях: у валютных товаров price — в долларах или евро
    if price_min is not None:
        stmt = stmt.where(Product.price_rub >= price_min)
    if price_max is not None:
        stmt = stmt.where(Product.price_rub <= price_max)
    if q:
        stmt = stmt.where(Product.name.ilike(f"%{q}%"))
    return stmt


@router.get("/products", response_model=ProductPageOut)
async def list_products(
    session: AsyncSession = Depends(get_session),
    category: str | None = Query(None, description="slug категории"),
    brand: str | None = Query(None, description="slug бренда"),
    price_min: float | None = Query(None, ge=0),
    price_max: float | None = Query(None, ge=0),
    q: str | None = Query(None, max_length=200, description="поиск по названию"),
    sort: SortOption = Query("priority"),
    page: int = Query(1, ge=1),
    page_size: int | None = Query(None, ge=1),
):
    settings = get_settings()
    effective_page_size = min(page_size or settings.default_page_size, settings.max_page_size)

    count_stmt = _apply_filters(
        select(func.count(Product.id)), category, brand, price_min, price_max, q
    )
    total = (await session.execute(count_stmt)).scalar_one()

    data_stmt = _apply_filters(
        select(Product).options(
            selectinload(Product.category),
            selectinload(Product.brand),
            selectinload(Product.images),
        ),
        category, brand, price_min, price_max, q,
    )

    if sort == "price_asc":
        data_stmt = data_stmt.order_by(Product.price_rub.asc().nulls_last())
    elif sort == "price_desc":
        data_stmt = data_stmt.order_by(Product.price_rub.desc().nulls_last())
    elif sort == "new":
        data_stmt = data_stmt.order_by(Product.created_at.desc())
    else:
        # По умолчанию — разделами в порядке каталога (верхняя категория, под ней её подкатегории), внутри раздела —
        # «Приоритет» товара, потом название. Так и общий список, и поиск по всем разделам начинаются с оптики
        data_stmt = (
            data_stmt.join(Product.category)
            .outerjoin(TopCategory, TopCategory.id == Category.parent_id)
            .order_by(
                func.coalesce(TopCategory.sort_order, Category.sort_order),
                func.coalesce(TopCategory.name, Category.name),
                case((Category.parent_id.is_(None), -1), else_=Category.sort_order),
                Category.name,
                Product.priority.desc(),
                Product.name.asc(),
            )
        )

    data_stmt = data_stmt.offset((page - 1) * effective_page_size).limit(effective_page_size)
    products = (await session.execute(data_stmt)).scalars().all()

    return ProductPageOut(
        items=[ProductListItemOut.model_validate(p) for p in products],
        page=page,
        page_size=effective_page_size,
        total=total,
        total_pages=max(1, math.ceil(total / effective_page_size)) if total else 1,
    )


@router.get("/products/{slug}", response_model=ProductDetailOut)
async def get_product(slug: str, session: AsyncSession = Depends(get_session)):
    stmt = (
        select(Product)
        .where(Product.slug == slug, Product.is_active.is_(True))
        .options(
            selectinload(Product.category),
            selectinload(Product.brand),
            selectinload(Product.images),
            selectinload(Product.options),
            selectinload(Product.content_blocks), 
        )
    )
    product = (await session.execute(stmt)).scalar_one_or_none()
    if product is None:
        raise HTTPException(status_code=404, detail="Товар не найден")
    out = ProductDetailOut.model_validate(product)
    if product.unit_variants and product.options:
        out.variants = await variant_groups(session, product)
    if product.is_loupe and product.loupe_demo:
        out.loupe_showcase = await loupe_demo(session)
    return out


async def variant_groups(session: AsyncSession, product: Product) -> list[VariantGroupOut]:
    """Подача и обивка установки GREEN DENT с доплатой в рублях — той же, что попадёт в корзину и счёт."""
    rate = await rate_on(session, product.currency)
    if rate is None:
        return []
    return [VariantGroupOut(name=name, options=[
        VariantOptionOut(id=o.id, value=o.value, price_delta_rub=to_rub(o.price_delta, rate)) for o in rows])
        for name, rows in variants.groups(product.options).items()]


async def loupe_demo(session: AsyncSession) -> LoupeDemoOut | None:
    """Один блок на все лупы: бренды, у которых есть активные бинокулярные лупы, с их увеличениями."""
    loupes = (await session.execute(
        select(Product).where(Product.is_loupe.is_(True), Product.is_active.is_(True))
        .options(selectinload(Product.brand), selectinload(Product.loupe_options))
        .order_by(Product.priority.desc(), Product.name.asc())
    )).scalars().all()
    brands: dict[int, dict] = {}
    for p in loupes:
        if not p.loupe_options:
            continue
        brand = brands.setdefault(p.brand.id, {"name": p.brand.name, "slug": p.brand.slug, "loupes": []})
        brand["loupes"].append({"name": p.name, "slug": p.slug,
                                "zooms": [{"zoom": o.zoom, "field": o.field_of_view} for o in p.loupe_options]})
    return LoupeDemoOut(brands=list(brands.values())) if brands else None


@router.get("/categories", response_model=list[CategoryOut])
async def list_categories(session: AsyncSession = Depends(get_session)):
    result = await session.execute(select(Category))
    return tree_order(list(result.scalars().all()))


@router.get("/brands", response_model=list[BrandOut])
async def list_brands(
    category: str | None = Query(None, description="slug категории: только бренды, у которых в ней есть товары"),
    session: AsyncSession = Depends(get_session),
):
    # Только бренды с товарами на сайте; с категорией — с товарами в ней или её подкатегориях
    # (выбрал «Оптику» — Sirona в списке брендов не появится)
    products = select(Product.brand_id).where(Product.is_active.is_(True))
    if category:
        products = products.where(Product.category_id.in_(with_subcategories(Category.slug == category)))
    result = await session.execute(select(Brand).where(Brand.id.in_(products)).order_by(Brand.name))
    return result.scalars().all()
