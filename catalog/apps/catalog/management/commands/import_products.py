"""Загрузка готовых карточек товаров из файлов (по умолчанию apps/catalog/data/optika.json).

Карточка — как у «Бинокулярная лупа TTL XC-View 2.8»: описание, «Главное о товаре» группами, у луп — блок
«Подбор оптики» с логотипом бренда (картинка берётся из такого же блока другой лупы этого бренда), блок «Поле обзора»
и параметры для формы заказа (увеличения, рабочие расстояния, оправы, межзрачковое расстояние).

Фото без фона лежат в apps/catalog/data/photos/<адрес>/1.webp, 2.webp… — их получает товар, у которого фото ещё нет
(первое — главное); фото, добавленные в админке, не трогаются. Раздел same_photos — «адрес → чьи фото взять»: те же
файлы, без копий (например, три комплектации EXTARO 300 с одними фото). --replace-photos — фото в папке обновились:
фото, которые ставил импорт, заменяются новыми, старые файлы стираются; товар, у которого есть фото из админки,
не трогается.

    python manage.py import_products --dry-run          # проверить файл и показать, что будет сделано
    python manage.py import_products --only <адрес>     # один товар (адрес — slug из файла)
    python manage.py import_products                    # все товары из файла
    python manage.py import_products apps/catalog/data/optika.json apps/catalog/data/mikroskopy-ustanovki-skanery.json
    python manage.py import_products --replace-photos <файлы>   # поставить новые фото вместо прежних из импорта

Категория — путь через « / »: «Оптика / Микроскопы». Нет такой категории или подкатегории — создаётся.
Товар с тем же адресом (slug) уже есть — пропускается: правки и фото из админки не трогаются, только если он лежит
в другой категории, его переносят в категорию из файла. Раздел move — товары, которых нет в products (заведены
в админке): «адрес → категория», их только переносят.
--update перезаписывает у таких товаров всё, кроме фото и других блоков: название, цену, остаток, тексты, параметры лупы.
--texts — только описание, «Главное о товаре» и у луп параметры для сравнения: глубина, вес, угол наклона,
вертикальная регулировка и поле обзора у каждого увеличения (исправить карточку на проде, не трогая цену, остаток,
увеличения, расстояния, оправы и межзрачковое в форме заказа). Параметр лупы ставится, только если его ключ есть
в файле (пустая строка — очистить); поле обзора — только у увеличений, которые уже есть у товара.
Раздел blocks товара — отдельные блоки под «Главным о товаре» (например, разделы со страницы производителя):
[{"title": …, "subtitle": …, "body": …, "data": ["строка" или {"label": …, "value": …}], "image": "greenmed/pedal.webp"}].
Блок «Описание» с тем же заголовком обновляется, нового — создаётся, остальные блоки товара (из админки) не трогаются.
image — картинка блока из data/block-images/: в медиа кладётся один раз как content/<путь> и общая у всех карточек;
новая картинка — новое имя файла. Без image картинка блока не меняется. Пишется при создании, --update и --texts.
Раздел variants товара — установка GREEN DENT с выбором подачи и обивки (catalog/variants.py):
[{"name": "Подача", "options": [{"value": "нижняя подача", "price_delta": 0}, {"value": "верхняя подача",
"price_delta": 25350}]}]. Первый вариант в группе — базовый, с доплатой 0. Ставит галочку «Установка GREEN DENT»
и приводит «Варианты установки» к файлу: строка с тем же «что выбирают» и «вариант» обновляется (id не меняется —
корзины клиентов остаются верными), новой — создаётся, лишние удаляются. Пишется при создании и --update; --texts
варианты и цены не трогает. Нет раздела — варианты товара не меняются.
Всё в одной транзакции: ошибка в любом товаре — не загружается ничего.
"""
import json
import re
from decimal import Decimal
from pathlib import Path

from django.core.files import File
from django.core.files.storage import default_storage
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
    ProductImage,
    ProductOption,
)

DEFAULT_FILE = Path(__file__).resolve().parents[2] / "data" / "optika.json"
PHOTOS_DIR = DEFAULT_FILE.parent / "photos"
BLOCK_IMAGES_DIR = DEFAULT_FILE.parent / "block-images"
BLOCK_IMAGE = re.compile(r"[a-z0-9_-]+(/[a-z0-9_-]+)*\.webp")
KINDS = {Product.LoupeKind.UNIVERSAL, Product.LoupeKind.INDIVIDUAL}
REQUIRED = ("slug", "name", "brand", "category", "price", "stock_qty", "description", "characteristics")
STATUSES = ("создан", "обновлён", "перенесён", "пропущен")
# Параметры лупы для сравнения в чате: поле товара → ключ в разделе loupe файла
LOUPE_SPECS = {"loupe_depth": "depth", "loupe_weight": "weight", "loupe_tilt": "tilt", "loupe_vertical": "vertical"}


def category_path(path: str) -> list[str]:
    """«Оптика / Микроскопы» → ["Оптика", "Микроскопы"]."""
    return [part.strip() for part in str(path).split("/")]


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
        if not all(category_path(item["category"])):
            errors.append(f"{where}: категория «{item['category']}» — названия через « / », без пустых")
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
        if "variants" in item and not variants_ok(item["variants"]):
            errors.append(f"{where}: variants — группы с name и не меньше чем двумя options (value, price_delta ≥ 0), "
                          "у первого варианта доплата 0, названия не повторяются")
        if "blocks" in item and not blocks_ok(item["blocks"]):
            errors.append(f"{where}: blocks — список блоков с непустым title; data — строки или "
                          '{"label": …, "value": …}; image — файл .webp из data/block-images/')
    moves = data.get("move", {})
    if not isinstance(moves, dict) or not all(isinstance(v, str) and all(category_path(v)) for v in moves.values()):
        errors.append("move: «адрес товара → категория через « / »»")
    else:
        errors += [f"move: {slug} уже есть в products — категория берётся оттуда" for slug in moves if slug in seen]
    same = data.get("same_photos", {})
    if not isinstance(same, dict) or not all(isinstance(k, str) and isinstance(v, str) and k and v
                                             for k, v in same.items()):
        errors.append("same_photos: «адрес товара → адрес товара, чьи фото взять»")
    return errors


def variants_ok(groups) -> bool:
    def delta(value) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0

    def group_ok(g) -> bool:
        if not (isinstance(g, dict) and set(g) == {"name", "options"} and isinstance(g["name"], str)
                and g["name"].strip() and isinstance(g["options"], list) and len(g["options"]) >= 2):
            return False
        rows = g["options"]
        if not all(isinstance(o, dict) and set(o) == {"value", "price_delta"} and isinstance(o["value"], str)
                   and o["value"].strip() and delta(o["price_delta"]) for o in rows):
            return False
        return rows[0]["price_delta"] == 0 and len({o["value"] for o in rows}) == len(rows)

    return (isinstance(groups, list) and groups and all(map(group_ok, groups))
            and len({g["name"] for g in groups}) == len(groups))


def blocks_ok(blocks) -> bool:
    def text(value) -> bool:
        return isinstance(value, str)

    def row(value) -> bool:
        return (text(value) and value.strip()) or (
            isinstance(value, dict) and set(value) <= {"label", "value"} and all(map(text, value.values()))
            and any(v.strip() for v in value.values()))

    def image(value) -> bool:
        return value is None or (text(value) and BLOCK_IMAGE.fullmatch(value) and (BLOCK_IMAGES_DIR / value).is_file())

    return isinstance(blocks, list) and all(
        isinstance(b, dict) and set(b) <= {"title", "subtitle", "body", "data", "image"}
        and text(b.get("title")) and b["title"].strip() and text(b.get("subtitle", "")) and text(b.get("body", ""))
        and isinstance(b.get("data", []), list) and all(map(row, b.get("data", []))) and image(b.get("image"))
        for b in blocks)


def photo_files(slug: str) -> list[Path]:
    """Фото товара из data/photos/<адрес>/ по номеру: 1.webp, 2.webp, … 10.webp."""
    return sorted((PHOTOS_DIR / slug).glob("*.webp"), key=lambda path: number(path.stem))


class Command(BaseCommand):
    help = "Загрузить карточки товаров из файла (по умолчанию — оптика: лупы, осветители, микроскопы)"

    def add_arguments(self, parser):
        parser.add_argument("files", nargs="*", default=[str(DEFAULT_FILE)], metavar="file",
                            help="JSON с товарами, можно несколько")
        parser.add_argument("--only", action="append", default=[], metavar="SLUG",
                            help="загрузить только этот товар (можно повторить)")
        parser.add_argument("--update", action="store_true",
                            help="перезаписать товары, которые уже есть (фото не трогаются)")
        parser.add_argument("--texts", action="store_true",
                            help="у товаров, которые уже есть, обновить только описание, «Главное о товаре» "
                                 "и параметры лупы (глубина, вес, угол, вертикаль, поле обзора)")
        parser.add_argument("--hidden", action="store_true",
                            help="новые товары не показывать на сайте, пока не добавлены фото (включить в админке)")
        parser.add_argument("--replace-photos", action="store_true",
                            help="заменить фото, которые ставил импорт, новыми из data/photos (фото из админки — нет)")
        parser.add_argument("--dry-run", action="store_true", help="ничего не сохранять, только показать")

    def handle(self, *args, **options):
        if options["update"] and options["texts"]:
            raise CommandError("--update и --texts вместе не нужны: --update и так перезаписывает тексты")
        products, moves, same, errors = [], {}, {}, []  # products — пары (товар, его файл): у файла свои brands и fitting
        for name in options["files"]:
            path = Path(name)
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise CommandError(f"Не прочитать {path}: {exc}") from exc
            errors += [f"{path.name}: {error}" for error in validate(data)]
            if isinstance(data.get("products"), list):
                products += [(item, data) for item in data["products"]]
            if isinstance(data.get("move"), dict):
                moves.update(data["move"])
            if isinstance(data.get("same_photos"), dict):
                same.update(data["same_photos"])
        slugs = [item.get("slug") for item, _ in products]
        errors += [f"адрес {slug} есть в нескольких файлах" for slug in sorted({s for s in slugs if slugs.count(s) > 1})]
        errors += [f"move: {slug} уже есть в products другого файла" for slug in moves if slug in slugs]
        if errors:
            raise CommandError("Файл с ошибками, ничего не загружено:\n  " + "\n  ".join(errors))

        if options["only"]:
            unknown = set(options["only"]) - set(slugs) - set(moves)
            if unknown:
                raise CommandError(f"Нет в файле: {', '.join(sorted(unknown))}")
            products = [(item, data) for item, data in products if item["slug"] in options["only"]]
            moves = {slug: path for slug, path in moves.items() if slug in options["only"]}
            same = {slug: donor for slug, donor in same.items() if slug in options["only"]}

        counts = dict.fromkeys(STATUSES, 0)
        self.dry_run, self.same, self.with_photos, self.replaced = options["dry_run"], same, 0, 0
        with transaction.atomic():
            if options["replace_photos"]:
                self.drop_import_photos([item["slug"] for item, _ in products], same)
            for item, data in products:
                counts[self.load(item, data, options)] += 1
            for slug, path in moves.items():
                counts[self.move(slug, path)] += 1
            for slug, donor in same.items():
                self.share_photos(slug, donor)
            self.warn_left_in_parents()
            if options["dry_run"]:
                transaction.set_rollback(True)

        summary = ", ".join(f"{name} — {count}" for name, count in counts.items())
        summary += f"; фото добавлены у {self.with_photos}"
        if options["replace_photos"]:
            summary += f" (из них заменены у {self.replaced})"
        prefix = "Проверка без записи. Было бы: " if options["dry_run"] else "Готово: "
        self.stdout.write(self.style.SUCCESS(prefix + summary))

    def load(self, item: dict, data: dict, options) -> str:
        product = Product.objects.filter(slug=item["slug"]).first()
        if product and options["texts"]:
            product.description = item["description"]
            product.characteristics = item["characteristics"]
            fields = ["description", "characteristics", "updated_at"]
            notes = self.loupe_specs(product, item.get("loupe"), fields) if product.is_loupe else []
            product.save(update_fields=fields)
            self.text_blocks(product, item.get("blocks"))
            self.stdout.write(f"  тексты обновлены: {product.name}" + (f" [{'; '.join(notes)}]" if notes else ""))
            return "обновлён"
        if product and not options["update"]:
            added = self.add_photos(product)
            if added:
                self.stdout.write(f"  фото: {added} — {product.name}")
            if product.category_id != self.category(item["category"]).id:
                return self.move(product.slug, item["category"])
            if not added:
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
        for field, key in LOUPE_SPECS.items():
            setattr(product, field, loupe.get(key, "") if loupe else "")
        product.save()

        self.loupe_rows(product, loupe)
        self.text_blocks(product, item.get("blocks"))
        if "variants" in item:
            self.unit_variants(product, item["variants"])
        notes = []
        if item.get("fitting"):
            if not self.fitting_block(product, data["fitting"][item["fitting"]]):
                notes.append("в «Подборе оптики» нет логотипа — у бренда нет такого блока с картинкой, добавьте её в админке")
        added = self.add_photos(product)
        if added:
            notes.append(f"фото: {added}")
        elif product.slug in self.same:
            notes.append(f"фото — как у {self.same[product.slug]}")
        elif not product.images.exists():
            notes.append("без фото")
        if not product.is_active:
            notes.append("скрыт")
        status = "создан" if created else "обновлён"
        line = f"  {status}: {product.name} — {product.price_rub:,.0f} ₽ (/product/{product.slug}/)".replace(",", " ")
        self.stdout.write(line + (f" [{'; '.join(notes)}]" if notes else ""))
        return status

    def add_photos(self, product: Product) -> int:
        """Фото из data/photos/<адрес>/, если у товара своих ещё нет. При --dry-run файлы не пишутся."""
        files = photo_files(product.slug)
        if not files or (product.pk and product.images.exists()):
            return 0
        if not self.dry_run:
            for n, path in enumerate(files, 1):
                image = ProductImage(product=product, alt_text=product.name, is_primary=n == 1, sort_order=n)
                with path.open("rb") as f:  # уже готовый WebP: файл кладётся как есть, без повторного сжатия
                    image.image.save(f"{product.slug}-{n}.webp", File(f), save=False)
                image.save()
        self.with_photos += 1
        return len(files)

    def drop_import_photos(self, slugs: list[str], same: dict):
        """--replace-photos: убрать фото, которые ставил импорт (файлы <адрес>-1.webp…, у same_photos — файлы донора),
        у товаров с фото в data/photos и у тех, кто берёт их фото. Фото из админки у товара — не трогается ничего.
        Файлы стираются после записи в базу и только если на них больше никто не ссылается."""
        owners = {slug: slug for slug in slugs if photo_files(slug)}
        owners.update({slug: donor for slug, donor in same.items() if donor in owners})
        names = set()
        for product in Product.objects.filter(slug__in=owners).prefetch_related("images"):
            images = list(product.images.all())
            ours = re.compile(rf"products/{re.escape(owners[product.slug])}-\d+(_[A-Za-z0-9]{{7}})?\.webp")
            if not images:
                continue
            if not all(ours.fullmatch(image.image.name) for image in images):
                self.stdout.write(f"  фото из админки — не заменены: {product.name}")
                continue
            names.update(image.image.name for image in images)
            product.images.all().delete()
            self.replaced += 1

        def delete_files():
            from django.core.files.storage import default_storage

            used = set(ProductImage.objects.filter(image__in=names).values_list("image", flat=True))
            for name in names - used:
                default_storage.delete(name)

        transaction.on_commit(delete_files)

    def share_photos(self, slug: str, donor_slug: str):
        """Те же файлы фото, что у другого товара, — без копий: удаление фото в админке файл не стирает."""
        product, donor = Product.objects.filter(slug=slug).first(), Product.objects.filter(slug=donor_slug).first()
        if product is None or donor is None or not donor.images.exists():
            missing = slug if product is None else donor_slug
            self.stdout.write(f"  фото не взяты: {slug} ← {donor_slug} — нет на сайте или без фото: {missing}")
            return
        if product.images.exists():
            return
        for image in donor.images.all():
            copy = ProductImage(product=product, alt_text=product.name, is_primary=image.is_primary,
                                sort_order=image.sort_order)
            copy.image.name = image.image.name
            copy.save()
        self.with_photos += 1
        self.stdout.write(f"  фото как у {donor.name}: {donor.images.count()} — {product.name}")

    def brand(self, name: str, countries: dict) -> Brand:
        brand = Brand.objects.filter(name=name).first()
        return brand or Brand.objects.create(name=name, country=countries.get(name) or None)

    def category(self, path: str) -> Category:
        """Категория по пути «Оптика / Микроскопы»; недостающие создаются, подкатегория — в конец списка родителя."""
        parent = None
        for name in category_path(path):
            category = Category.objects.filter(name=name, parent=parent).first()
            if category is None:
                last = Category.objects.filter(parent=parent).order_by("-sort_order").first() if parent else None
                category = Category.objects.create(name=name, parent=parent,
                                                   sort_order=last.sort_order + 1 if last else 0)
            parent = category
        return parent

    def move(self, slug: str, path: str) -> str:
        """Перенести товар в категорию, остальное в нём не трогать."""
        product = Product.objects.filter(slug=slug).select_related("category").first()
        if product is None:
            self.stdout.write(f"  пропущен (нет на сайте): {slug}")
            return "пропущен"
        category = self.category(path)
        if product.category_id == category.id:
            self.stdout.write(f"  пропущен (уже в «{path}»): {product.name}")
            return "пропущен"
        old = product.category.name
        product.category = category
        product.save(update_fields=["category", "updated_at"])
        self.stdout.write(f"  перенесён: {product.name} — из «{old}» в «{path}»")
        return "перенесён"

    def warn_left_in_parents(self):
        """Товары, оставшиеся в категории, у которой есть подкатегории, — скорее всего, их забыли разложить."""
        left = (Product.objects.filter(category__children__isnull=False).distinct()
                .select_related("category").order_by("category__name", "name"))
        for product in left:
            self.stdout.write(self.style.WARNING(
                f"  не разложен: {product.name} (/product/{product.slug}/) — лежит в «{product.category.name}», "
                "а у неё есть подкатегории"))

    def loupe_specs(self, product: Product, loupe: dict | None, fields: list[str]) -> list[str]:
        """--texts у лупы: параметры для сравнения, чьи ключи есть в файле, и поле обзора у тех увеличений, что уже
        есть у товара (сами увеличения, расстояния, оправы и межзрачковое в форме заказа не трогаются)."""
        if not loupe:
            return []
        notes = []
        for field, key in LOUPE_SPECS.items():
            if key in loupe:
                setattr(product, field, loupe[key])
                fields.append(field)
        files = {number(z["zoom"]): z["field"] for z in loupe.get("zooms", []) if "field" in z}
        rows = {number(o.zoom): o for o in product.loupe_options.all()}
        for zoom, field in files.items():
            row = rows.get(zoom)
            if row is None:
                notes.append(f"нет увеличения {zoom:g}× — поле обзора не поставлено")
            elif row.field_of_view != field:
                row.field_of_view = field
                row.save(update_fields=["field_of_view"])
        return notes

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

    def unit_variants(self, product: Product, groups: list) -> None:
        """Галочка «Установка GREEN DENT» и варианты как в файле; у строк, что уже были, id не меняется."""
        keep, order = [], 0
        existing = {(o.name, o.value): o for o in product.options.all()}
        for group in groups:
            for row in group["options"]:
                order += 1
                option = existing.get((group["name"], row["value"])) or ProductOption(
                    product=product, name=group["name"], value=row["value"])
                option.price_delta, option.sort_order = Decimal(str(row["price_delta"])), order
                option.save()
                keep.append(option.pk)
        product.options.exclude(pk__in=keep).delete()
        if not product.unit_variants:
            product.unit_variants = True
            product.save(update_fields=["unit_variants"])

    def text_blocks(self, product: Product, blocks: list | None) -> None:
        """Блоки «Описание» из раздела blocks: по заголовку обновить или создать, порядок — как в файле."""
        for order, item in enumerate(blocks or [], 1):
            block = product.content_blocks.filter(block_type=ProductContentBlock.BlockType.TEXT,
                                                  title=item["title"]).first()
            block = block or ProductContentBlock(product=product, block_type=ProductContentBlock.BlockType.TEXT,
                                                 title=item["title"])
            block.subtitle, block.body = item.get("subtitle", ""), item.get("body", "")
            block.data, block.sort_order = item.get("data", []), order
            if item.get("image"):
                block.image.name = self.block_image(item["image"])
            block.save()

    def block_image(self, relative: str) -> str:
        """Картинка блока из data/block-images/ в медиа как content/<путь>: один файл на все карточки, готовый WebP
        кладётся как есть. При --dry-run файл не пишется."""
        name = f"content/{relative}"
        if not self.dry_run and not default_storage.exists(name):
            with (BLOCK_IMAGES_DIR / relative).open("rb") as f:
                saved = default_storage.save(name, File(f))
            if saved != name:
                raise CommandError(f"картинка блока легла не туда: {saved}")
        return name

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
