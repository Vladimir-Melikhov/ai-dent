"""Каталог по наполнению: Оптика → Цифровое оборудование (подкатегория «Сканеры» со всеми сканерами) → Установки →
Наконечники (раздел пока пустой, «скоро заработает»).

Верхние категории ищутся по названию, а если его поменяли в админке — по адресу. Чего на сайте нет, не создаётся,
кроме самой подкатегории «Сканеры». Сканер — товар из «Цифрового оборудования», у которого в адресе есть «skaner»."""
from django.db import migrations

ORDER = [("Оптика", "optika"), ("Цифровое оборудование", "cifrovoe-oborudovanie"),
         ("Установки", "ustanovki"), ("Наконечники", "nakonechniki")]
BEFORE = {"optika": 1, "nakonechniki": 2, "cifrovoe-oborudovanie": 3, "ustanovki": 4}
SCANNERS = ("Сканеры", "skanery")


def top(Category, name, slug):
    return (Category.objects.filter(parent=None, name=name).first()
            or Category.objects.filter(parent=None, slug=slug).first())


def forward(apps, schema_editor):
    Category = apps.get_model("catalog", "Category")
    Product = apps.get_model("catalog", "Product")
    for number, (name, slug) in enumerate(ORDER, start=1):
        category = top(Category, name, slug)
        if category and category.sort_order != number:
            category.sort_order = number
            category.save(update_fields=["sort_order"])
    digital = top(Category, *ORDER[1])
    if digital is None:
        return
    scanners = Category.objects.filter(parent=digital, name=SCANNERS[0]).first()
    if scanners is None:
        slug = SCANNERS[1] if not Category.objects.filter(slug=SCANNERS[1]).exists() else "intraoralnye-skanery"
        scanners = Category.objects.create(name=SCANNERS[0], slug=slug, parent=digital, sort_order=0)
    Product.objects.filter(category=digital, slug__contains="skaner").update(category=scanners)


def backward(apps, schema_editor):
    Category = apps.get_model("catalog", "Category")
    Product = apps.get_model("catalog", "Product")
    digital = top(Category, *ORDER[1])
    if digital is not None:
        for scanners in Category.objects.filter(parent=digital, name=SCANNERS[0]):
            Product.objects.filter(category=scanners).update(category=digital)
            if not Category.objects.filter(parent=scanners).exists():
                scanners.delete()
    for name, slug in ORDER:
        category = top(Category, name, slug)
        if category:
            category.sort_order = BEFORE[slug]
            category.save(update_fields=["sort_order"])


class Migration(migrations.Migration):
    dependencies = [("catalog", "0016_content_block_two_types")]
    operations = [migrations.RunPython(forward, backward)]
