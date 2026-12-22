"""Карточка Carl Zeiss OPMI Pico: встроенной камеры у модели нет (решение владельца 2026-12-22).

Из «Конструкция и аксессуары» убирается строка «Встроенная камера: 4K — опция»; «Фотоадаптер для внешней камеры —
опция» остаётся. Нет товара или строки — ничего не меняется."""

from django.db import migrations

SLUG = "carl-zeiss-opmi-pico-dent-start-up"
GROUP = "Конструкция и аксессуары"
WRONG = "Встроенная камера: 4K — опция"


def fix_card(apps, schema_editor):
    Product = apps.get_model("catalog", "Product")
    product = Product.objects.filter(slug=SLUG).first()
    if product is None or not isinstance(product.characteristics, dict):
        return
    items = product.characteristics.get(GROUP)
    if not isinstance(items, list) or WRONG not in items:
        return
    product.characteristics[GROUP] = [item for item in items if item != WRONG]
    product.save(update_fields=["characteristics"])


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0020_product_is_top"),
    ]

    operations = [
        migrations.RunPython(fix_card, migrations.RunPython.noop),
    ]
