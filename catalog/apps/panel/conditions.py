"""Условия поставщиков: список для страницы «Условия» и входная цена товара для калькулятора маржи.

Какое условие действует на товар — самое точное: на сам товар, затем бренд в категории, затем весь бренд,
затем категория для всех брендов; среди категорий подкатегория точнее верхней. Цены на сайте не меняются."""

from decimal import ROUND_HALF_UP, Decimal

from apps.catalog.models import Category, Product

from .models import Condition

HUNDRED = Decimal(100)


def percent_text(value: Decimal) -> str:
    """20.00 → «20», 12.50 → «12,5» (без экспоненты, как пишут люди)."""
    text = f"{value:f}"
    return (text.rstrip("0").rstrip(".") if "." in text else text).replace(".", ",")


def _rub(value) -> Decimal:
    return Decimal(value).quantize(Decimal(1), rounding=ROUND_HALF_UP)


class Tree:
    """Предки категорий: товар из «Установки / GreenMED» подходит и под условие на «Установки»."""

    def __init__(self):
        self.parent = dict(Category.objects.values_list("id", "parent_id"))

    def chain(self, category_id) -> list[int]:
        chain, seen = [], set()
        while category_id and category_id not in seen:
            seen.add(category_id)
            chain.append(category_id)
            category_id = self.parent.get(category_id)
        return chain


def rank(condition: Condition, product: Product, tree: Tree) -> tuple | None:
    """Насколько точно условие подходит товару; не подходит — None."""
    if condition.product_id:
        return (4, 0) if condition.product_id == product.pk else None
    if condition.brand_id and condition.brand_id != product.brand_id:
        return None
    if condition.category_id:
        chain = tree.chain(product.category_id)
        if condition.category_id not in chain:
            return None
        depth = len(chain) - chain.index(condition.category_id)  # подкатегория глубже — точнее
        return (3 if condition.brand_id else 1, depth)
    return (2, 0)


def purchase_for(condition: Condition, product: Product) -> Decimal | None:
    """Входная цена товара по условию: своя — у условия на товар, иначе РРЦ (цена на сайте) минус скидка."""
    if condition.kind == Condition.Kind.PRICES:
        return condition.purchase_price
    if condition.discount_percent and product.price_rub:
        return _rub(product.price_rub * (HUNDRED - condition.discount_percent) / HUNDRED)
    return None


def best_conditions(products, conditions=None) -> dict[int, Condition]:
    """Для каждого товара — самое точное условие, если есть."""
    conditions = list(conditions if conditions is not None else Condition.objects.all())
    tree, result = Tree(), {}
    for product in products:
        ranked = [(r, c) for c in conditions if (r := rank(c, product, tree))]
        if ranked:
            result[product.pk] = max(ranked, key=lambda item: item[0])[1]
    return result


def margin_percent(price, purchase) -> Decimal | None:
    if not price or purchase is None:
        return None
    return ((Decimal(price) - Decimal(purchase)) / Decimal(price) * HUNDRED).quantize(Decimal("0.1"))


def overview() -> list[dict]:
    """Условия по брендам: в каждой группе сначала условия на бренд и категории, затем на конкретные товары."""
    conditions = list(Condition.objects.select_related("brand", "category", "category__parent", "product"))
    products = list(Product.objects.filter(is_active=True).only("id", "brand_id", "category_id", "price_rub"))
    best = best_conditions(products, conditions)
    applied: dict[int, int] = {}
    for condition in best.values():
        applied[condition.pk] = applied.get(condition.pk, 0) + 1

    groups: dict[str, dict] = {}
    for c in conditions:
        brand = c.brand.name if c.brand_id else ""
        group = groups.setdefault(brand, {"brand": brand or "Все бренды", "rows": []})
        category = (f"{c.category.parent.name} / {c.category.name}" if c.category_id and c.category.parent_id
                    else c.category.name if c.category_id else "")
        if c.product_id:
            title, scope, order = c.product.name, "товар", 1
        elif c.category_id:
            title, scope, order = f"{category} — все товары{'' if c.brand_id else ' всех брендов'}", "категория", 0
        else:
            title, scope, order = f"Весь бренд {brand}", "бренд", 0
        row = {"id": c.pk, "title": title, "scope": scope, "order": order, "kind": c.kind,
               "supplier": c.supplier, "note": c.note, "applied": applied.get(c.pk, 0)}
        if c.kind == Condition.Kind.PRICES:
            site = c.product.price_rub if c.product_id else None
            rrp = c.rrp or site
            row.update(purchase=c.purchase_price, rrp=c.rrp, site=site,
                       site_differs=bool(c.rrp and site and _rub(site) != _rub(c.rrp)),
                       margin=margin_percent(rrp, c.purchase_price))
            row["margin_text"] = percent_text(row["margin"]) if row["margin"] is not None else ""
        else:
            row.update(discount=percent_text(c.discount_percent) if c.discount_percent else None)
        group["rows"].append(row)
    result = sorted(groups.values(), key=lambda g: (g["brand"] == "Все бренды", g["brand"].lower()))
    for group in result:
        group["rows"].sort(key=lambda r: (r["order"], r["title"].lower()))
    return result


def purchase_prices(products) -> dict[int, dict]:
    """Входная цена для калькулятора маржи: {id товара: {"cost": …, "note": откуда}}."""
    best = best_conditions(products)
    result = {}
    for product in products:
        condition = best.get(product.pk)
        cost = purchase_for(condition, product) if condition else None
        if cost is not None:
            note = ("входная цена из условий" if condition.kind == Condition.Kind.PRICES
                    else f"РРЦ минус {percent_text(condition.discount_percent)}% из условий")
            result[product.pk] = {"cost": float(cost), "note": note}
    return result
