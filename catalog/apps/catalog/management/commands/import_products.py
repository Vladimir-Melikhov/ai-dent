"""Загрузка готовых карточек товаров из файла (по умолчанию apps/catalog/data/optika.json).

Карточка — как у «Бинокулярная лупа TTL XC-View 2.8»: описание, «Главное о товаре» группами, у луп — блок
«Подбор оптики» с логотипом бренда (картинка берётся из такого же блока другой лупы этого бренда), блок «Поле обзора»
и параметры для формы заказа (увеличения, рабочие расстояния, оправы, межзрачковое расстояние). Фото не загружаются:
их добавляют в админке.

    python manage.py import_products --dry-run          # проверить файл и показать, что будет сделано
    python manage.py import_products --only <адрес>     # один товар (адрес — slug из файла)
    python manage.py import_products                    # все товары из файла

Товар с тем же адресом (slug) уже есть — пропускается: правки и фото из админки не трогаются.
--update перезаписывает у таких товаров всё, кроме фото и других блоков: название, цену, остаток, тексты, параметры лупы.
Всё в одной транзакции: ошибка в любом товаре — не загружается ничего.
"""
import json
from decimal import Decimal
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.catalog.models import (
    Brand,
    Category,
    LoupeDistance,
    LoupeFrame,
    LoupeIpd,
    LoupeOption,
    Product,
    ProductContentBlock,
)

DEFAULT_FILE = Path(__file__).resolve().parents[2] / "data" / "optika.json"
KINDS = {Product.LoupeKind.UNIVERSAL, Product.LoupeKind.INDIVIDUAL}
REQUIRED = ("slug", "name", "brand", "category", "price", "stock_qty", "description", "characteristics")


def number(text: str) -> float:
    """Первое число в строке: «4.0×» → 4.0, «58 мм» → 58. Нужно для порядка строк, как их сортирует админка."""
    digits = "".join(ch if ch.isdigit() or ch == "." else " " for ch in str(text).replace(",", ".")).split()
    try:
        return float(digits[0]) if digits else 0
    except ValueError:
        return 0


def validate(data: dict) -> list[str]:
    """Ошибки файла до записи в базу: пустой список — можно загружать."""
    errors = []
    products, brands, fitting = data.get("products"), data.get("brands", {}), data.get("fitting", {})
    if not isinstance(products, list) or not products:
        return ["в файле нет списка products"]
    seen = set()
    for i, item in enumerate(products, 1):
        where = f"товар {i} ({item.get('slug') or item.get('name') or '?'})"
        missing = [key for key in REQUIRED if item.get(key) in (None, "")]
        if missing:
            errors.append(f"{where}: нет {', '.join(missing)}")
            continue
        if item["slug"] in seen:
            errors.append(f"{where}: адрес повторяется")
        seen.add(item["slug"])
        if item["brand"] not in brands and not Brand.objects.filter(name=item["brand"]).exists():
            errors.append(f"{where}: бренда «{item['brand']}» нет ни в базе, ни в разделе brands")
        groups = item["characteristics"]
        if not isinstance(groups, dict) or not all(
                isinstance(v, list) and v and all(isinstance(s, str) and s.strip() for s in v) for v in groups.values()):
            errors.append(f"{where}: characteristics — группы «название → непустой список строк»")
        loupe = item.get("loupe")
        if loupe is not None:
            if loupe.get("kind") not in KINDS:
                errors.append(f"{where}: loupe.kind — universal или individual")
            if not loupe.get("zooms") or not all(z.get("zoom") for z in loupe["zooms"]):
                errors.append(f"{where}: у лупы нужно хотя бы одно увеличение")
        if item.get("fitting") and item["fitting"] not in fitting:
            errors.append(f"{where}: нет текста «Подбор оптики» для «{item['fitting']}»")
        if item.get("fitting") and loupe is None:
            errors.append(f"{where}: «Подбор оптики» бывает только у лупы")
    return errors


class Command(BaseCommand):
    help = "Загрузить карточки товаров из файла (по умолчанию — оптика: лупы, осветители, микроскопы)"

    def add_arguments(self, parser):
        parser.add_argument("file", nargs="?", default=str(DEFAULT_FILE), help="JSON с товарами")
        parser.add_argument("--only", action="append", default=[], metavar="SLUG",
                            help="загрузить только этот товар (можно повторить)")
        parser.add_argument("--update", action="store_true",
                            help="перезаписать товары, которые уже есть (фото не трогаются)")
        parser.add_argument("--hidden", action="store_true",
                            help="новые товары не показывать на сайте, пока не добавлены фото (включить в админке)")
        parser.add_argument("--dry-run", action="store_true", help="ничего не сохранять, только показать")

    def handle(self, *args, **options):
        path = Path(options["file"])
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CommandError(f"Не прочитать {path}: {exc}") from exc
        errors = validate(data)
        if errors:
            raise CommandError("Файл с ошибками, ничего не загружено:\n  " + "\n  ".join(errors))

        products = data["products"]
        if options["only"]:
            unknown = set(options["only"]) - {p["slug"] for p in products}
            if unknown:
                raise CommandError(f"Нет в файле: {', '.join(sorted(unknown))}")
            products = [p for p in products if p["slug"] in options["only"]]

        counts = {"создан": 0, "обновлён": 0, "пропущен": 0}
        with transaction.atomic():
            for item in products:
                status = self.load(item, data, options)
                counts[status] += 1
            if options["dry_run"]:
                transaction.set_rollback(True)

        summary = ", ".join(f"{name} — {count}" for name, count in counts.items())
        prefix = "Проверка без записи. Было бы: " if options["dry_run"] else "Готово: "
        self.stdout.write(self.style.SUCCESS(prefix + summary))

    def load(self, item: dict, data: dict, options) -> str:
        product = Product.objects.filter(slug=item["slug"]).first()
        if product and not options["update"]:
            self.stdout.write(f"  пропущен (уже есть): {item['name']}")
            return "пропущен"
        created = product is None
        product = product or Product(slug=item["slug"], is_active=not options["hidden"])

        loupe = item.get("loupe")
        product.name = item["name"]
        product.brand = self.brand(item["brand"], data.get("brands", {}))
        product.category = self.category(item["category"])
        product.price = Decimal(str(item["price"]))
        product.currency = Product.Currency.RUB
        product.stock_qty = item["stock_qty"]
        product.description = item["description"]
        product.characteristics = item["characteristics"]
        product.is_loupe = loupe is not None
        product.loupe_demo = loupe is not None
        product.loupe_kind = loupe["kind"] if loupe else ""
        product.loupe_optics = loupe.get("optics", "") if loupe else ""
        product.loupe_mount = loupe.get("mount", "") if loupe else ""
        product.loupe_depth = loupe.get("depth", "") if loupe else ""
        product.loupe_weight = loupe.get("weight", "") if loupe else ""
        product.save()

        self.loupe_rows(product, loupe)
        notes = []
        if item.get("fitting"):
            if not self.fitting_block(product, data["fitting"][item["fitting"]]):
                notes.append("в «Подборе оптики» нет логотипа — у бренда нет такого блока с картинкой, добавьте её в админке")
        if not product.images.exists():
            notes.append("без фото")
        if not product.is_active:
            notes.append("скрыт")
        status = "создан" if created else "обновлён"
        line = f"  {status}: {product.name} — {product.price_rub:,.0f} ₽ (/product/{product.slug}/)".replace(",", " ")
        self.stdout.write(line + (f" [{'; '.join(notes)}]" if notes else ""))
        return status

    def brand(self, name: str, countries: dict) -> Brand:
        brand = Brand.objects.filter(name=name).first()
        return brand or Brand.objects.create(name=name, country=countries.get(name) or None)

    def category(self, name: str) -> Category:
        category = Category.objects.filter(name=name, parent__isnull=True).first()
        return category or Category.objects.create(name=name)

    def loupe_rows(self, product: Product, loupe: dict | None):
        """Увеличения, расстояния, оправы и межзрачковое — заново из файла, порядок как в админке."""
        for model in (LoupeOption, LoupeDistance, LoupeFrame, LoupeIpd):
            model.objects.filter(product=product).delete()
        if not loupe:
            return
        LoupeOption.objects.bulk_create([
            LoupeOption(product=product, zoom=z["zoom"], field_of_view=z.get("field", ""),
                        sort_order=int(number(z["zoom"]) * 10)) for z in loupe["zooms"]])
        LoupeDistance.objects.bulk_create([
            LoupeDistance(product=product, distance=d, sort_order=int(number(d))) for d in loupe.get("distances", [])])
        LoupeFrame.objects.bulk_create([
            LoupeFrame(product=product, name=f, sort_order=i) for i, f in enumerate(loupe.get("frames", []))])
        if loupe["kind"] == Product.LoupeKind.INDIVIDUAL:
            LoupeIpd.objects.bulk_create([
                LoupeIpd(product=product, value=v, sort_order=int(number(v))) for v in loupe.get("ipds", [])])

    def fitting_block(self, product: Product, text: dict) -> bool:
        """Блок «Подбор оптики»: текст из файла, логотип — тот же файл, что в таком блоке у другой лупы бренда.

        False — логотипа взять неоткуда."""
        block = product.content_blocks.filter(block_type=ProductContentBlock.BlockType.FITTING).first()
        block = block or ProductContentBlock(product=product, block_type=ProductContentBlock.BlockType.FITTING)
        block.title, block.subtitle, block.body = text["title"], text.get("subtitle", ""), text["body"]
        if not block.image:
            donor = (ProductContentBlock.objects
                     .filter(product__brand=product.brand, block_type=ProductContentBlock.BlockType.FITTING)
                     .exclude(product=product).exclude(image="").exclude(image__isnull=True)
                     .order_by("id").first())
            if donor:
                block.image.name = donor.image.name  # ссылка на тот же файл, без копии
        block.save()
        return bool(block.image)
