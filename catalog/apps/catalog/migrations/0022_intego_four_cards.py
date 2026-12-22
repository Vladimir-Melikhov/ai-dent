"""Sirona Intego — четыре карточки вместо двух (решение владельца 2026-12-22): подача TS и CS — отдельные карточки,
как у поставщика, у каждой аспирации — влажной и сухой.

Прежняя карточка становится TS-карточкой (id тот же — заказы, корзины, КП и избранное остаются при ней), CS-карточка
создаётся её копией: цена, остаток, приоритет, метки и видимость — те же, что у прежней карточки на этой базе, цены
не меняются. Название, описание и «Главное о товаре» — из apps/catalog/data/mikroskopy-ustanovki-skanery.json.
Фото: у прежних карточек импорт ставил три — 1 CS, 2 TS, 3 педаль; TS-карточке остаются фото TS и педаль, CS-карточке —
фото CS и педаль (те же файлы, без копий). Если фото меняли в админке — CS-карточка получает те же фото, что у прежней.
Нет прежней карточки или новые уже есть — ничего не делается: на новой базе четыре карточки создаёт import_products.
"""

import json
from pathlib import Path

from django.conf import settings
from django.db import migrations

FILE = Path(settings.BASE_DIR) / "apps" / "catalog" / "data" / "mikroskopy-ustanovki-skanery.json"
SPLIT = {
    "sirona-intego-vlazhnaya-aspiraciya": ("sirona-intego-ts-vlazhnaya-aspiraciya", "sirona-intego-cs-vlazhnaya-aspiraciya"),
    "sirona-intego-suhaya-aspiraciya": ("sirona-intego-ts-suhaya-aspiraciya", "sirona-intego-cs-suhaya-aspiraciya"),
}
IMPORTED = "products/sirona-intego-vlazhnaya-aspiraciya-{}"  # имя файла от импорта: …-1_<суффикс>.webp


def set_texts(product, card):
    product.slug, product.name = card["slug"], card["name"]
    product.description, product.characteristics = card["description"], card["characteristics"]


def split_intego(apps, schema_editor):
    Product = apps.get_model("catalog", "Product")
    ProductImage = apps.get_model("catalog", "ProductImage")
    ProductContentBlock = apps.get_model("catalog", "ProductContentBlock")
    cards = {item["slug"]: item for item in json.loads(FILE.read_text(encoding="utf-8"))["products"]}
    for old_slug, (ts_slug, cs_slug) in SPLIT.items():
        old = Product.objects.filter(slug=old_slug).first()
        if old is None or Product.objects.filter(slug__in=[ts_slug, cs_slug]).exists():
            continue
        images = list(ProductImage.objects.filter(product=old).order_by("sort_order", "id"))
        from_import = len(images) == 3 and all(
            image.image.name.startswith(IMPORTED.format(n)) for n, image in zip((1, 2, 3), images))

        cs = Product.objects.get(pk=old.pk)
        cs.pk = cs.id = None
        cs._state.adding = True
        set_texts(cs, cards[cs_slug])
        cs.save()
        set_texts(old, cards[ts_slug])
        old.save()

        if from_import:
            cs_photo, ts_photo, pedal = images
            for product, photos in ((cs, (cs_photo, pedal)), (old, (ts_photo, pedal))):
                ProductImage.objects.filter(product=product).delete()
                for order, photo in enumerate(photos, start=1):
                    ProductImage.objects.create(product=product, image=photo.image.name, alt_text=photo.alt_text,
                                                is_primary=order == 1, sort_order=order)
        else:
            for image in images:
                ProductImage.objects.create(product=cs, image=image.image.name, alt_text=image.alt_text,
                                            is_primary=image.is_primary, sort_order=image.sort_order)
        for block in ProductContentBlock.objects.filter(product=old):
            block.pk = block.id = None
            block._state.adding = True
            block.product = cs
            block.save()


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0021_pico_no_camera"),
    ]

    operations = [
        migrations.RunPython(split_intego, migrations.RunPython.noop),
    ]
