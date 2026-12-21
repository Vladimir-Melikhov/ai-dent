"""Порядок каталога по умолчанию — решение владельца.

Разделы: Оптика → Цифровое оборудование (сканеры) → Наконечники → Установки → Приборы. Верхние категории ищутся по
названию, а если его поменяли в админке — по адресу (на разных базах «цифровое» пишется cifrovoe и tsifrovoe).

Внутри раздела порядок задаёт «Приоритет» товара (больше — выше): лупы — Zumax, потом I.C. Lercher; микроскопы —
Carl Zeiss, GreenMED, Alltion, Zumax. Приоритет ставится только товарам, у которых он ещё 0: заданный в админке
не перетирается. Остальные разделы не трогаются.
"""
from django.db import migrations

TOP = [("Оптика", ("optika",)), ("Цифровое оборудование", ("cifrovoe-oborudovanie", "tsifrovoe-oborudovanie")),
       ("Наконечники", ("nakonechniki",)), ("Установки", ("ustanovki",)), ("Приборы", ("pribory",))]
# Как было после catalog 0017 — для отката
BEFORE = {"Оптика": 1, "Цифровое оборудование": 2, "Установки": 3, "Наконечники": 4}
BRANDS = {
    ("Бинокулярные лупы", "binokulyarnye-lupy"): [("zumax", 2), ("lercher", 1)],
    ("Микроскопы", "mikroskopy"): [("zeiss", 4), ("greenmed", 3), ("alltion", 2), ("zumax", 1)],
}


def top(Category, name, slugs):
    return (Category.objects.filter(parent=None, name=name).first()
            or Category.objects.filter(parent=None, slug__in=slugs).first())


def category(Category, name, slug):
    return Category.objects.filter(name=name).first() or Category.objects.filter(slug=slug).first()


def forward(apps, schema_editor):
    Category = apps.get_model("catalog", "Category")
    Product = apps.get_model("catalog", "Product")
    for number, (name, slugs) in enumerate(TOP, start=1):
        found = top(Category, name, slugs)
        if found and found.sort_order != number:
            found.sort_order = number
            found.save(update_fields=["sort_order"])
    for (name, slug), brands in BRANDS.items():
        found = category(Category, name, slug)
        if found is None:
            continue
        for brand, priority in brands:
            Product.objects.filter(category=found, brand__name__icontains=brand, priority=0).update(priority=priority)


def backward(apps, schema_editor):
    Category = apps.get_model("catalog", "Category")
    Product = apps.get_model("catalog", "Product")
    for name, slugs in TOP:
        found = top(Category, name, slugs)
        if found:
            found.sort_order = BEFORE.get(name, 0)
            found.save(update_fields=["sort_order"])
    for (name, slug), brands in BRANDS.items():
        found = category(Category, name, slug)
        if found is None:
            continue
        for brand, priority in brands:
            Product.objects.filter(category=found, brand__name__icontains=brand, priority=priority).update(priority=0)


class Migration(migrations.Migration):
    dependencies = [("catalog", "0018_unit_variants")]
    operations = [migrations.RunPython(forward, backward)]
