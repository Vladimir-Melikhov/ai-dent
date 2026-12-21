"""Инструменты агента.

Схемы строгие (strict); ограничения, которых строгие схемы не поддерживают (min/max,
длины, размеры массивов), проверяет pydantic до выполнения. Владелец берётся из
соединения, цены в аргументах не принимаются.
"""

import json
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Awaitable, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Text, and_, case, cast, func, literal, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..chat.owner import Owner
from ..db.categories import with_subcategories
from ..db.models import Brand, Category, Conversation, Message, Product, Quote
from ..schemas.catalog import ProductListItemOut
from . import cart, mounts, variants
from .masking import mask_pii

MAX_CHARACTERISTICS = 6
MAX_COMPARISON_ROWS = 25
MAX_DESCRIPTION = 3000


@dataclass
class ToolContext:
    owner: Owner
    session: AsyncSession


@dataclass
class ToolOutput:
    result: dict
    widget: dict | None = None  # что показать клиенту: хранятся только id, данные — при выдаче
    cart_changed: bool = False


@dataclass
class Tool:
    name: str
    description: str
    args: type[BaseModel]
    schema: dict
    run: Callable[[ToolContext, BaseModel], Awaitable[ToolOutput]]
    status: str  # что показать в индикаторе, пока инструмент работает
    mutating: bool = False  # меняет данные — выполняется по очереди, в транзакции хода

    def definition(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.schema, "strict": True}


class ToolError(Exception):
    """Ошибка, понятная модели: уходит результатом с is_error, модель может исправиться."""


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


def obj(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


# --- общее


def money(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def key_characteristics(characteristics: dict | None) -> dict:
    items = list((characteristics or {}).items())[:MAX_CHARACTERISTICS]
    return {str(k): v for k, v in items}


def brief(product: Product) -> dict:
    """Карточка для модели: цена — в рублях, та же, что попадёт в корзину и счёт."""
    data = {
        "id": product.id,
        "name": product.name,
        "brand": product.brand.name,
        "category": product.category.name,
        "price_rub": money(product.price_rub),
        "characteristics": key_characteristics(product.characteristics),
    }
    if product.currency != "RUB":
        data["catalog_price"] = {"amount": money(product.price), "currency": product.currency}
    if product.price_rub is None:
        data["price_note"] = "цена по запросу: курса валюты нет"
    if loupe_view(product):
        data["loupe_options"] = "есть: блок выбора show_loupe — только когда клиент просит оформить или купить"
    if choices := mounts.mount_choices(product):
        data["mounts"] = choices
    if product.unit_variants and product.options:
        data["variants"] = variant_view(product)
    return data


def variant_view(product: Product) -> dict:
    """Установка GREEN DENT: что выбирают, варианты с доплатой; price_rub — за первые (базовые) варианты."""
    return {
        "groups": [{"name": name, "options": [{"id": o.id, "value": o.value, "surcharge_rub": money(o.price_delta)}
                                              for o in rows]}
                   for name, rows in variants.groups(product.options).items()],
        "note": VARIANTS_NOTE,
    }


VARIANTS_NOTE = ("price_rub — за первый вариант в каждой группе; другой вариант — с доплатой surcharge_rub. "
                 "Уточни у клиента и передай id выбранного в option_ids в cart_set_item или create_quote; "
                 "не уточнил — ничего не передавай, будет первый вариант")


def _with_relations(stmt):
    return stmt.options(selectinload(Product.brand), selectinload(Product.category), selectinload(Product.images),
                          selectinload(Product.options),
                          selectinload(Product.loupe_options), selectinload(Product.loupe_distances),
                          selectinload(Product.loupe_ipds))


async def active_products(session: AsyncSession, ids: list[int]) -> list[Product]:
    """Активные товары в порядке ids."""
    rows = (await session.scalars(_with_relations(
        select(Product).where(Product.id.in_(ids), Product.is_active.is_(True))
    ))).all()
    by_id = {p.id: p for p in rows}
    return [by_id[i] for i in ids if i in by_id]


async def product_cards(session: AsyncSession, ids: list[int]) -> list[dict]:
    """Данные карточек для виджета — в формате каталога сайта (productCard в api.js)."""
    return [ProductListItemOut.model_validate(p).model_dump(mode="json") for p in await active_products(session, ids)]


def comparison_table(products: list[Product]) -> dict:
    """Полная таблица — для модели: все характеристики товаров."""
    rows: list[str] = []
    for product in products:
        for key in (product.characteristics or {}):
            if key not in rows:
                rows.append(str(key))
    rows = rows[:MAX_COMPARISON_ROWS]
    return {
        "products": [
            {"id": p.id, "slug": p.slug, "name": p.name, "brand": p.brand.name, "country": p.brand.country or "",
             "price_rub": money(p.price_rub)}
            for p in products
        ],
        "rows": [
            {"name": key, "values": [(p.characteristics or {}).get(key, "—") for p in products]}
            for key in rows
        ],
    }


COMPARE_SHOWN = 4  # главных параметров в карточке; остальные отличия — под кнопкой
# Светофильтры у микроскопов — главная строка, как увеличение и освещение: в них же режимы TrueLight, NoGlare,
# флуоресценция (у Zeiss Essential их нет, у Classic Plus и Premium — опция)
KEY_WORDS = ("увеличен", "поле обзор", "глубин", "вес", "мощност", "освещ", "светофильтр", "матриц", "разрешен")
COMPARE_SAME = 4  # общих характеристик в блоке «Одинаково у всех»
MAX_FACT_LEN = 70  # длиннее — это маркетинговая фраза, а не характеристика; при 40 из сравнения выпадали увеличение
                   # «6 ступеней — 2,3×, 3,8×, …» у Alltion и Zumax, освещение у Zumax, крепление у Zeiss
MAX_LABEL_LEN = 24
CATEGORY_PREFIX = re.compile(r"^бинокуляр\w*\s+луп\w*\s+", re.IGNORECASE)
# В шапке колонки сравнения — только модель, как у луп: тип товара уже в заголовке таблицы, бренд — строкой ниже
TYPE_PREFIX = re.compile(r"^(бинокуляр\w*\s+луп\w*|интраоральн\w*\s+сканер\w*|стоматологическ\w*\s+установк\w*"
                         r"|осветител\w*|микроскоп\w*)\s+", re.IGNORECASE)


def model_name(name: str, brand: str) -> str:
    """«Интраоральный сканер Shining 3D Aoralscan Elf» → «Aoralscan Elf», «Carl Zeiss EXTARO 300» → «EXTARO 300»."""
    rest = TYPE_PREFIX.sub("", name)
    if brand and rest.lower().startswith(brand.lower() + " "):
        rest = rest[len(brand) + 1:]
    return rest.strip() or name
HIDDEN_WORDS = ("рабоч",)  # рабочее расстояние зависит от посадки: в сравнение не выносим

def short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def facts(characteristics: dict | None) -> dict[str, str]:
    """Плоские пары «название → значение». Характеристики бывают словарём значений или группами
    списков «Название: значение»; строки без двоеточия — описания преимуществ, в сравнение не идут."""
    result: dict[str, str] = {}

    def put(key: str, value) -> None:
        key = key.strip()
        text = " / ".join(map(str, value)) if isinstance(value, list) else str(value).strip()
        if key and text and len(key) <= 40 and len(text) <= MAX_FACT_LEN and key not in result:
            result[key] = text

    for key, value in (characteristics or {}).items():
        if isinstance(value, list):
            for line in value:
                name, sep, rest = str(line).partition(":")
                if sep:
                    put(name, rest.strip())
        elif isinstance(value, dict):
            for name, inner in value.items():
                put(str(name), inner)
        else:
            put(str(key), value)
    return result


LOUPE_ROWS = (("Увеличение", None), ("Поле обзора", None), ("Глубина фокуса", "loupe_depth"), ("Вес", "loupe_weight"),
              ("Угол наклона", "loupe_tilt"), ("Вертикальная регулировка", "loupe_vertical"),
              ("Оптическая система", "loupe_optics"), ("Система крепления", "loupe_mount"))


def field_of_view(options) -> str:
    """Поле обзора по увеличениям: одно значение — как есть, несколько — диапазон «от–до мм»."""
    values = [o.field_of_view.strip() for o in options if (o.field_of_view or "").strip()]
    if not values:
        return "—"
    nums = [re.search(r"\d+(?:[.,]\d+)?", v) for v in values]
    if len(set(values)) == 1 or not all(nums):
        return " / ".join(dict.fromkeys(values))
    figures = [float(m.group().replace(",", ".")) for m in nums]
    unit = re.sub(r"^[\d.,\s–-]+", "", values[0])
    fmt = lambda x: f"{x:g}"
    return f"{fmt(min(figures))}–{fmt(max(figures))} {unit}".strip()


ZOOM_MARK = re.compile(r"(?<=\d)\s*(?:[xхX×]|крат\w*)", re.IGNORECASE)
ZOOM_ONLY = re.compile(r"[\d.\s/;,–—-]+")
ZOOM_NUMBER = re.compile(r"\d+(?:\.\d+)?(?!\s*[–—-]\s*\d)(?![\d.])")


def zoom_text(value: str) -> str:
    """Увеличение одним видом: «3» → «3×», «2.5x / 3,0х» → «2.5× / 3.0×», «4–25x» → «4–25×».
    Если кроме чисел есть слова — значение не трогаем."""
    if not isinstance(value, str) or value == "—":
        return value
    text = ZOOM_MARK.sub("", re.sub(r"(?<=\d),(?=\d)", ".", value)).strip()
    if not text or not ZOOM_ONLY.fullmatch(text):
        return value
    text = re.sub(r"\s*/\s*", " / ", re.sub(r"\s*[–—-]\s*", "–", text))  # тире и разделители — как в мм и г
    return ZOOM_NUMBER.sub(lambda m: m.group(0) + "×", text)


# --- Единицы в сравнении: «200мм», «0,2 м», «5 см», «60гр», «0-40 град» → «200 мм», «50 мм», «60 г», «0–40°» ---

MEASURE_UNITS = (  # (как пишут, во что приводим, множитель)
    (r"мм|mm|миллиметр\w*", "мм", 1), (r"см|cm|сантиметр\w*", "мм", 10),
    (r"кг|kg|килограмм\w*", "кг", 1), (r"гр?\.?|g|gr|грамм\w*", "г", 1),
    (r"°|град\w*|deg", "°", 1),
)
MEASURE_TOKEN = re.compile(r"(?<![А-Яа-яЁёA-Za-z])(" + "|".join(u for u, _, _ in MEASURE_UNITS) + r")(?![А-Яа-яЁёA-Za-z])",
                           re.IGNORECASE)
MEASURE_ONLY = re.compile(r"(?:(до|от|около|~|≈)\s*)?\d+(?:\.\d+)?(?:\s*(?:[–—-]|/|;|,)\s*\d+(?:\.\d+)?)*")
MEASURE_KINDS = (  # подпись строки → единица по умолчанию (для голого числа в сравнении луп)
    (("поле обзор", "поле зрени", "глубин", "регулировк", "межзрачк", "расстоян"), "мм"),
    (("вес", "масса"), "г"),
    (("угол", "наклон"), "°"),
)


def unit_of(key: str) -> str | None:
    low = key.lower()
    return next((unit for words, unit in MEASURE_KINDS if any(w in low for w in words)), None)


def measure_text(value: str, default_unit: str | None = None) -> str:
    """Число с единицей одним видом: пробел перед единицей, тире в диапазоне, точка в дробях, см → мм.
    Слова кроме «до/от/около» или разные единицы в одном значении — оставляем как есть."""
    if not isinstance(value, str) or value == "—":
        return value
    text = re.sub(r"(?<=\d),(?=\d)", ".", value.strip())
    found = [next((target, k) for pattern, target, k in MEASURE_UNITS if re.fullmatch(pattern, m.group(1), re.IGNORECASE))
             for m in MEASURE_TOKEN.finditer(text)]
    if len({unit for unit, _ in found}) > 1 or len({k for _, k in found}) > 1:
        return value
    unit, factor = found[0] if found else (default_unit, 1)
    core = re.sub(r"\s+", " ", MEASURE_TOKEN.sub(" ", text)).strip()
    span = re.fullmatch(r"от\s*(\d+(?:\.\d+)?)\s*до\s*(\d+(?:\.\d+)?)", core)
    if span:
        core = f"{span[1]}–{span[2]}"
    if not unit or not MEASURE_ONLY.fullmatch(core):
        return value
    if unit == "кг" and all(float(n) < 1 for n in re.findall(r"\d+(?:\.\d+)?", core)):
        unit, factor = "г", 1000  # «0,05 кг» рядом с «50 г» — тоже в граммах
    if factor != 1:
        core = re.sub(r"\d+(?:\.\d+)?", lambda m: f"{float(m.group()) * factor:g}", core)
    core = re.sub(r"\s*[–—-]\s*", "–", core)
    core = re.sub(r"\s*/\s*", " / ", core)
    core = re.sub(r"\s*([;,])\s*", r"\1 ", core)
    core = re.sub(r"^(до|от|около)(?=\d)", r"\1 ", core)
    return core + unit if unit == "°" else f"{core} {unit}"


# Одни и те же параметры луп в характеристиках называют по-разному — в сравнении одна строка
LOUPE_KEY_NAMES = (
    (("увеличен",), "Увеличение"), (("поле обзор", "поле зрени"), "Поле обзора"), (("глубин",), "Глубина фокуса"),
    (("вес", "масса"), "Вес"), (("угол", "наклон"), "Угол наклона"), (("вертикальн",), "Вертикальная регулировка"),
    (("оптическ",), "Оптическая система"), (("крепл",), "Система крепления"),
)


def loupe_key(key: str) -> str:
    low = key.lower()
    return next((name for words, name in LOUPE_KEY_NAMES if any(low.startswith(w) or f" {w}" in low for w in words)), key)


def loupe_specs(product: Product) -> dict[str, str]:
    """Параметры лупы для сравнения — только из обязательных полей карточки товара."""
    specs = {"Увеличение": " / ".join(o.zoom for o in product.loupe_options) or "—",
             "Поле обзора": field_of_view(product.loupe_options)}
    for label, attr in LOUPE_ROWS[2:]:
        specs[label] = (getattr(product, attr, "") or "").strip() or "—"
    return specs


def comparison_view(products: list[Product]) -> dict:
    """Сравнение для чата: карточки рядом — цена, пометка «кому подходит», 3 главных параметра.
    Остальные отличия — под кнопкой, общее — блоком «Одинаково у всех» (название и значение отдельно)."""
    all_loupes = all(getattr(p, "is_loupe", False) for p in products)
    # Лупы в сравнении: у отмеченных галочкой — только поля лупы из карточки, у остальных — характеристики
    # с теми же названиями строк. Строки луп идут первыми и показываются всегда
    loupe_mode = any(getattr(p, "is_loupe", False) for p in products) or all(CATEGORY_PREFIX.match(p.name) for p in products)

    def specs_of(p) -> dict[str, str]:
        if getattr(p, "is_loupe", False):
            return loupe_specs(p)
        table: dict[str, str] = {}
        for k, v in facts(p.characteristics).items():
            if not any(w in k.lower() for w in HIDDEN_WORDS):
                table.setdefault(loupe_key(k) if loupe_mode else k, v)
        return table

    per_product = [specs_of(p) for p in products]
    # Значения одним видом: увеличение «3×», длины в мм, вес в г, углы в °; голое число у луп — с единицей
    def tidy(key: str, value: str) -> str:
        if "увеличен" in key.lower():
            return zoom_text(value)
        unit = unit_of(key)
        return measure_text(value, unit if loupe_mode else None) if unit else value

    per_product = [{k: tidy(k, v) for k, v in table.items()} for table in per_product]
    keys: list[str] = [name for name, _ in LOUPE_ROWS] if loupe_mode else []
    for table in per_product:
        for key in table:
            if key not in keys:
                keys.append(key)
    if loupe_mode:  # ни у кого нет значения — строки нет (кроме четырёх главных)
        keys = [k for i, k in enumerate(keys) if i < COMPARE_SHOWN or any(t.get(k, "—") != "—" for t in per_product)]
    # Ключевые параметры показываем всегда, даже если у моделей они совпадают; остальное — только отличия
    def rank(key: str) -> int:
        low = key.lower()
        return next((i for i, word in enumerate(KEY_WORDS) if word in low), len(KEY_WORDS))

    key_keys = (keys[:COMPARE_SHOWN] if loupe_mode
                else sorted((k for k in keys if rank(k) < len(KEY_WORDS)), key=rank)[:COMPARE_SHOWN])
    rows, different, same = [], [], []
    for key in keys:
        values = [table.get(key, "—") for table in per_product]
        row = {"name": short(key, MAX_LABEL_LEN), "values": values}
        if key in key_keys:
            continue
        if len(set(values)) == 1:
            if values[0] != "—":
                same.append({"name": row["name"], "value": values[0]})
        else:
            different.append(row)
    rows = [{"name": short(k, MAX_LABEL_LEN), "values": [t.get(k, "—") for t in per_product]} for k in key_keys]
    # Если ключевых мало, добираем отличиями, известными у нескольких товаров
    different.sort(key=lambda row: row["values"].count("—"))
    while len(rows) < COMPARE_SHOWN and different:
        rows.append(different.pop(0))
    view = comparison_table(products)
    badges = {p.id: getattr(p, "badge", "") for p in products}  # метка из админки: «Хит», «Лучший выбор»
    images = {p.id: getattr(p, "primary_image_path", None) for p in products}  # фото товара в шапке колонки
    prices = [p["price_rub"] for p in view["products"]]
    cheapest = min(prices) if all(v is not None for v in prices) and len(set(prices)) > 1 else None
    # Общее «Бинокулярные лупы» — заголовком над таблицей, а из названий убирается: место дороже.
    # Иначе заголовок — общая категория товаров или просто «Сравнение»
    categories = {p.category.name for p in products if getattr(p, "category", None)}
    title = ("Бинокулярные лупы" if all_loupes or all(CATEGORY_PREFIX.match(p["name"]) for p in view["products"])
             else categories.pop() if len(categories) == 1 else "Сравнение")
    for item in view["products"]:
        item["full_name"] = item["name"]
        item["name"] = short(model_name(item["name"], item["brand"]), 40)
        item["cheapest"] = cheapest is not None and item["price_rub"] == cheapest
        item["badge"] = badges.get(item["id"], "")
        item["image"] = images.get(item["id"])
    return {
        "title": title,
        "products": view["products"],
        "rows": rows,
        "more": different[:MAX_COMPARISON_ROWS],
        "same": same[:COMPARE_SAME],
    }


def loupe_view(product: Product) -> dict | None:
    """Данные блока бинокулярной лупы; без галочки или без увеличений — None (останутся карточка и текст)."""
    if not product.is_loupe or not product.loupe_options:
        return None
    individual = product.loupe_kind == "individual"
    return {
        "product": {"id": product.id, "slug": product.slug, "name": product.name, "brand": product.brand.name,
                    "price_rub": money(product.price_rub)},
        "kind": product.loupe_kind or None,
        "options": [{"zoom": o.zoom, **({"field": measure_text(o.field_of_view.strip(), "мм")}
                                        if (o.field_of_view or "").strip() else {})}
                    for o in product.loupe_options],
        # Рабочее расстояние от увеличения не зависит — свой список
        "distances": [d.distance for d in product.loupe_distances],
        # Межзрачковое расстояние нужно только индивидуальным лупам
        "ipds": [i.value for i in product.loupe_ipds] if individual else [],
    }


async def hydrate_widget(session: AsyncSession, widget: dict) -> dict | None:
    """Виджет с актуальными данными каталога: в истории хранятся только id."""
    kind = widget.get("widget")
    ids = widget.get("product_ids") or []
    if kind == "product_cards":
        cards = await product_cards(session, ids)
        return {"widget": kind, "products": cards} if cards else None
    if kind == "comparison":
        products = await active_products(session, ids)
        table = comparison_view(products)  # пометку ИИ (pick) в старых диалогах не показываем
        return {"widget": kind, "table": table} if len(products) >= 2 else None
    if kind == "loupe":
        products = await active_products(session, ids)
        view = loupe_view(products[0]) if products else None
        return {"widget": kind, **view} if view else None
    if kind == "quote":
        quote = await session.get(Quote, uuid.UUID(widget["quote_id"]))
        return cart.quote_card(quote) if quote else None
    if kind == "order_form" and widget.get("note"):
        return {"widget": kind, "note": widget["note"]}
    if kind in ("lead_form", "order_form"):
        return {"widget": kind}
    return None


# --- поиск по-русски без морфологии: отрезаем окончания, ищем подстроку

WORD_RE = re.compile(r"[\w.\-]+", re.UNICODE)


def stem(word: str) -> str:
    if word.isdigit() or not word.isalpha():
        return word
    if len(word) >= 6:
        return word[:-2]
    if len(word) >= 4:
        return word[:-1]
    return word


STOP_WORDS = {"для", "и", "в", "во", "на", "с", "со", "по", "от", "до", "под", "при", "без", "или", "из", "к", "о", "об"}


def search_terms(query: str) -> list[str]:
    words = [w.lower().strip(".-") for w in WORD_RE.findall(query or "")]
    return [stem(w) for w in words if len(w) >= 2 and w not in STOP_WORDS]


def _like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# --- catalog_overview


class OverviewArgs(Args):
    pass


async def run_overview(ctx: ToolContext, args: OverviewArgs) -> ToolOutput:
    stats = (await ctx.session.execute(
        select(Category.id, Category.name, Category.slug, Category.parent_id,
               func.count(Product.id), func.min(Product.price_rub), func.max(Product.price_rub))
        .outerjoin(Product, (Product.category_id == Category.id) & Product.is_active.is_(True))
        .group_by(Category.id).order_by(Category.name)
    )).all()
    names = {row[0]: row[1] for row in stats}
    parents = {row[0]: row[3] for row in stats}
    # У верхней категории — товары и цены вместе с подкатегориями: «Оптика» не пустая, если лупы лежат глубже
    totals = {cid: [count, low, high] for cid, _, _, _, count, low, high in stats}
    for cid, _, _, _, count, low, high in stats:
        parent, seen = parents.get(cid), {cid}
        while parent is not None and parent in totals and parent not in seen:
            seen.add(parent)
            total = totals[parent]
            total[0] += count
            total[1] = low if total[1] is None else (total[1] if low is None else min(total[1], low))
            total[2] = high if total[2] is None else (total[2] if high is None else max(total[2], high))
            parent = parents.get(parent)
    brands = (await ctx.session.execute(
        select(Brand.name, Brand.slug, Brand.country, func.count(Product.id))
        .outerjoin(Product, (Product.brand_id == Brand.id) & Product.is_active.is_(True))
        .group_by(Brand.id).order_by(Brand.name)
    )).all()
    return ToolOutput({
        "categories": [
            {"name": name, "slug": slug, "parent": names.get(parent), "products": totals[cid][0],
             "price_rub_from": money(totals[cid][1]), "price_rub_to": money(totals[cid][2])}
            for cid, name, slug, parent, *_ in stats
        ],
        "brands": [{"name": n, "slug": s, "country": c, "products": count} for n, s, c, count in brands],
    })


# --- search_products


class SearchArgs(Args):
    query: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=120)
    brand: str | None = Field(default=None, max_length=120)
    price_min: float | None = Field(default=None, ge=0)
    price_max: float | None = Field(default=None, ge=0)
    sort: Literal["relevance", "price_asc", "price_desc"] = "relevance"
    limit: int = Field(default=5, ge=1, le=10)


def _match(column_slug, column_name, value: str):
    return or_(func.lower(column_slug) == value.lower(), column_name.ilike(_like(value)))


async def run_search(ctx: ToolContext, args: SearchArgs) -> ToolOutput:
    base = (
        select(Product).join(Product.brand).join(Product.category)
        .where(Product.is_active.is_(True))
    )
    if args.category:
        # «Оптика» находит и лупы с микроскопами из её подкатегорий
        base = base.where(Product.category_id.in_(
            with_subcategories(_match(Category.slug, Category.name, args.category))))
    if args.brand:
        base = base.where(_match(Brand.slug, Brand.name, args.brand))
    if args.price_min is not None:
        base = base.where(Product.price_rub >= args.price_min)
    if args.price_max is not None:
        base = base.where(Product.price_rub <= args.price_max)

    haystack = func.concat_ws(
        " ", Product.name, func.coalesce(Product.sku, ""), Brand.name, Category.name,
        Product.description, cast(Product.characteristics, Text),
    )
    terms = search_terms(args.query or "")
    if args.sort == "price_asc":
        order = (Product.price_rub.asc().nulls_last(),)
    elif args.sort == "price_desc":
        order = (Product.price_rub.desc().nulls_last(),)
    else:
        # Сначала товары, у которых слова запроса в названии: «HL8200» — осветитель, а не лупы,
        # в описании которых он упомянут
        title = func.concat_ws(" ", Product.name, func.coalesce(Product.sku, ""), Brand.name)
        in_title = sum((case((title.ilike(_like(t)), 1), else_=0) for t in terms), literal(0))
        order = (in_title.desc(), Product.priority.desc(), Product.name.asc())

    async def fetch(condition):
        stmt = base.where(condition) if condition is not None else base
        return (await ctx.session.scalars(_with_relations(stmt.order_by(*order).limit(args.limit)))).all()

    loose = False
    if terms:
        products = await fetch(and_(*(haystack.ilike(_like(t)) for t in terms)))
        if not products and len(terms) > 1:
            # Ни один товар не подходит под все слова — ищем по любому из них
            loose = True
            products = await fetch(or_(*(haystack.ilike(_like(t)) for t in terms)))
    else:
        products = await fetch(None)
    result = {"products": [brief(p) for p in products]}
    if loose:
        result["note"] = "точных совпадений нет, показаны товары, подходящие под часть слов запроса"
    if not products:
        result["note"] = "в каталоге ничего не найдено"
    return ToolOutput(result)


# --- get_product


class ProductArgs(Args):
    product_id: int


def block_text(block) -> str:
    parts = [block.title, block.subtitle, block.body]
    for item in block.data or []:
        parts.append(json.dumps(item, ensure_ascii=False) if isinstance(item, (dict, list)) else str(item))
    return "\n".join(part for part in parts if part)


async def run_get_product(ctx: ToolContext, args: ProductArgs) -> ToolOutput:
    product = await ctx.session.scalar(
        _with_relations(select(Product).where(Product.id == args.product_id, Product.is_active.is_(True)))
        .options(selectinload(Product.content_blocks))
    )
    if product is None:
        raise ToolError(f"товара с id {args.product_id} в каталоге нет")
    data = brief(product)
    data.update({
        "sku": product.sku,
        "slug": product.slug,
        "description": (product.description or "")[:MAX_DESCRIPTION],
        "characteristics": product.characteristics or {},
        "content": [text for text in (block_text(b) for b in product.content_blocks) if text],
    })
    return ToolOutput(data)


# --- show_products / show_comparison


class ShowArgs(Args):
    product_ids: list[int] = Field(min_length=1, max_length=4)


class CompareArgs(Args):
    product_ids: list[int] = Field(min_length=2, max_length=3)


async def run_show(ctx: ToolContext, args: ShowArgs) -> ToolOutput:
    ids = list(dict.fromkeys(args.product_ids))
    products = await active_products(ctx.session, ids)
    if not products:
        raise ToolError("ни одного из этих товаров нет в каталоге")
    shown = [p.id for p in products]
    result = {"shown": [brief(p) for p in products]}
    missing = [i for i in ids if i not in shown]
    if missing:
        result["not_found"] = missing
    return ToolOutput(result, widget={"widget": "product_cards", "product_ids": shown})


async def root_categories(session: AsyncSession) -> dict[int, int]:
    """Категория → верхняя категория каталога (лупы и микроскопы в подкатегориях «Оптики» → «Оптика»)."""
    parents = dict((await session.execute(select(Category.id, Category.parent_id))).all())

    def root(cid: int) -> int:
        seen = set()
        while parents.get(cid) and cid not in seen:
            seen.add(cid)
            cid = parents[cid]
        return cid

    return {cid: root(cid) for cid in parents}


async def run_compare(ctx: ToolContext, args: CompareArgs) -> ToolOutput:
    ids = list(dict.fromkeys(args.product_ids))
    products = await active_products(ctx.session, ids)
    if len(products) < 2:
        raise ToolError("для сравнения нужно минимум два товара из каталога")
    # Лупу с наконечником сравнивать нечем — общих параметров нет, в таблице одни прочерки
    roots = await root_categories(ctx.session)
    if len({roots.get(p.category_id, p.category_id) for p in products}) > 1:
        names = ", ".join(dict.fromkeys(p.category.name for p in products))
        raise ToolError(f"сравнивать можно только товары одной категории каталога, а здесь разные: {names}. "
                        "Таблицу не показывай — объясни текстом, чем эти товары отличаются по назначению")
    shown = [p.id for p in products]
    return ToolOutput(comparison_table(products), widget={"widget": "comparison", "product_ids": shown})


class LoupeArgs(Args):
    product_id: int


async def run_loupe(ctx: ToolContext, args: LoupeArgs) -> ToolOutput:
    products = await active_products(ctx.session, [args.product_id])
    view = loupe_view(products[0]) if products else None
    if view is None:
        raise ToolError("у этого товара нет данных о вариантах увеличения: покажи его карточкой и расскажи по характеристикам")
    return ToolOutput(
        {"kind": view["kind"], "options": view["options"], "distances": view["distances"],
         "interpupillary_distances": view["ipds"], "price_rub": view["product"]["price_rub"]},
        widget={"widget": "loupe", "product_ids": [products[0].id]},
    )


# --- корзина (общая с витриной), КП, заявка


class EmptyArgs(Args):
    pass


class CartSetArgs(Args):
    product_id: int
    quantity: int = Field(ge=0, le=999)
    option_ids: list[int] | None = Field(default=None, max_length=5)


class QuoteItem(Args):
    product_id: int
    quantity: int = Field(ge=1, le=999)
    mount: str | None = Field(default=None, max_length=100)
    option_ids: list[int] | None = Field(default=None, max_length=5)


class QuoteArgs(Args):
    source: Literal["cart", "items"]
    items: list[QuoteItem] | None = Field(default=None, max_length=20)


class LeadArgs(Args):
    topic: str = Field(min_length=1, max_length=300)


class OrderFormArgs(Args):
    note: str = Field(default="", max_length=1000)


async def run_get_cart(ctx: ToolContext, args: EmptyArgs) -> ToolOutput:
    return ToolOutput(await cart.cart_summary(ctx.session, ctx.owner))


async def said_options(ctx: ToolContext, product_id: int, option_ids: list[int] | None) -> tuple[list[int] | None, bool]:
    """Варианты установки GREEN DENT — только те, что клиент назвал сам: базовый вариант группы проходит всегда,
    вариант с доплатой — если его слово есть в репликах клиента. Возвращает (id, что-то отброшено)."""
    if not option_ids:
        return option_ids, False
    product = await ctx.session.get(Product, product_id, options=[selectinload(Product.options)])
    if product is None or not product.unit_variants:
        return None, False
    base = {o.id for o in variants.pick(product.options)}
    said = await client_words(ctx)
    keep = [o.id for o in product.options if o.id in option_ids
            and (o.id in base or re.search(variant_stem(o.value), said))]
    return keep, len(keep) < len(set(option_ids) & {o.id for o in product.options})


def variant_stem(value: str) -> str:
    """«мягкая обивка» → «мягк»: основа первого слова, чтобы «мягкую», «мягкой» тоже считались."""
    word = value.lower().replace("ё", "е").split()[0]
    return re.escape(word[:-2] if len(word) > 4 else word)


VARIANT_DROPPED = (". Вариант с доплатой не попал: клиент его не называл, стоит базовый. Не говори, что он выбран — "
                   "спроси клиента, какой вариант ему нужен")


async def run_cart_set(ctx: ToolContext, args: CartSetArgs) -> ToolOutput:
    option_ids, dropped = await said_options(ctx, args.product_id, args.option_ids)
    error = await cart.set_quantity(ctx.session, ctx.owner, args.product_id, args.quantity, option_ids)
    if error:
        raise ToolError(error)
    summary = await cart.cart_summary(ctx.session, ctx.owner)
    if dropped:
        summary["note"] = (summary.get("note", "") + VARIANT_DROPPED).lstrip(". ")
    return ToolOutput(summary, cart_changed=True)


MOUNT_DROPPED = (". Крепление в КП не попало: клиент его не называл или у этой модели такого нет. Не говори, что оно "
                 "указано: его уточнит менеджер")

# Словами клиента: крепление попадает в КП, только если клиент сам его назвал, — сам консультант его не впишет
_FLOOR_WORDS = r"напол|на пол|колес|перекат|передвиж|мобильн|штатив|стационар"
MOUNT_WORDS = {
    mounts.WHEELS: _FLOOR_WORDS, mounts.FIXED: _FLOOR_WORDS, mounts.FLOOR: _FLOOR_WORDS, mounts.CEILING: r"потол",
    mounts.WALL: r"настен|на стен|к стен", mounts.TABLE: r"настол|на стол", mounts.UNIT: r"(на|к)\s+(\w+\s+)?установк",
}


async def client_words(ctx: ToolContext) -> str:
    """Всё, что клиент написал в этом диалоге сам (и кнопками)."""
    rows = await ctx.session.scalars(select(Message.content).where(
        Message.conversation_id == ctx.owner.conversation_id, Message.role == Message.USER))
    return "\n".join(rows).lower().replace("ё", "е")


async def run_create_quote(ctx: ToolContext, args: QuoteArgs) -> ToolOutput:
    if args.source == "items":
        if not args.items:
            raise ToolError("для source=items нужен список items")
        said = await client_words(ctx) if any(i.mount for i in args.items) else ""
        positions, variant_dropped = [], False
        for i in args.items:
            option_ids, dropped = await said_options(ctx, i.product_id, i.option_ids)
            variant_dropped = variant_dropped or dropped
            positions.append((i.product_id, i.quantity,
                              i.mount if i.mount in MOUNT_WORDS and re.search(MOUNT_WORDS[i.mount], said) else "",
                              option_ids))
    else:
        variant_dropped = False
        summary = await cart.cart_summary(ctx.session, ctx.owner)
        positions = [(i["product_id"], i["quantity"], "", i.get("option_ids")) for i in summary["items"]]
        if not positions:
            raise ToolError("корзина пуста — сначала добавь товары или передай список items")
    try:
        quote = await cart.create_quote(ctx.session, ctx.owner, positions)
    except ValueError as error:
        raise ToolError(str(error)) from None
    dropped = args.source == "items" and any(i.mount and not line.get("mount") for i, line in zip(args.items, quote.items))
    return ToolOutput(
        {"number": quote.number, "total_rub": cart.money(quote.total), "valid_until": quote.valid_until.isoformat(),
         "items": [{"name": i["name"], "quantity": i["quantity"], "unit_price_rub": float(i["unit_price_rub"])}
                   for i in quote.items],
         "note": "КП показано клиенту карточкой со ссылкой на PDF; это не счёт" + (MOUNT_DROPPED if dropped else "")
                 + (VARIANT_DROPPED if variant_dropped else "")},
        widget={"widget": "quote", "quote_id": str(quote.id)},
    )


# Форма видна клиенту под ответом: если ответ уже написан до вызова, второй текст его только повторяет
FORM_SHOWN = ("Форма показана клиенту. Если в этом ходе ты уже ответил клиенту — заверши ход без текста. "
              "Иначе коротко ответь на его вопрос и скажи, что указать в форме. Результат придёт событием")


async def run_open_order_form(ctx: ToolContext, args: OrderFormArgs) -> ToolOutput:
    """Форма оформления в ленте чата: состав — текущая корзина, данные покупателя клиент вводит сам.
    note — комплектация микроскопа: подставляется в комментарий к заказу, клиент может поправить."""
    summary = await cart.cart_summary(ctx.session, ctx.owner)
    if not summary["items"]:
        raise ToolError("корзина пуста — сначала положи товары через cart_set_item")
    note = mask_pii(args.note.strip())
    return ToolOutput({"shown": True, "items_count": summary["count"], "total_rub": summary["total_rub"],
                       "note": FORM_SHOWN},
                      widget={"widget": "order_form", **({"note": note} if note else {})})


async def run_open_lead_form(ctx: ToolContext, args: LeadArgs) -> ToolOutput:
    # Пометка без ПДн: та же маска, что для реплик клиента
    await ctx.session.execute(
        update(Conversation).where(Conversation.id == ctx.owner.conversation_id)
        .values(pending_lead_topic=mask_pii(args.topic))
    )
    return ToolOutput({"shown": True, "note": FORM_SHOWN},
                      widget={"widget": "lead_form"})


# --- реестр: набор и порядок неизменны — от них зависит кэш

INT_LIST = {"type": "array", "items": {"type": "integer"}}

TOOLS: list[Tool] = [
    Tool(
        name="catalog_overview",
        description="Сводка каталога: категории с числом товаров и диапазоном цен в рублях, бренды.",
        args=OverviewArgs, schema=obj({}), run=run_overview, status="searching",
    ),
    Tool(
        name="search_products",
        description=(
            "Поиск активных товаров каталога по названию, артикулу, бренду, описанию и характеристикам. "
            "category и brand — slug или название из catalog_overview. Цены — в рублях. limit — от 1 до 10."
        ),
        args=SearchArgs,
        schema=obj({
            "query": {"type": "string", "description": "Слова для поиска"},
            "category": {"type": "string"},
            "brand": {"type": "string"},
            "price_min": {"type": "number", "description": "Минимальная цена, ₽"},
            "price_max": {"type": "number", "description": "Максимальная цена, ₽"},
            "sort": {"type": "string", "enum": ["relevance", "price_asc", "price_desc"]},
            "limit": {"type": "integer"},
        }),
        run=run_search, status="searching",
    ),
    Tool(
        name="get_product",
        description="Полная карточка товара: описание, характеристики, цена в рублях.",
        args=ProductArgs, schema=obj({"product_id": {"type": "integer"}}, ["product_id"]),
        run=run_get_product, status="searching",
    ),
    Tool(
        name="show_products",
        description=(
            "Показать клиенту в чате карточки товаров (от 1 до 4) с кнопками «Подробнее» и «В корзину». "
            "Для выбора из 2–3 моделей — show_comparison. Возвращает актуальные цены."
        ),
        args=ShowArgs, schema=obj({"product_ids": INT_LIST}, ["product_ids"]),
        run=run_show, status="preparing",
    ),
    Tool(
        name="show_comparison",
        description=(
            "Показать клиенту таблицу сравнения 2–3 товаров одной категории каталога: фото, цена, бренд и страна, "
            "главные параметры и кнопки «В корзину» — вместо карточек. Товары разных категорий не сравнивай — "
            "объясни разницу текстом. Текст сравнения пишешь сам."
        ),
        args=CompareArgs, schema=obj({"product_ids": INT_LIST}, ["product_ids"]),
        run=run_compare, status="preparing",
    ),
    Tool(
        name="show_loupe",
        description=(
            "Показать клиенту бинокулярную лупу: выбор увеличения (от него зависит поле обзора), выбор рабочего "
            "расстояния (от увеличения не зависит) и кнопку «В корзину»; выбранное подставится в форму заказа. "
            "Только когда клиент сам просит оформить или купить эту лупу — при подборе показывай карточку. "
            "Только для луп с данными о вариантах увеличения. Текст пишешь сам."
        ),
        args=LoupeArgs, schema=obj({"product_id": {"type": "integer"}}, ["product_id"]),
        run=run_loupe, status="preparing",
    ),
    Tool(
        name="get_cart",
        description="Корзина клиента: позиции, цена за единицу в рублях, итог. Та же корзина, что на сайте.",
        args=EmptyArgs, schema=obj({}), run=run_get_cart, status="cart",
    ),
    Tool(
        name="cart_set_item",
        description=(
            "Установить количество товара в корзине клиента (0 — убрать). Идемпотентно. Количество — от 0 до 999. "
            "option_ids — только у товара с variants (установка GREEN DENT): id вариантов, которые клиент сам выбрал; "
            "без них — первый вариант. Разные варианты одной модели — разные строки корзины; "
            "0 без option_ids убирает все строки товара."
        ),
        args=CartSetArgs,
        schema=obj({"product_id": {"type": "integer"}, "quantity": {"type": "integer"}, "option_ids": INT_LIST},
                   ["product_id", "quantity"]),
        run=run_cart_set, status="cart", mutating=True,
    ),
    Tool(
        name="create_quote",
        description=(
            "Сформировать коммерческое предложение (PDF) по текущей корзине (source=cart) или по списку позиций "
            "(source=items, до 20 позиций). Цены — из каталога. Это не счёт: без реквизитов и данных клиента. "
            "mount — крепление микроскопа, обязательно: только то, что клиент сам назвал, не назвал — спроси до вызова; разное крепление у одной модели — "
            "отдельные позиции items. option_ids — только у товара с variants: id вариантов, которые клиент сам выбрал; "
            "разные варианты — отдельные позиции items."
        ),
        args=QuoteArgs,
        schema=obj({
            "source": {"type": "string", "enum": ["cart", "items"]},
            "items": {"type": "array", "items": obj(
                {"product_id": {"type": "integer"}, "quantity": {"type": "integer"},
                 "mount": {"type": "string", "enum": mounts.MOUNTS}, "option_ids": INT_LIST},
                ["product_id", "quantity"])},
        }, ["source"]),
        run=run_create_quote, status="quote", mutating=True,
    ),
    Tool(
        name="open_order_form",
        description=(
            "Показать в чате форму оформления заказа по текущей корзине: клиент сам вводит данные покупателя "
            "и доставки. Только при непустой корзине. Результат придёт системным сообщением. "
            "note — для микроскопа или стоматологической установки: комплектация, которую собрали с клиентом "
            "(модель, у установки — подача и цвет обивки, опции с ценами из базы знаний), до 1000 символов, без личных "
            "данных; подставится в комментарий к заказу. Крепление микроскопа не пиши: клиент выбирает его в форме."
        ),
        args=OrderFormArgs, schema=obj({"note": {"type": "string"}}), run=run_open_order_form, status="preparing",
    ),
    Tool(
        name="open_lead_form",
        description=(
            "Показать в чате форму заявки менеджеру (телефон, имя, город). topic — короткая суть вопроса "
            "без личных данных, до 300 символов. Результат придёт системным сообщением."
        ),
        args=LeadArgs, schema=obj({"topic": {"type": "string"}}, ["topic"]),
        run=run_open_lead_form, status="preparing", mutating=True,
    ),
]


def registry() -> dict[str, Tool]:
    return {tool.name: tool for tool in TOOLS}


def definitions() -> list[dict]:
    return [tool.definition() for tool in TOOLS]


def validate(tool: Tool, payload: dict) -> BaseModel:
    try:
        return tool.args.model_validate(payload)
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'аргументы'}: {e['msg']}" for e in error.errors()
        )
        raise ToolError(f"некорректные аргументы — {problems}") from None

