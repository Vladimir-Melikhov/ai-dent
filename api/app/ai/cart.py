"""Корзина и КП глазами api: та же формула цены, что в Django.

Формула: price_rub товара (её считает Django) + доплаты опций по курсу ЦБ, до копеек.
Опции выбираются только у установок GREEN DENT (галочка unit_variants, см. variants.py); у остальных цена = price_rub.
"""

import datetime
import uuid
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..chat.owner import Owner
from ..db.models import CartItem, CurrencyRate, Product, ProductOption, Quote
from . import variants
from .mounts import clean_mount, mount_choices, with_mount

MOSCOW = ZoneInfo("Europe/Moscow")
KOPECK = Decimal("0.01")
QUOTE_VALID_DAYS = 14


def today() -> datetime.date:
    return datetime.datetime.now(MOSCOW).date()


def to_rub(amount: Decimal, rate: Decimal) -> Decimal:
    return (amount * rate).quantize(KOPECK, rounding=ROUND_HALF_UP)


async def rate_on(session: AsyncSession, currency: str, date: datetime.date | None = None) -> Decimal | None:
    if currency == "RUB":
        return Decimal(1)
    return await session.scalar(
        select(CurrencyRate.rate)
        .where(CurrencyRate.currency == currency, CurrencyRate.date <= (date or today()))
        .order_by(CurrencyRate.date.desc()).limit(1)
    )


def option_ids(selected_options) -> list[int]:
    ids = (selected_options or {}).get("option_ids") if isinstance(selected_options, dict) else None
    return [int(i) for i in ids or [] if str(i).isdigit()]


async def unit_price_rub(session: AsyncSession, item: CartItem, product: Product) -> Decimal | None:
    if product.price_rub is None:
        return None
    ids = option_ids(item.selected_options)
    if not ids:
        return product.price_rub
    deltas = (await session.scalars(
        select(ProductOption.price_delta).where(ProductOption.product_id == product.id, ProductOption.id.in_(ids))
    )).all()
    if not deltas:
        return product.price_rub
    rate = await rate_on(session, product.currency)
    return product.price_rub + sum((to_rub(d, rate) for d in deltas), Decimal(0))


def owner_filter(owner: Owner):
    if owner.user_id is not None:
        return CartItem.user_id == owner.user_id
    return (CartItem.session_id == owner.session_id) & CartItem.user_id.is_(None)


def money(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


async def cart_summary(session: AsyncSession, owner: Owner) -> dict:
    items = (await session.scalars(
        select(CartItem).where(owner_filter(owner)).order_by(CartItem.created_at.desc(), CartItem.id.desc())
    )).all()
    lines = []
    total = Decimal(0)
    for item in items:
        product = await session.get(Product, item.product_id, options=[selectinload(Product.brand),
                                                                       selectinload(Product.options)])
        unit = await unit_price_rub(session, item, product)
        line = unit * item.quantity if unit is not None else None
        total += line or 0
        chosen = line_options(product, item)
        lines.append({
            "product_id": product.id, "name": variants.with_variant(product.name, chosen), "brand": product.brand.name,
            **({"option_ids": [o.id for o in chosen]} if chosen else {}),
            "quantity": item.quantity, "unit_price_rub": money(unit), "line_total_rub": money(line),
        })
    return {"items": lines, "total_rub": money(total), "count": len(lines)}


def line_options(product: Product, item: CartItem) -> list:
    """Выбранные варианты строки корзины в порядке строк товара; не установка GREEN DENT — пусто."""
    if not product.unit_variants:
        return []
    ids = set(option_ids(item.selected_options))
    return [o for o in product.options if o.id in ids]


def pick_options(product: Product, wanted) -> list:
    """Варианты установки GREEN DENT для корзины и КП (по одному из группы, чужое — базовый); у остальных — пусто."""
    return variants.pick(product.options, wanted) if product.unit_variants else []


async def allowed_product(session: AsyncSession, product_id: int) -> tuple[Product | None, str | None]:
    """То же правило допуска, что в Django: активен и есть цена в рублях; остаток не важен."""
    product = await session.get(Product, product_id, options=[selectinload(Product.content_blocks),
                                                               selectinload(Product.category),
                                                               selectinload(Product.options)])
    if product is None or not product.is_active:
        return None, "товара нет в каталоге"
    if product.price_rub is None or product.price_rub <= 0:
        return None, "цена по запросу — предложи заявку менеджеру"
    return product, None


async def set_quantity(session: AsyncSession, owner: Owner, product_id: int, quantity: int,
                       option_ids: list[int] | None = None) -> str | None:
    """Идемпотентно: количество устанавливается, 0 — удалить. Возвращает текст ошибки или None.

    Установка GREEN DENT: строка — товар и набор вариантов (без option_ids — базовый); 0 без option_ids убирает
    все строки товара. У остальных товаров option_ids не действуют: одна строка на товар, как раньше."""
    if quantity == 0 and option_ids is None:
        await session.execute(delete(CartItem).where(owner_filter(owner), CartItem.product_id == product_id))
        return None
    product, reason = await allowed_product(session, product_id)
    chosen = pick_options(product, option_ids) if product is not None else []
    variant = variants.key(chosen)
    existing = await session.scalar(
        select(CartItem).where(owner_filter(owner), CartItem.product_id == product_id, CartItem.variant == variant)
    )
    if quantity == 0:
        if existing is not None:
            await session.execute(delete(CartItem).where(CartItem.id == existing.id))
        return None
    if reason:
        return reason
    if existing is not None:
        existing.quantity = quantity
        existing.updated_at = datetime.datetime.now(datetime.timezone.utc)
    else:
        session.add(CartItem(user_id=owner.user_id, session_id=None if owner.user_id is not None else owner.session_id,
                             product_id=product_id, quantity=quantity, variant=variant,
                             selected_options={"option_ids": [o.id for o in chosen]} if chosen else {}))
    try:
        await session.flush()
    except IntegrityError:
        return "корзина изменилась одновременно на сайте — запроси её заново через get_cart"
    return None


def _flatten(characteristics) -> list[list]:
    """«Главное о товаре» как на сайте и в КП из панели: группы «название → список пунктов».

    Копия panel.services._flatten: api и Django — отдельные сервисы, общего кода у них нет."""
    pairs = []
    if isinstance(characteristics, dict):
        for key, value in characteristics.items():
            if isinstance(value, dict):
                pairs += [(k, v) for k, v in value.items()]
            else:
                pairs.append((key, value))
    elif isinstance(characteristics, list):
        for item in characteristics:
            if isinstance(item, dict):
                label = item.get("label") or item.get("title") or item.get("name") or item.get("key") or ""
                pairs.append((label, item.get("value", item.get("values", item.get("items")))))
            elif item:
                pairs.append(("", item))
    result = []
    for key, value in pairs:
        items = value if isinstance(value, (list, tuple)) else [value]
        items = [" ".join(str(v).split()) for v in items if v is not None and str(v).strip()]
        if items:
            result.append([str(key).strip(), items])
    return result


def product_details(product: Product) -> dict:
    """Группы описания для КП; нет характеристик — строки списков из блоков контента."""
    groups = _flatten(product.characteristics)
    if not groups:
        for block in product.content_blocks:
            for item in block.data if isinstance(block.data, list) else []:
                if isinstance(item, dict):
                    label = str(item.get("label") or item.get("title") or item.get("name") or "").strip()
                    value = str(item.get("value") or "").strip()
                    if label or value:
                        groups.append([label, [value]] if label and value else [label or value, []])
    return {"groups": groups} if groups else {}


async def quote_lines(session: AsyncSession, positions: list[tuple]) -> list[dict]:
    """Снапшот позиций КП в рублях; у валютных — исходная цена и курс на дату КП.

    Позиция — товар, количество, крепление микроскопа и (у установки GREEN DENT) id вариантов: крепления у модели
    нет — строка без него; вариантов не передали или чужие — базовые, цена — с доплатой за выбранные."""
    lines = []
    for product_id, quantity, mount, *rest in positions:
        product, reason = await allowed_product(session, product_id)
        if reason:
            raise ValueError(f"товар {product_id}: {reason}")
        chosen = pick_options(product, rest[0] if rest else None)
        unit = product.price_rub
        if chosen:
            rate = await rate_on(session, product.currency)
            unit = product.price_rub + sum((to_rub(o.price_delta, rate) for o in chosen), Decimal(0))
        mount = clean_mount(product, mount)
        if not mount and (choices := mount_choices(product)):
            # КП на микроскоп — только с креплением: его называет клиент, консультант сам не подставляет
            raise ValueError(f"{product.name}: КП на микроскоп — только с креплением. Клиент его не назвал или у модели "
                             f"такого нет: спроси, какое нужно ({', '.join(choices)}), и повтори с mount")
        lines.append({
            "product_id": product.id, "name": with_mount(variants.with_variant(product.name, chosen), mount),
            "quantity": quantity, **({"mount": mount} if mount else {}),
            **({"options": [{"id": o.id, "name": o.name, "value": o.value, "price_delta": str(o.price_delta)}
                            for o in chosen]} if chosen else {}),
            "unit_price_rub": str(unit), "line_total_rub": str(unit * quantity),
            "source_price": str(product.price), "source_currency": product.currency,
            "exchange_rate": str(await rate_on(session, product.currency)) if product.currency != "RUB" else None,
            **product_details(product),
        })
    return lines


async def create_quote(session: AsyncSession, owner: Owner, positions: list[tuple]) -> Quote:
    lines = await quote_lines(session, positions)
    quote_id = uuid.uuid4()
    quote = Quote(
        id=quote_id, number=f"KP-{today():%Y%m%d}-{quote_id.hex[:6].upper()}",
        conversation_id=owner.conversation_id, user_id=owner.user_id,
        session_id=None if owner.user_id is not None else owner.session_id,
        items=lines, total=sum((Decimal(l["line_total_rub"]) for l in lines), Decimal(0)),
        valid_until=today() + datetime.timedelta(days=QUOTE_VALID_DAYS),
    )
    session.add(quote)
    await session.flush()
    return quote


def quote_card(quote: Quote) -> dict:
    """Виджет КП: номер, сумма, срок, ссылка на PDF — его рендерит Django при скачивании."""
    return {
        "widget": "quote", "number": quote.number, "total": money(quote.total),
        "valid_until": quote.valid_until.isoformat(), "items_count": len(quote.items),
        "url": f"/chat/quote/{quote.id}/",
    }
