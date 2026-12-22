"""Курсы ЦБ и цена в рублях."""

import datetime
import io
from decimal import Decimal
from unittest import mock

import pytest
from django.core.management import call_command

from .currency import fetch_cbr, rate_on, stale_currencies, update_rates
from .models import Brand, Category, CurrencyRate, Product

pytestmark = pytest.mark.django_db

CBR_XML = """<?xml version="1.0" encoding="windows-1251"?>
<ValCurs Date="07.10.2026" name="Foreign Currency Market">
<Valute ID="R01235"><NumCode>840</NumCode><CharCode>USD</CharCode><Nominal>1</Nominal><Name>Доллар США</Name><Value>95,5000</Value></Valute>
<Valute ID="R01239"><NumCode>978</NumCode><CharCode>EUR</CharCode><Nominal>1</Nominal><Name>Евро</Name><Value>104,2500</Value></Valute>
<Valute ID="R01375"><NumCode>156</NumCode><CharCode>CNY</CharCode><Nominal>10</Nominal><Name>Юань</Name><Value>133,1000</Value></Valute>
</ValCurs>""".encode("windows-1251")


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture
def eur_product():
    return Product.objects.create(name="Лупа Lercher", brand=Brand.objects.create(name="Lercher"),
                                  category=Category.objects.create(name="Лупы"), price=Decimal("1000"), currency="EUR")


def test_fetch_parses_cbr_xml():
    with mock.patch("urllib.request.urlopen", return_value=FakeResponse(CBR_XML)):
        date, rates = fetch_cbr(datetime.date(2026, 10, 7))
    assert date == datetime.date(2026, 10, 7)
    assert rates == {"USD": Decimal("95.500000"), "EUR": Decimal("104.250000")}


def test_update_rates_recalculates_prices(eur_product):
    assert eur_product.price_rub is None  # курса ещё нет — цена по запросу
    with mock.patch("urllib.request.urlopen", return_value=FakeResponse(CBR_XML)):
        result = update_rates(datetime.date(2026, 10, 7))
    eur_product.refresh_from_db()
    assert eur_product.price_rub == Decimal("104250.00") and result["recalculated"] == 1


def test_rate_on_weekend_uses_last_set_rate():
    CurrencyRate.objects.create(currency="USD", date=datetime.date(2026, 10, 9), rate=Decimal("90"))  # пятница
    assert rate_on("USD", datetime.date(2026, 10, 11)) == Decimal("90")  # воскресенье
    assert rate_on("USD", datetime.date(2026, 10, 8)) is None
    assert rate_on("RUB") == Decimal(1)


def test_stale_rate_warns_in_telegram(eur_product):
    CurrencyRate.objects.create(currency="EUR", date=datetime.date(2026, 9, 1), rate=Decimal("100"))
    assert stale_currencies(datetime.date(2026, 10, 7)) == ["EUR"]
    with mock.patch("urllib.request.urlopen", side_effect=OSError("нет сети")), \
            mock.patch("apps.catalog.management.commands.update_currency_rates.send_telegram") as telegram:
        call_command("update_currency_rates")
    assert "EUR" in telegram.call_args.args[0]


def test_admin_rates_page(admin_client):
    page = admin_client.get("/admin/catalog/currencyrate/").content.decode()
    assert "Обновить курсы ЦБ" in page


# --- оптимизация фото

def _upload(size, fmt="PNG", name="big.png"):
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buffer, fmt)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type=f"image/{fmt.lower()}")


@pytest.mark.django_db
def test_uploaded_photo_becomes_small_webp(eur_product, settings, tmp_path):
    from PIL import Image

    from .models import ProductImage

    settings.MEDIA_ROOT = tmp_path
    image = ProductImage.objects.create(product=eur_product, image=_upload((4000, 3000)))
    assert image.image.name.endswith(".webp")
    with Image.open(image.image.path) as opened:
        assert opened.format == "WEBP" and max(opened.size) == 1600


def test_product_admin_has_loupe_checkbox_and_rows(admin_client, eur_product):
    response = admin_client.get(f"/admin/catalog/product/{eur_product.pk}/change/")
    page = response.content.decode()
    assert response.status_code == 200
    assert 'id="id_is_loupe"' in page and 'id="id_loupe_kind"' in page
    assert "loupe_options-TOTAL_FORMS" in page and "loupe_distances-TOTAL_FORMS" in page and "loupe_ipds-TOTAL_FORMS" in page


def test_loupe_migration_copies_json_to_tables():
    from importlib import import_module

    migration = import_module("apps.catalog.migrations.0007_loupe_relational")
    assert callable(migration.copy_json_to_tables)


def test_loupe_admin_fields_take_plain_numbers_and_add_units():
    from django import forms

    from .admin_fields import CharacteristicsField, NumberField, RangeField

    zoom = NumberField("×", glue="")
    assert zoom.clean("2,8") == "2.8×" and zoom.clean("3.0") == "3×" and zoom.prepare_value("2.8×") == "2.8"
    assert NumberField("мм").clean("200") == "200 мм"
    tilt = RangeField("°", single=lambda n, u: f"0–{n}°", allow_fixed=True)
    assert tilt.clean("0-40") == "0–40°" and tilt.clean("фикс") == "фикс"
    # «—» — производитель значение не указывает; это не «фикс»
    tilt = RangeField("°", single=lambda n, u: f"0–{n}°", allow_fixed=True, dash=True)
    assert tilt.clean("—") == tilt.clean("-") == "—" and tilt.clean("нет") == "фикс" and tilt.prepare_value("—") == "—"
    depth = NumberField("мм", ranges=True, dash=True)
    assert depth.clean("—") == "—" and depth.clean("170") == "170 мм"
    view = NumberField("мм", ranges=True)
    assert view.clean("80-120") == "80–120 мм" and view.prepare_value("80–120 мм") == "80–120"
    weight = NumberField("г", ranges=True, dash=True, free=True)
    assert weight.clean("75-80") == "75–80 г" and weight.clean("от 36 г") == "от 36 г"
    # Значение, которое поле само не записало бы, показывается целиком — пересохранение его не обрезает
    for text in ("22 г + оправа 25 г", "от 36 г", "75–80 г", "—"):
        assert weight.clean(weight.prepare_value(text)) == text
    for field, bad in ((zoom, "4-25"), (view, "120-80"), (view, "100 мм (на 420)"), (depth, "около 20")):
        try:
            field.clean(bad)
            raise AssertionError(f"{bad!r} должно отклоняться")
        except forms.ValidationError:
            pass
    try:
        zoom.clean("abc")
        raise AssertionError("нечисловое увеличение должно отклоняться")
    except forms.ValidationError:
        pass
    chars = CharacteristicsField()
    data = {"Гарантия": "12 мес", "Оптика": ["Увеличение: 2.8x"]}
    assert chars.to_python(chars.prepare_value(data)) == data


def test_loupe_product_needs_all_parameters(admin_client, eur_product):
    from .admin import ProductForm

    form = ProductForm(instance=eur_product, data={
        "name": "L", "brand": eur_product.brand_id, "category": eur_product.category_id, "price": "1",
        "currency": "RUB", "stock_qty": "1", "is_loupe": "on", "is_active": "on", "priority": "0", "slug": "l",
    })
    assert not form.is_valid()
    assert {"loupe_kind", "loupe_depth", "loupe_weight", "loupe_tilt", "loupe_vertical", "loupe_optics",
            "loupe_mount"} <= set(form.errors)

    # Прочерк — заполненное поле: производитель цифру не даёт, выдумывать её не нужно
    form = ProductForm(instance=eur_product, data={
        "name": "L", "brand": eur_product.brand_id, "category": eur_product.category_id, "price": "1",
        "currency": "RUB", "stock_qty": "1", "is_loupe": "on", "is_active": "on", "priority": "0", "slug": "l",
        "loupe_kind": "universal", "loupe_optics": "Кеплеровская", "loupe_mount": "Flip-up",
        "loupe_depth": "—", "loupe_weight": "—", "loupe_tilt": "—", "loupe_vertical": "—",
    })
    form.is_valid()
    assert not {"loupe_depth", "loupe_weight", "loupe_tilt", "loupe_vertical"} & set(form.errors)
    assert [form.cleaned_data[n] for n in ("loupe_depth", "loupe_weight", "loupe_tilt", "loupe_vertical")] == ["—"] * 4


def content_blocks_formset(product, rf, admin_user, **block):
    """Формсет блоков контента так, как его присылает браузер: тип без пустого варианта всегда заполнен."""
    from django.contrib.admin.sites import site

    from .admin import ProductContentBlockInline

    request = rf.post("/")
    request.user = admin_user
    data = {
        "content_blocks-TOTAL_FORMS": "1", "content_blocks-INITIAL_FORMS": "0",
        "content_blocks-MIN_NUM_FORMS": "0", "content_blocks-MAX_NUM_FORMS": "1000",
        "content_blocks-0-block_type": "text", "content_blocks-0-sort_order": "0",
        "content_blocks-0-data": "[]", "initial-content_blocks-0-data": "[]",
        **{f"content_blocks-0-{key}": value for key, value in block.items()},
    }
    formset_class = ProductContentBlockInline(Product, site).get_formset(request, product)
    return formset_class(data=data, files={}, instance=product, prefix="content_blocks")


def test_untouched_content_block_is_not_saved(eur_product, rf, admin_user):
    formset = content_blocks_formset(eur_product, rf, admin_user)
    assert formset.is_valid(), formset.errors
    formset.save()
    assert not eur_product.content_blocks.exists()


def test_filled_content_block_is_saved(eur_product, rf, admin_user):
    formset = content_blocks_formset(eur_product, rf, admin_user, block_type="fitting", title="Подбор оптики")
    assert formset.is_valid(), formset.errors
    formset.save()
    assert list(eur_product.content_blocks.values_list("block_type", "title")) == [("fitting", "Подбор оптики")]


def test_product_admin_has_no_blank_content_block(admin_client, eur_product):
    page = admin_client.get(f"/admin/catalog/product/{eur_product.pk}/change/").content.decode()
    assert 'name="content_blocks-TOTAL_FORMS" value="0"' in page


def test_migration_deletes_only_empty_content_blocks(eur_product):
    from importlib import import_module

    from django.apps import apps

    from .models import ProductContentBlock

    ProductContentBlock.objects.create(product=eur_product, block_type="text")
    ProductContentBlock.objects.create(product=eur_product, block_type="text", sort_order=3)
    kept = [
        ProductContentBlock.objects.create(product=eur_product, block_type="fitting", title="Подбор оптики"),
        ProductContentBlock.objects.create(product=eur_product, block_type="text", body="Текст"),
        ProductContentBlock.objects.create(product=eur_product, block_type="text", data=[{"label": "Вес", "value": "50 г"}]),
        ProductContentBlock.objects.create(product=eur_product, block_type="text", video_url="https://example.com/v"),
    ]
    import_module("apps.catalog.migrations.0014_delete_empty_content_blocks").delete_empty_blocks(apps, None)
    assert set(eur_product.content_blocks.values_list("pk", flat=True)) == {block.pk for block in kept}


def test_migration_merges_block_types_into_two(eur_product):
    from importlib import import_module

    from django.apps import apps

    from .models import ProductContentBlock

    blocks = {
        old: ProductContentBlock.objects.create(product=eur_product, block_type=old, title=title)
        for old, title in [("tech", "Подбор оптики"), ("hero", "Варианты крепления"), ("specs", "Вес"),
                           ("features", ""), ("brand", "Carl Zeiss"), ("text", "Описание")]
    }
    import_module("apps.catalog.migrations.0016_content_block_two_types").merge_types(apps, None)
    types = {old: ProductContentBlock.objects.get(pk=block.pk).block_type for old, block in blocks.items()}
    assert types == {"tech": "fitting", "hero": "text", "specs": "text", "features": "text", "brand": "text", "text": "text"}


def test_new_content_block_defaults_to_description(eur_product):
    from .models import ProductContentBlock

    block = ProductContentBlock.objects.create(product=eur_product, title="Описание")
    assert block.block_type == "text" and block.get_block_type_display() == "Описание"


# ---- Загрузка карточек из файла: manage.py import_products ----

TC_VIEW = "binokulyarnaya-lupa-ttl-tc-view-25"


@pytest.fixture
def lercher_reference(settings, tmp_path):
    """Как на проде: XC-View 2.8 с блоком «Подбор оптики» и логотипом бренда. Фото из импорта — во временную папку."""
    from .models import ProductContentBlock

    settings.MEDIA_ROOT = tmp_path
    brand = Brand.objects.create(name="I.C. Lercher", country="Германия")
    category = Category.objects.create(name="Оптика")
    product = Product.objects.create(name="Бинокулярная лупа TTL XC-View 2.8", brand=brand, category=category,
                                     price=Decimal("160000"), stock_qty=35, is_loupe=True)
    block = ProductContentBlock(product=product, block_type="fitting", title="Подбор оптики")
    block.image.name = "content/lercher-logo.webp"
    block.save()
    return product


def test_import_file_is_valid_and_dry_run_writes_nothing(lercher_reference):
    import json

    from .management.commands.import_products import DEFAULT_FILE, validate

    data = json.loads(DEFAULT_FILE.read_text(encoding="utf-8"))
    assert validate(data) == []
    out = io.StringIO()
    call_command("import_products", "--dry-run", stdout=out)
    # XC-View 2.8 уже на сайте (как на проде) — его только переносят в подкатегорию
    assert f"создан — {len(data['products']) - 1}, обновлён — 0, перенесён — 1" in out.getvalue()
    assert Product.objects.count() == 1 and Category.objects.count() == 1
    assert Product.objects.get().category == lercher_reference.category


def test_import_one_loupe_like_reference(lercher_reference):
    call_command("import_products", "--only", TC_VIEW, stdout=io.StringIO())
    product = Product.objects.get(slug=TC_VIEW)
    assert product.brand == lercher_reference.brand
    assert (product.category.name, product.category.parent) == ("Бинокулярные лупы", lercher_reference.category)
    assert product.price_rub == Decimal("106000") and product.stock_qty == 35 and product.is_active
    assert list(product.characteristics) == ["Оптика", "Рабочие параметры", "Гарантия и комплектация",
                                             "Конструкция и аксессуары"]
    assert product.loupe_data() == {"kind": "individual", "options": [{"zoom": "2.5×", "field": "90–110 мм"}],
                                    "distances": ["360 мм", "420 мм"], "frames": [], "ask_ipd": True, "ipds": []}
    assert product.loupe_demo and product.loupe_optics == "Галилеевская" and product.loupe_mount == "TTL"
    block = product.content_blocks.get()
    assert (block.block_type, block.title, block.subtitle) == ("fitting", "Подбор оптики",
                                                               "Всего два параметра для точной посадки")
    assert block.image.name == "content/lercher-logo.webp"  # логотип — тот же файл, что у XC-View 2.8
    assert Product.objects.count() == 2


def test_import_skips_existing_and_update_keeps_photos(lercher_reference, settings, tmp_path):
    from .models import ProductImage

    settings.MEDIA_ROOT = tmp_path
    call_command("import_products", "--only", TC_VIEW, stdout=io.StringIO())
    product = Product.objects.get(slug=TC_VIEW)
    ProductImage.objects.create(product=product, image=_upload((800, 800)))  # фото, добавленное в админке
    photos = product.images.count()
    Product.objects.filter(pk=product.pk).update(price=Decimal("99000"))

    out = io.StringIO()
    call_command("import_products", "--only", TC_VIEW, stdout=out)
    assert "пропущен" in out.getvalue()
    assert Product.objects.get(pk=product.pk).price == Decimal("99000")

    call_command("import_products", "--only", TC_VIEW, "--update", stdout=io.StringIO())
    product.refresh_from_db()
    assert product.price == Decimal("106000") and product.images.count() == photos
    assert product.content_blocks.count() == 1 and product.loupe_options.count() == 1


def test_import_microscope_and_light_have_no_fitting_block(lercher_reference):
    call_command("import_products", "--only", "carl-zeiss-extaro-300-premium", "--only", "osvetitel-hl8200-zumax",
                 stdout=io.StringIO())
    for slug in ("carl-zeiss-extaro-300-premium", "osvetitel-hl8200-zumax"):
        product = Product.objects.get(slug=slug)
        assert not product.is_loupe and not product.content_blocks.exists() and not product.loupe_options.exists()
    assert Brand.objects.get(name="Zumax").country == "Китай"


def test_import_bad_file_loads_nothing(lercher_reference, tmp_path):
    import json

    from django.core.management.base import CommandError

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"brands": {}, "fitting": {}, "products": [
        {"slug": "a", "name": "А", "brand": "I.C. Lercher", "category": "Оптика", "price": 1, "stock_qty": 1,
         "description": "x", "characteristics": {"Оптика": ["x"]}},
        {"slug": "b", "name": "Б", "brand": "Нет такого", "category": "Оптика", "price": 1, "stock_qty": 1,
         "description": "x", "characteristics": {"Оптика": ["x"]}, "fitting": "individual"},
    ]}), encoding="utf-8")
    with pytest.raises(CommandError, match="Нет такого"):
        call_command("import_products", str(bad), stdout=io.StringIO())
    assert Product.objects.count() == 1


def data_file(name: str) -> str:
    from .management.commands.import_products import DEFAULT_FILE

    return str(DEFAULT_FILE.parent / name)


OPTIKA_FILE = data_file("optika.json")
SECOND_FILE = data_file("mikroskopy-ustanovki-skanery.json")
GREENDENT_FILE = data_file("greenmed.json")
NSK_FILE = data_file("nsk.json")


def test_import_sorts_optics_into_subcategories(lercher_reference):
    """Лупы, осветители и микроскопы — в подкатегориях «Оптики»; товар, заведённый в админке, переносится в свою."""
    optics = lercher_reference.category
    out = io.StringIO()
    call_command("import_products", stdout=out)
    assert "перенесён: Бинокулярная лупа TTL XC-View 2.8 — из «Оптика» в «Оптика / Бинокулярные лупы»" in out.getvalue()
    children = list(optics.children.order_by("sort_order").values_list("name", "slug"))
    assert children == [("Бинокулярные лупы", "binokulyarnye-lupy"), ("Осветители", "osvetiteli"),
                        ("Микроскопы", "mikroskopy")]
    counts = {c.name: c.products.count() for c in optics.children.all()}
    assert counts == {"Бинокулярные лупы": 15, "Осветители": 4, "Микроскопы": 4}
    assert not optics.products.exists() and "не разложен" not in out.getvalue()

    # Повторный запуск ничего не меняет
    out = io.StringIO()
    call_command("import_products", stdout=out)
    assert "Готово: создан — 0, обновлён — 0, перенесён — 0, пропущен — 23" in out.getvalue()  # 22 из файла и 1 из move


def test_import_moves_existing_product_and_warns_about_leftovers(lercher_reference):
    """Товар, загруженный раньше прямо в «Оптику», при повторной загрузке переезжает; лишнее в «Оптике» — предупреждение."""
    call_command("import_products", "--only", TC_VIEW, stdout=io.StringIO())
    Product.objects.filter(slug=TC_VIEW).update(category=lercher_reference.category, price=Decimal("99000"))
    Product.objects.create(name="Насадка неизвестная", brand=lercher_reference.brand,
                           category=lercher_reference.category, price=Decimal("1"))

    out = io.StringIO()
    call_command("import_products", "--only", TC_VIEW, stdout=out)
    product = Product.objects.get(slug=TC_VIEW)
    assert product.category.name == "Бинокулярные лупы" and product.price == Decimal("99000")  # остальное не тронуто
    assert "перенесён — 1" in out.getvalue()
    assert "не разложен: Бинокулярная лупа TTL XC-View 2.8" in out.getvalue()  # не в --only, остался в «Оптике»
    assert "не разложен: Насадка неизвестная" in out.getvalue()


def test_import_second_file_microscopes_units_scanners(lercher_reference):
    import json

    from .management.commands.import_products import validate

    with open(SECOND_FILE, encoding="utf-8") as f:
        data = json.load(f)
    assert validate(data) == []
    out = io.StringIO()
    call_command("import_products", OPTIKA_FILE, SECOND_FILE, "--dry-run", stdout=out)
    assert "Было бы: создан — 50, обновлён — 0, перенесён — 1" in out.getvalue()  # 48-й — EXTARO 300 Essential, +2 — Intego CS

    call_command("import_products", SECOND_FILE, "--only", "alltion-am-5000vfr-fora", "--only",
                 "sirona-intego-ts-vlazhnaya-aspiraciya", "--only", "intraoralnyy-skaner-shining-3d-aoralscan-3",
                 stdout=io.StringIO())
    scope = Product.objects.get(slug="alltion-am-5000vfr-fora")
    assert (scope.category.name, scope.category.parent) == ("Микроскопы", lercher_reference.category)
    assert scope.brand.country == "Китай" and scope.price_rub == Decimal("1518000") and not scope.is_loupe
    unit = Product.objects.get(slug="sirona-intego-ts-vlazhnaya-aspiraciya")
    assert unit.category.name == "Установки" and unit.category.parent is None
    assert unit.price_rub == Decimal("1205400") and unit.brand.name == "Dentsply Sirona"
    assert list(unit.characteristics) == ["Модуль врача", "Модуль ассистента", "Гарантия и комплектация",
                                          "Конструкция и аксессуары"]
    scanner = Product.objects.get(slug="intraoralnyy-skaner-shining-3d-aoralscan-3")
    assert (scanner.category.name, scanner.category.parent.name) == ("Сканеры", "Цифровое оборудование")
    assert scanner.stock_qty == 0
    # Порядок групп — как в файле: Postgres хранит ключи jsonb по длине, названия подобраны под это
    scanner.refresh_from_db()
    assert list(scanner.characteristics) == ["Сканирование", "Рабочие параметры", "Программы и аксессуары",
                                             "Гарантия и комплектация"]
    assert not scanner.content_blocks.exists()


@pytest.mark.django_db
def test_migration_scanners_subcategory_and_catalog_order():
    """0017: разделы по наполнению — Оптика, Цифровое, Установки, Наконечники; сканеры — в «Цифровое / Сканеры»."""
    import importlib

    from django.apps import apps

    migration = importlib.import_module("apps.catalog.migrations.0017_scanners_subcategory_and_order")
    tops = {name: Category.objects.create(name=name, sort_order=order) for name, order in
            [("Оптика", 1), ("Наконечники", 2), ("Цифровое оборудование", 3), ("Установки", 4)]}
    brand = Brand.objects.create(name="Shining 3D")
    scanner = Product.objects.create(name="Сканер Elf", slug="intraoralnyy-skaner-shining-3d-aoralscan-elf",
                                     brand=brand, category=tops["Цифровое оборудование"], price=Decimal("1"))
    other = Product.objects.create(name="Визиограф", slug="viziograf", brand=brand,
                                   category=tops["Цифровое оборудование"], price=Decimal("1"))

    migration.forward(apps, None)
    order = list(Category.objects.filter(parent=None).order_by("sort_order").values_list("name", flat=True))
    assert order == ["Оптика", "Цифровое оборудование", "Установки", "Наконечники"]
    scanner.refresh_from_db(); other.refresh_from_db()
    assert (scanner.category.name, scanner.category.parent_id) == ("Сканеры", tops["Цифровое оборудование"].id)
    assert other.category_id == tops["Цифровое оборудование"].id  # не сканер — остаётся в разделе
    migration.forward(apps, None)  # повторно — без второй подкатегории
    assert Category.objects.filter(name="Сканеры").count() == 1

    migration.backward(apps, None)
    scanner.refresh_from_db()
    assert scanner.category_id == tops["Цифровое оборудование"].id and not Category.objects.filter(name="Сканеры")
    order = list(Category.objects.filter(parent=None).order_by("sort_order").values_list("name", flat=True))
    assert order == ["Оптика", "Наконечники", "Цифровое оборудование", "Установки"]


def test_import_texts_updates_only_description_and_characteristics(lercher_reference):
    """--texts: исправить карточку на проде — цена, остаток, название и фото из админки остаются как были."""
    import json

    from django.core.management.base import CommandError

    from .models import ProductImage

    elf = "intraoralnyy-skaner-shining-3d-aoralscan-elf"
    call_command("import_products", SECOND_FILE, "--only", elf, stdout=io.StringIO())
    product = Product.objects.get(slug=elf)
    ProductImage.objects.create(product=product, image=_upload((800, 800)))  # фото из админки
    photos = product.images.count()
    Product.objects.filter(pk=product.pk).update(name="Elf (правка в админке)", price=Decimal("777000"), stock_qty=1,
                                                 description="старое описание",
                                                 characteristics={"Сканирование": ["Вес: 124 г"]})

    out = io.StringIO()
    call_command("import_products", SECOND_FILE, "--only", elf, "--texts", stdout=out)
    assert "тексты обновлены: Elf (правка в админке)" in out.getvalue() and "обновлён — 1" in out.getvalue()
    product.refresh_from_db()
    with open(SECOND_FILE, encoding="utf-8") as f:
        item = next(p for p in json.load(f)["products"] if p["slug"] == elf)
    assert product.description == item["description"] and product.characteristics == item["characteristics"]
    assert "Вес: 106 г без кабеля" in product.characteristics["Рабочие параметры"]
    assert (product.name, product.price, product.stock_qty) == ("Elf (правка в админке)", Decimal("777000"), 1)
    assert product.images.count() == photos

    # Файл отката из data/otkat возвращает прежние тексты тем же способом
    call_command("import_products", data_file("otkat/2026-12-14-skanery.json"), "--texts", stdout=io.StringIO())
    product.refresh_from_db()
    assert "Вес: 124 г без кабеля" in product.characteristics["Рабочие параметры"]
    assert (product.price, product.images.count()) == (Decimal("777000"), photos)

    with pytest.raises(CommandError):
        call_command("import_products", SECOND_FILE, "--only", elf, "--texts", "--update", stdout=io.StringIO())


def test_import_texts_updates_loupe_specs_but_not_order_form(lercher_reference):
    """--texts у лупы: глубина, вес, угол, вертикаль и поле обзора — из файла; увеличения, расстояния, межзрачковое
    в форме заказа, цена и остаток — как были. Откат из data/otkat возвращает поле обзора с прода."""
    from .models import LoupeDistance, LoupeOption

    slf = "binokulyarnye-lupy-slf-zumax"
    product = Product.objects.create(name="Бинокулярные лупы SLF Zumax", slug=slf, brand=Brand.objects.create(name="Zumax"),
                                     category=lercher_reference.category, price=Decimal("48500"), stock_qty=35,
                                     is_loupe=True, loupe_kind="universal", loupe_depth="150 мм", loupe_weight="60 г",
                                     loupe_tilt="0–30°", loupe_vertical="до 3 мм")
    # Как в админке на проде: «3» без знака, поле — как ввели; 4.0× в файле нет — его не трогают
    for zoom, field in (("2.5×", "150 мм"), ("3", "140"), ("3.5×", "130 мм"), ("4.0×", "50 мм")):
        LoupeOption.objects.create(product=product, zoom=zoom, field_of_view=field)
    LoupeDistance.objects.create(product=product, distance="420 мм")

    out = io.StringIO()
    call_command("import_products", OPTIKA_FILE, "--only", slf, "--texts", stdout=out)
    assert "тексты обновлены: Бинокулярные лупы SLF Zumax" in out.getvalue()
    product.refresh_from_db()
    assert (product.loupe_depth, product.loupe_weight, product.loupe_tilt, product.loupe_vertical) == (
        "—", "—", "0–40°", "до 6 мм")
    assert dict(product.loupe_options.values_list("zoom", "field_of_view")) == {
        "2.5×": "80–120 мм", "3": "70–100 мм", "3.5×": "60–84 мм", "4.0×": "50 мм"}
    assert list(product.loupe_distances.values_list("distance", flat=True)) == ["420 мм"]
    assert (product.price, product.stock_qty) == (Decimal("48500"), 35)
    assert "Zumax SLF" in product.characteristics["Гарантия и комплектация"]
    assert "Глубина фокуса: —" in product.characteristics["Оптика"]

    call_command("import_products", data_file("otkat/2026-12-15-optika.json"), "--only", slf, "--texts",
                 stdout=io.StringIO())
    product.refresh_from_db()
    assert dict(product.loupe_options.values_list("zoom", "field_of_view"))["3"] == "140"
    assert "Zuma SLF" in product.characteristics["Гарантия и комплектация"]
    assert product.loupe_tilt == "0–40°"  # прежних параметров в открытых данных нет — откат их не трогает

    # Увеличения, которого у товара нет, — только отметка в выводе, строка в форме заказа не появляется
    LoupeOption.objects.filter(product=product, zoom="3.5×").delete()
    out = io.StringIO()
    call_command("import_products", OPTIKA_FILE, "--only", slf, "--texts", stdout=out)
    assert "нет увеличения 3.5× — поле обзора не поставлено" in out.getvalue()
    assert product.loupe_options.count() == 3


def test_import_creates_loupe_with_tilt_and_vertical(lercher_reference):
    call_command("import_products", "--only", "binokulyarnye-lupy-slh-25-zumax-s-osvetitelem-hl8000", stdout=io.StringIO())
    product = Product.objects.get(slug="binokulyarnye-lupy-slh-25-zumax-s-osvetitelem-hl8000")
    assert (product.loupe_tilt, product.loupe_vertical, product.loupe_depth) == ("0–40°", "до 6 мм", "—")
    assert product.loupe_data()["options"] == [{"zoom": "2.5×", "field": "80–120 мм"}]


def test_import_every_card_keeps_group_order_in_postgres(lercher_reference):
    """Все карточки обоих файлов: после сохранения в базу группы «Главного о товаре» идут в том же порядке, что в файле."""
    import json

    # --update: XC-View 2.8 уже на сайте (фикстура), его тексты тоже должны записаться из файла
    call_command("import_products", OPTIKA_FILE, SECOND_FILE, GREENDENT_FILE, "--update", stdout=io.StringIO())
    for name in (OPTIKA_FILE, SECOND_FILE, GREENDENT_FILE):
        with open(name, encoding="utf-8") as f:
            data = json.load(f)
        for item in data["products"]:
            product = Product.objects.get(slug=item["slug"])
            assert list(product.characteristics) == list(item["characteristics"]), item["slug"]
            assert product.category.parent is not None or "/" not in item["category"]


def test_import_same_slug_in_two_files_is_an_error(lercher_reference, tmp_path):
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="есть в нескольких файлах"):
        call_command("import_products", OPTIKA_FILE, OPTIKA_FILE, stdout=io.StringIO())
    assert Product.objects.count() == 1


VISIONX = "binokulyarnaya-lupa-ttl-visionx-30"


def test_import_adds_background_free_photos_once(lercher_reference, tmp_path):
    """Фото из data/photos/<адрес>/ — у нового товара и у загруженного раньше без фото; свои фото товара не трогаются."""
    from PIL import Image

    from .models import ProductImage

    out = io.StringIO()
    call_command("import_products", "--only", VISIONX, "--dry-run", stdout=out)
    assert "[фото: 2]" in out.getvalue() and "фото добавлены у 1" in out.getvalue()
    assert not ProductImage.objects.exists() and not list(tmp_path.rglob("*.webp"))  # проверка без записи

    call_command("import_products", "--only", VISIONX, stdout=io.StringIO())
    product = Product.objects.get(slug=VISIONX)
    images = list(product.images.all())
    assert [(i.sort_order, i.is_primary, i.alt_text) for i in images] == [(1, True, product.name), (2, False, product.name)]
    for image in images:
        assert (tmp_path / image.image.name).exists() and image.image.name.endswith(".webp")
    assert Image.open(tmp_path / images[0].image.name).mode == "RGBA"  # фон прозрачный

    out = io.StringIO()
    call_command("import_products", "--only", VISIONX, stdout=out)
    assert product.images.count() == 2 and "фото добавлены у 0" in out.getvalue()  # второй раз не дублируются

    # Загружен раньше без фото — фото добавляются, остальное не меняется; фото из админки — не трогаются
    product.images.all().delete()
    Product.objects.filter(pk=product.pk).update(price=Decimal("99000"))
    call_command("import_products", "--only", VISIONX, stdout=io.StringIO())
    assert product.images.count() == 2 and Product.objects.get(pk=product.pk).price == Decimal("99000")
    product.images.all().delete()
    ProductImage.objects.create(product=product, image=_upload((800, 800)))
    call_command("import_products", "--only", VISIONX, stdout=io.StringIO())
    assert product.images.count() == 1


def test_import_replace_photos_swaps_only_import_photos(lercher_reference, tmp_path, django_capture_on_commit_callbacks):
    """--replace-photos: фото, которые ставил импорт, заменяются новыми из папки, старые файлы стираются;
    при проверке без записи и у товара с фото из админки ничего не меняется."""
    from .models import ProductImage

    call_command("import_products", "--only", VISIONX, stdout=io.StringIO())
    product = Product.objects.get(slug=VISIONX)
    old = [image.image.name for image in product.images.all()]

    out = io.StringIO()
    call_command("import_products", "--only", VISIONX, "--replace-photos", "--dry-run", stdout=out)
    assert "фото добавлены у 1 (из них заменены у 1)" in out.getvalue()
    assert [image.image.name for image in product.images.all()] == old

    out = io.StringIO()
    with django_capture_on_commit_callbacks(execute=True):
        call_command("import_products", "--only", VISIONX, "--replace-photos", stdout=out)
    assert "фото добавлены у 1 (из них заменены у 1)" in out.getvalue()
    new = list(product.images.all())
    assert [(i.sort_order, i.is_primary) for i in new] == [(1, True), (2, False)]
    assert not {i.image.name for i in new} & set(old) and all((tmp_path / i.image.name).exists() for i in new)
    assert not any((tmp_path / name).exists() for name in old)  # старые файлы стёрты

    ProductImage.objects.create(product=product, image=_upload((800, 800)))  # фото из админки
    out = io.StringIO()
    with django_capture_on_commit_callbacks(execute=True):
        call_command("import_products", "--only", VISIONX, "--replace-photos", stdout=out)
    assert "фото из админки — не заменены" in out.getvalue() and product.images.count() == 3


def test_import_extaro_configurations_share_essential_photos(lercher_reference):
    """Classic Plus и Premium получают те же файлы, что у EXTARO 300 Essential с прода, — без копий."""
    from .models import ProductImage

    zeiss = Brand.objects.create(name="Carl Zeiss", country="Германия")
    essential = Product.objects.create(name="Carl Zeiss EXTARO 300 Essential", slug="carl-zeiss-extaro-300-essential",
                                       brand=zeiss, category=lercher_reference.category, price=Decimal("2000000"))
    for name in ("products/extaro-1.webp", "products/extaro-2.webp"):
        image = ProductImage(product=essential, alt_text=essential.name)
        image.image.name = name
        image.save()

    out = io.StringIO()
    call_command("import_products", "--only", "carl-zeiss-extaro-300-classic-plus", "--only",
                 "carl-zeiss-extaro-300-premium", "--only", "carl-zeiss-extaro-300-essential", stdout=out)
    for slug in ("carl-zeiss-extaro-300-classic-plus", "carl-zeiss-extaro-300-premium"):
        product = Product.objects.get(slug=slug)
        assert [i.image.name for i in product.images.all()] == ["products/extaro-1.webp", "products/extaro-2.webp"]
        assert {i.alt_text for i in product.images.all()} == {product.name}
    assert essential.images.count() == 2 and "фото добавлены у 2" in out.getvalue()

    out = io.StringIO()
    call_command("import_products", "--only", "carl-zeiss-extaro-300-premium", stdout=out)
    assert Product.objects.get(slug="carl-zeiss-extaro-300-premium").images.count() == 2  # повтор не дублирует


def test_photo_folders_belong_to_cards_and_are_transparent():
    """Каждая папка в data/photos — адрес товара из файлов загрузки, фото — квадратный WebP до 1600 px
    с прозрачным фоном (без растягивания маленьких исходников)."""
    import json

    from PIL import Image

    from .management.commands.import_products import PHOTOS_DIR, photo_files

    slugs = set()
    for name in (OPTIKA_FILE, SECOND_FILE, GREENDENT_FILE, NSK_FILE):
        with open(name, encoding="utf-8") as f:
            data = json.load(f)
        slugs |= {item["slug"] for item in data["products"]}
        assert not set(data.get("same_photos", {})) & {p.name for p in PHOTOS_DIR.iterdir()}  # или свои, или общие
    folders = [p for p in PHOTOS_DIR.iterdir() if p.is_dir()]
    assert folders and {p.name for p in folders} <= slugs
    for folder in folders:
        files = photo_files(folder.name)
        assert [f.stem for f in files] == [str(n) for n in range(1, len(files) + 1)], folder.name
        for path in files:
            with Image.open(path) as img:
                assert (img.format, img.mode) == ("WEBP", "RGBA") and img.width == img.height, path
                assert 300 <= img.width <= 1600, path
                assert img.getchannel("A").getextrema()[0] == 0, path  # есть прозрачность


def test_import_greendent_units_get_variant_blocks(lercher_reference, settings):
    """GreenMED: установка — карточка на модель и подачу, обивка — выбор с доплатой (галочка «Установка GREEN DENT»);
    разделы со страницы производителя — блоками с картинками, картинка в медиа одна на все карточки; повторная загрузка
    блоки не дублирует, блок из админки не трогает. Микроскопы — свои карточки с тремя креплениями."""
    import json
    from pathlib import Path

    from .management.commands.import_products import validate
    from .models import ProductContentBlock
    from .mounts import CEILING, WALL, WHEELS, mount_choices

    with open(GREENDENT_FILE, encoding="utf-8") as f:
        data = json.load(f)
    assert validate(data) == []
    call_command("import_products", GREENDENT_FILE, "--only", "greenmed-s300-verhnyaya-podacha",
                 "--only", "greenmed-s300-nizhnyaya-podacha", "--only", "greenmed-s800-nizhnyaya-podacha",
                 "--only", "greenmed-c-clear-mayatnik", stdout=io.StringIO())
    unit = Product.objects.get(slug="greenmed-s300-verhnyaya-podacha")
    assert unit.category.name == "Установки" and unit.price_rub == Decimal("385110") and unit.brand.country == "Китай"
    assert unit.unit_variants and unit.images.count() == 1
    assert [(o.name, o.value, o.price_delta) for o in unit.options.all()] == [
        ("Обивка", "бесшовная обивка", Decimal("0")), ("Обивка", "мягкая обивка", Decimal("38090"))]
    blocks = list(unit.content_blocks.all())
    assert [b.title for b in blocks] == [
        "Блок врача", "Панель управления", "Поднос для инструментов", "8-точечный LED-светильник",
        "Керамическая плевательница", "Многофункциональная педаль", "Кресло", "Обивка", "Гидроблок", "В подарок"]
    assert {b.block_type for b in blocks} == {ProductContentBlock.BlockType.TEXT}
    assert blocks[0].image.name == "content/greenmed/doctor1.webp" and "Три шланга стандарта MidWest" in blocks[0].data
    lower = Product.objects.get(slug="greenmed-s300-nizhnyaya-podacha")
    lower_blocks = {b.title: b for b in lower.content_blocks.all()}
    assert lower_blocks["Блок врача"].image.name == "content/greenmed/doctor1-1.webp" and "Столик врача" in lower_blocks
    # одна картинка в медиа на все карточки
    assert lower_blocks["Многофункциональная педаль"].image.name == "content/greenmed/pedal.webp"
    media = Path(settings.MEDIA_ROOT) / "content/greenmed"
    assert [p.name for p in media.iterdir() if p.name.startswith("pedal")] == ["pedal.webp"]
    soft_only = Product.objects.get(slug="greenmed-s800-nizhnyaya-podacha")
    assert not soft_only.unit_variants and not soft_only.options.exists()
    assert "Система дезинфекции" in soft_only.content_blocks.values_list("title", flat=True)
    scope = Product.objects.get(slug="greenmed-c-clear-mayatnik")
    assert mount_choices(scope) == [WHEELS, WALL, CEILING] and not scope.content_blocks.exists()
    assert not scope.unit_variants

    ProductContentBlock.objects.create(product=unit, title="Видео из админки", body="ссылка")
    ProductContentBlock.objects.filter(product=unit, title="Обивка").update(data=[{"label": "старое", "value": ""}])
    call_command("import_products", GREENDENT_FILE, "--only", "greenmed-s300-verhnyaya-podacha", "--texts",
                 stdout=io.StringIO())
    titles = list(unit.content_blocks.values_list("title", flat=True))
    assert titles.count("Обивка") == 1 and "Видео из админки" in titles and len(titles) == 11
    assert unit.content_blocks.get(title="Обивка").data[0]["label"] == "Бесшовная"

    bad = {"products": [dict(data["products"][5], blocks=[{"title": "", "data": [{"label": 1}]}])]}
    assert any("blocks" in error for error in validate(bad))
    for image in ("greenmed/нет-такого.webp", "../photos/greenmed-c-clear/1.webp", "greenmed/doctor1.png"):
        bad = {"products": [dict(data["products"][5], blocks=[{"title": "Блок", "image": image}])]}
        assert any("image" in error for error in validate(bad)), image


def test_greendent_units_facts_by_model():
    """Что у какой модели — сверено с поставщиком, каталогом PDF и сайтом производителя:
    COLORFUL — не S300 в другом цвете: 4-точечный светильник, память на 3 положения, неповоротный гидроблок,
    гарантия 24 месяца; S300 и с нижней подачей — 8-точечный; у S800 только мягкая обивка и дезинфекция."""
    import json

    with open(GREENDENT_FILE, encoding="utf-8") as f:
        cards = {p["slug"]: p for p in json.load(f)["products"]}
    facts = {  # модель: (светильник, память, поворотный гидроблок, гарантия, выбор обивки, подарок)
        "greenmed-s200": ("4-точечный", "до 3", "да", "12 месяцев", True, False),
        "greenmed-s300-colorful": ("4-точечный", "до 3", "нет", "24 месяца", True, True),
        "greenmed-s300": ("8-точечный", "до 9", "да", "12 месяцев", True, True),
        "greenmed-s800": ("8-точечный", "до 9", "да", "12 месяцев", False, True),
    }
    for model, (lamp, memory, swivel, warranty, choice, gift) in facts.items():
        for supply, word in (("nizhnyaya-podacha", "нижняя"), ("verhnyaya-podacha", "верхняя")):
            card = cards[f"{model}-{supply}"]
            lines = [line for group in card["characteristics"].values() for line in group]
            titles = [b["title"] for b in card["blocks"]]
            assert f"Подача инструментов: {word}" in lines, card["slug"]
            assert any(line.startswith(f"Светильник: {lamp}") for line in lines), card["slug"]
            assert f"{lamp} LED-светильник" in titles, card["slug"]
            assert f"Память положений кресла: {memory}" in lines and f"Поворотный гидроблок: {swivel}" in lines
            assert f"Гарантия: {warranty}" in lines and "Стулья в комплекте: 2" in lines
            assert ("variants" in card) is choice and ("В подарок" in titles) is gift, card["slug"]
            assert "Количество инструментов: 6" in lines and "Шланг с разъёмом Midwest: 3" in lines
            assert not any("Стул" in t for t in titles)  # про стулья — только «2», без уточнений
    assert "Система дезинфекции" in [b["title"] for b in cards["greenmed-s800-verhnyaya-podacha"]["blocks"]]


def test_greendent_color_palette_matches_cards():
    """Палитра цветов обивки (static/data/greenmed-colors.json): только у карточек установок GreenMED, набор — под
    каждую обивку карточки, у каждого цвета есть фото, цвет по умолчанию — из палитры. На цену не влияет."""
    import json
    import re
    from pathlib import Path

    from django.conf import settings

    static = Path(settings.BASE_DIR) / "static"
    palette = json.loads((static / "data/greenmed-colors.json").read_text(encoding="utf-8"))["products"]
    with open(GREENDENT_FILE, encoding="utf-8") as f:
        cards = {p["slug"]: p for p in json.load(f)["products"]}
    assert set(palette) == {slug for slug, card in cards.items() if card["category"] == "Установки"}
    for slug, entry in palette.items():
        card = cards[slug]
        upholstery = [o["value"] for o in card["variants"][0]["options"]] if "variants" in card else ["мягкая обивка"]
        assert [s["upholstery"] for s in entry["sets"]] == upholstery, slug
        images = [c["image"] for s in entry["sets"] for c in s["colors"]]
        assert entry["default"] in images and len(images) == len(set(images)), slug
        for s in entry["sets"]:
            assert len(s["colors"]) >= 10, slug
            for color in s["colors"]:
                assert re.fullmatch(r"#[0-9A-F]{6}", color["hex"]), (slug, color)
                assert (static / "img/greenmed" / slug / f"{color['image']}.webp").is_file(), (slug, color)
    folders = {p.name for p in (static / "img/greenmed").iterdir() if p.is_dir()}
    assert folders == set(palette)


def test_import_unit_variants_keep_ids_and_follow_file(tmp_path):
    """Варианты установки из файла: при --update у тех же строк id не меняется (корзины клиентов верны), доплата
    обновляется, лишние удаляются; --texts варианты не трогает; неверный раздел variants не загружается."""
    import json

    from .management.commands.import_products import validate

    def card(options, **extra):
        return {"products": [{
            "slug": "unit-x", "name": "Установка X", "brand": "GreenMED", "category": "Установки", "price": 100000, "stock_qty": 1,
            "description": "Установка", "characteristics": {"Модуль врача": ["Количество инструментов: 6"]},
            "variants": [{"name": "Обивка", "options": options}], **extra}], "brands": {"GreenMED": "Китай"}}

    path = tmp_path / "unit.json"
    path.write_text(json.dumps(card([{"value": "бесшовная обивка", "price_delta": 0},
                                     {"value": "мягкая обивка", "price_delta": 30000},
                                     {"value": "кожа", "price_delta": 50000}]), ensure_ascii=False), encoding="utf-8")
    call_command("import_products", str(path), stdout=io.StringIO())
    unit = Product.objects.get(slug="unit-x")
    ids = {o.value: o.id for o in unit.options.all()}
    assert unit.unit_variants and list(ids) == ["бесшовная обивка", "мягкая обивка", "кожа"]

    path.write_text(json.dumps(card([{"value": "бесшовная обивка", "price_delta": 0},
                                     {"value": "мягкая обивка", "price_delta": 31000}]), ensure_ascii=False),
                    encoding="utf-8")
    call_command("import_products", str(path), "--texts", stdout=io.StringIO())
    assert unit.options.count() == 3 and unit.options.get(value="мягкая обивка").price_delta == Decimal("30000")
    call_command("import_products", str(path), "--update", stdout=io.StringIO())
    rows = list(unit.options.all())
    assert [(o.id, o.price_delta) for o in rows] == [(ids["бесшовная обивка"], Decimal("0")),
                                                      (ids["мягкая обивка"], Decimal("31000"))]

    for options in ([{"value": "одна", "price_delta": 0}],
                    [{"value": "a", "price_delta": 10}, {"value": "b", "price_delta": 0}],
                    [{"value": "a", "price_delta": 0}, {"value": "b", "price_delta": -5}],
                    [{"value": "a", "price_delta": 0}, {"value": "a", "price_delta": 5}]):
        assert any("variants" in e for e in validate(card(options))), options


# --- варианты установки GREEN DENT: общий модуль variants.py (копия — в api/app/ai/variants.py)


def test_variants_pick_one_per_group_base_first():
    from types import SimpleNamespace as O

    from . import variants

    rows = [O(id=1, name="Подача", value="нижняя подача"), O(id=2, name="Подача", value="верхняя подача"),
            O(id=3, name="Обивка", value="бесшовная обивка"), O(id=4, name="Обивка", value="мягкая обивка")]
    assert list(variants.groups(rows)) == ["Подача", "Обивка"]
    ids = lambda chosen: [o.id for o in chosen]  # noqa: E731
    assert ids(variants.pick(rows)) == [1, 3]                       # ничего не выбрано — база
    assert ids(variants.pick(rows, [4])) == [1, 4]                  # выбрана мягкая — подача базовая
    assert ids(variants.pick(rows, [2, 4])) == [2, 4]
    assert ids(variants.pick(rows, [2, 1, 4])) == [1, 4]               # два из одной группы — первый по порядку
    assert ids(variants.pick(rows, [99, "x", None])) == [1, 3]      # мусор — база
    assert ids(variants.pick(rows, {"Обивка": "Мягкая  обивка"})) == [1, 4]  # по названию, регистр и пробелы не важны
    assert ids(variants.pick(rows, {"Подача": "верхняя подача", "Чужое": "да"})) == [2, 3]
    assert variants.pick([], [1]) == []
    chosen = variants.pick(rows, [2, 4])
    assert variants.key(chosen) == "2,4" and variants.label(chosen) == "верхняя подача, мягкая обивка"
    assert variants.with_variant("Установка", chosen) == "Установка (верхняя подача, мягкая обивка)"
    assert variants.with_variant("Установка", []) == "Установка"
    assert variants.is_base(rows, variants.pick(rows)) and not variants.is_base(rows, chosen)


def test_admin_shows_unit_checkbox_and_variant_rows(admin_client):
    product = Product.objects.create(name="Установка", brand=Brand.objects.create(name="GreenMED"),
                                     category=Category.objects.create(name="Установки"), price=1000)
    html = admin_client.get(f"/admin/catalog/product/{product.pk}/change/").content.decode()
    assert "Установка GREEN DENT: выбор подачи и обивки" in html and "Варианты установки" in html


def test_nsk_file_handpieces_and_devices_corrected_by_nsk():
    """NSK: только NSK, 95 позиций — 61 наконечник в трёх разделах и 34 прибора в шести; фото — у всех;
    в «Основном» и «Рабочих параметрах» строки «Название: значение». Ошибки продавца исправлены по инструкциям и каталогам NSK —
    проверяем самые важные."""
    import json
    import re
    from collections import Counter
    from pathlib import Path

    from .management.commands.import_products import validate

    with open(NSK_FILE, encoding="utf-8") as f:
        data = json.load(f)
    assert validate(data) == []
    cards = {p["slug"]: p for p in data["products"]}
    assert len(cards) == 95 and data["brands"] == {"NSK": "Япония"}
    assert {p["brand"] for p in cards.values()} == {"NSK"}
    assert Counter(p["category"] for p in cards.values()) == {
        "Наконечники / Турбинные": 17, "Наконечники / Угловые": 35, "Наконечники / Прямые": 9,
        "Приборы / Хирургия и имплантология": 9, "Приборы / Скалеры": 8, "Приборы / Профгигиена": 7,
        "Приборы / Эндодонтия": 4, "Приборы / Микромоторы": 3, "Приборы / Зуботехнические": 3}
    photos = Path(NSK_FILE).parent / "photos"
    # фото без фона от владельца — у всех моделей
    assert sum((photos / slug / "1.webp").exists() for slug in cards) == len(cards)
    warranty = r"Гарантия: (6|12) месяцев|Гарантия: 24 месяца"
    no_warranty = {"nsk-surgic-pro", "nsk-surgic-pro2", "nsk-surgic-pro2-osseo-100-plus", "nsk-variosurg3",
                   "nsk-variosurg3-bez-pedali", "nsk-isd900", "nsk-osseo-100", "nsk-osseo-100-plus"}  # у продавца срока нет
    for slug, card in cards.items():
        lines = [line for group in card["characteristics"].values() for line in group]
        compare = card["characteristics"]["Основное"] + card["characteristics"]["Рабочие параметры"]
        assert all(re.fullmatch(r"[^:]+: .+", line) for line in compare), slug  # сравнение в чате
        assert card["stock_qty"] == 3 and card["price"] > 0 and round(card["price"], 2) == card["price"], slug
        assert "nsella" not in card["description"].lower() and "None" not in json.dumps(card, ensure_ascii=False)
        root, kind = card["category"].split(" / ")
        if root == "Приборы":
            assert any(re.fullmatch(warranty, x) for x in lines) == (slug not in no_warranty), slug
            continue
        assert re.fullmatch(warranty, card["characteristics"]["Основное"][-1]), slug
        assert card["name"].startswith({"Турбинные": "Турбинный", "Угловые": ("Угловой", "Хирургический угловой"),
                                        "Прямые": ("Прямой", "Хирургический прямой")}[kind]), slug
        model = card["name"].split(" NSK ")[1]  # «Ti-Max Z900L», «DynaLED M600LG M4», «nano95LS 1:5»
        has_light = any(line.startswith("Подсветка: есть") or "светодиод" in line for line in lines)
        assert has_light == bool(re.search(r"\d[KS]?(L|LS|LG)\b", model)), (slug, model)  # L в модели NSK — со светом

    def line(slug, name):
        return next(x for g in cards[slug]["characteristics"].values() for x in g if x.startswith(name + ": "))

    # ошибки продавца → данные NSK
    assert line("nsk-ti-max-z800sl", "Подключение") == "Подключение: соединение Sirona"
    assert line("nsk-ti-max-z900sl", "Подключение") == "Подключение: соединение Sirona"
    assert "Midwest" in line("nsk-ti-max-x450-m4", "Подключение")
    assert line("nsk-ti-max-x450l", "Головка") == "Головка: под углом 45°, Ø11,2 × 13,5 мм"
    assert line("nsk-ti-max-x15", "Передаточное отношение").startswith("Передаточное отношение: 4:1")
    assert line("nsk-fx15", "Передаточное отношение").startswith("Передаточное отношение: 4:1")
    assert line("nsk-fx75", "Передаточное отношение").startswith("Передаточное отношение: 16:1")
    assert line("nsk-fx75", "Максимальная скорость") == "Максимальная скорость: 1 250 об/мин"
    assert line("nsk-sga-e2s", "Максимальная скорость") == "Максимальная скорость: 80 000 об/мин"
    assert line("nsk-ti-max-x-sg65", "Подсветка") == "Подсветка: нет"
    assert line("nsk-ti-max-x-sg20l", "Охлаждение") .startswith("Охлаждение: внешнее и внутреннее (Kirschner–Meyer)")
    assert line("nsk-ti-max-z900kl", "Мощность") == "Мощность: 24 Вт" and line("nsk-ti-max-z900l", "Мощность") == "Мощность: 26 Вт"
    assert cards["nsk-dynaled-m600lg-m4"]["price"] == 32543.86  # копейки — как у продавца
    assert not {"nsk-ti-max-x600", "nsk-ex-nac-e16r"} & set(cards)  # нет данных NSK
    # S-Max: 23 и 26 Вт в российском каталоге — цифры новых M800 и M900, а не M500 и M600
    assert line("nsk-s-max-m600l", "Скорость вращения") == "Скорость вращения: 360 000–430 000 об/мин"
    assert line("nsk-s-max-m600l", "Мощность") == "Мощность: 20 Вт" and line("nsk-s-max-m500kl", "Мощность") == "Мощность: 16 Вт"
    assert not any(x.startswith("Мощность") for x in cards["nsk-s-max-m600sl"]["characteristics"]["Рабочие параметры"])
    assert "не входит" in line("nsk-m40-xs", "Шланг")
    # приборы: ошибки продавца → данные NSK
    assert line("nsk-surgic-pro2", "Микромотор") == "Микромотор: SGL80M с подсветкой"  # у продавца — SGL70M от Surgic Pro
    assert line("nsk-surgic-pro2", "Размеры") == "Размеры: 245 × 235 × 90 мм"
    assert line("nsk-surgic-pro2", "Питание") == "Питание: 100–240 В, 50/60 Гц"
    assert line("nsk-surgic-pro", "Размеры") == "Размеры: 265 × 220 × 100 мм"  # 268 — у Surgic Pro+
    assert line("nsk-variosurg3", "Подача жидкости") == "Подача жидкости: SURG — 17–95 мл/мин; ENDO и PERIO — 3–55 мл/мин"
    assert "Педаль: нет" in line("nsk-variosurg3-bez-pedali", "Педаль")
    assert "nsk-nbx" not in cards  # артикула продавца нет в документах NSK — не берём, решение владельца
    assert line("nsk-surgic-pro-plus", "Гарантия") == "Гарантия: 24 месяца"  # срок — на фото у продавца
    assert all("5 × 15 г" in line(s, "Порошок в комплекте") for s in cards if s.startswith("nsk-prophy-mate-neo"))
    assert "не входят" in line("nsk-osseo-100", "Штифты MulTipeg") and "не входит" in line("nsk-nlx-plus", "Кабель")
    # уточнения по инструкциям NSK
    assert line("nsk-ti-max-x450-m4", "Мощность") == "Мощность: 18 Вт" and line("nsk-ti-max-x450l", "Мощность") == "Мощность: 21 Вт"
    assert "18 Вт" in cards["nsk-ti-max-x450-m4"]["description"]
    everything = json.dumps(data["products"], ensure_ascii=False)
    for wrong in ("Комплект поставки", "Охлаждение: нет", "без охлаждения", "10–75", "100 г\"", "кабель и подставка Link"):
        assert wrong not in everything, wrong
    for slug, card in cards.items():  # у Ti-Max X покрытие в разных каталогах названо по-разному — без названия
        model = card["name"].split(" NSK ")[-1]
        if model.startswith("Ti-Max X") and not model.startswith(("Ti-Max X450", "Ti-Max X-DSG")):
            assert line(slug, "Корпус") == "Корпус: титановый, с защитным покрытием" and "DURA" not in json.dumps(card), slug
    assert all("FX Spray Nozzle" in line(s, "Охлаждение") for s in ("nsk-fx15", "nsk-fx23", "nsk-fx25"))
    assert all(line(s, "Программы") == "Программы: 8 систем имплантов, по 8 программ в каждой"
               for s in ("nsk-surgic-pro", "nsk-surgic-pro-plus", "nsk-surgic-pro2", "nsk-surgic-pro2-osseo-100-plus"))
    for slug in ("nsk-surgic-pro2", "nsk-surgic-pro2-osseo-100-plus", "nsk-variosurg3", "nsk-variosurg3-bez-pedali"):
        assert "Link Module" in json.dumps(cards[slug]), slug  # Surgic Pro2 и VarioSurg3 — одна педаль через модуль
    assert line("nsk-variosurg3", "Размеры") == "Размеры: 265 × 220 × 103 мм"
    # Osseo не автоклавируют; Prophy-Mate neo — порошок NSK и не на мягкие ткани; к SGS и SGA — длинные хирургические боры
    features = lambda s: " ".join(cards[s]["characteristics"]["Конструкция и особенности"])
    assert all("не автоклавируется" in features(s) for s in cards if "osseo" in s)
    assert all("Только порошок NSK" in features(s) for s in cards if s.startswith("nsk-prophy-mate-neo"))
    assert all("около 70 мм" in line(s, "Инструмент") for s in ("nsk-sgs-es", "nsk-sgs-e2s", "nsk-sga-e2s"))
    assert line("nsk-osseo-100", "Вес") == line("nsk-osseo-100-plus", "Вес") == "Вес: 78 г"
    assert "AAA Ni-MH" in line("nsk-isd900", "Питание")
    articles = [x for c in cards.values() if c["slug"] != "nsk-surgic-pro2-osseo-100-plus"
                for x in c["characteristics"]["Основное"] if x.startswith("Артикул NSK: ")]
    assert len(articles) == len(set(articles)) == 94  # артикул есть у каждой позиции и не повторяется
    assert line("nsk-ti-max-x450-m4", "Артикул NSK") == "Артикул NSK: P1092"
    assert line("nsk-varios-170-lux", "Артикул NSK") == "Артикул NSK: Y1002114"
    assert "Насадки G4, G6, G8" in cards["nsk-varios-170-lux"]["characteristics"]["Стандартная комплектация производителя"]


def test_migration_pico_card_without_builtin_camera():
    """У OPMI Pico встроенной камеры нет: строка «Встроенная камера: 4K — опция» уходит, фотоадаптер остаётся."""
    from importlib import import_module

    from django.apps import apps

    pico = Product.objects.create(
        name="Carl Zeiss OPMI Pico dent Start Up", slug="carl-zeiss-opmi-pico-dent-start-up",
        brand=Brand.objects.create(name="Carl Zeiss"), category=Category.objects.create(name="Микроскопы"),
        price=Decimal("1000"), currency="EUR",
        characteristics={"Конструкция и аксессуары": ["Вариообъектив: 200–300 мм — опция", "Встроенная камера: 4K — опция",
                                                      "Фотоадаптер для внешней камеры — опция"]})
    import_module("apps.catalog.migrations.0021_pico_no_camera").fix_card(apps, None)
    pico.refresh_from_db()
    assert pico.characteristics["Конструкция и аксессуары"] == ["Вариообъектив: 200–300 мм — опция",
                                                                 "Фотоадаптер для внешней камеры — опция"]


def test_migration_intego_four_cards_keeps_price_and_ids():
    """Две прежние карточки Intego — четыре: прежняя становится TS (тот же id и цена), CS — копия с фото CS и педалью."""
    from importlib import import_module

    from django.apps import apps

    from .models import ProductImage

    brand, unit_cat = Brand.objects.create(name="Dentsply Sirona"), Category.objects.create(name="Установки")
    old = {}
    for slug, price in (("sirona-intego-vlazhnaya-aspiraciya", "1205400"), ("sirona-intego-suhaya-aspiraciya", "1342600")):
        old[slug] = Product.objects.create(name=slug, slug=slug, brand=brand, category=unit_cat, price=Decimal(price),
                                           currency="RUB", priority=5, is_top=True)
        for n in (1, 2, 3):  # как ставил импорт: 1 — CS, 2 — TS, 3 — педаль
            ProductImage.objects.bulk_create([ProductImage(product=old[slug], sort_order=n, is_primary=n == 1,
                                                           image=f"products/sirona-intego-vlazhnaya-aspiraciya-{n}_ab.webp")])
    migration = import_module("apps.catalog.migrations.0022_intego_four_cards")
    migration.split_intego(apps, None)
    migration.split_intego(apps, None)  # повторный запуск ничего не меняет

    units = {p.slug: p for p in Product.objects.filter(brand=brand)}
    assert sorted(units) == ["sirona-intego-cs-suhaya-aspiraciya", "sirona-intego-cs-vlazhnaya-aspiraciya",
                             "sirona-intego-ts-suhaya-aspiraciya", "sirona-intego-ts-vlazhnaya-aspiraciya"]
    assert units["sirona-intego-ts-vlazhnaya-aspiraciya"].pk == old["sirona-intego-vlazhnaya-aspiraciya"].pk
    assert units["sirona-intego-ts-suhaya-aspiraciya"].pk == old["sirona-intego-suhaya-aspiraciya"].pk
    for slug, unit in units.items():
        dry = "suhaya" in slug
        assert unit.price == Decimal("1342600" if dry else "1205400") and unit.priority == 5 and unit.is_top
        feed = "TS" if "-ts-" in slug else "CS"
        assert f"Intego {feed} с {'нижней' if feed == 'TS' else 'верхней'} подачей и {'сухой' if dry else 'влажной'}" \
               f" аспирацией" in unit.name
        assert unit.characteristics["Модуль врача"][0].startswith(f"Подача инструментов: {'нижняя' if feed == 'TS' else 'верхняя'} ({feed})")
        assert ("Большой поддон на поворотном держателе" in unit.characteristics["Модуль врача"]) == (feed == "CS")
        photos = [(image.image.name.rsplit("-", 1)[-1], image.is_primary) for image in unit.images.order_by("sort_order")]
        assert photos == [(f"{'2' if feed == 'TS' else '1'}_ab.webp", True), ("3_ab.webp", False)]
