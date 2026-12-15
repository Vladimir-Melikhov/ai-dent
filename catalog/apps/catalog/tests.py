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


def test_import_sorts_optics_into_subcategories(lercher_reference):
    """Лупы, осветители и микроскопы — в подкатегориях «Оптики», товар с прода переносится из раздела move."""
    optics = lercher_reference.category
    out = io.StringIO()
    call_command("import_products", stdout=out)
    assert "перенесён: Бинокулярная лупа TTL XC-View 2.8 — из «Оптика» в «Оптика / Бинокулярные лупы»" in out.getvalue()
    assert "пропущен (нет на сайте): carl-zeiss-extaro-300-essential" in out.getvalue()
    children = list(optics.children.order_by("sort_order").values_list("name", "slug"))
    assert children == [("Бинокулярные лупы", "binokulyarnye-lupy"), ("Осветители", "osvetiteli"),
                        ("Микроскопы", "mikroskopy")]
    counts = {c.name: c.products.count() for c in optics.children.all()}
    assert counts == {"Бинокулярные лупы": 15, "Осветители": 4, "Микроскопы": 3}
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
    assert "Было бы: создан — 47, обновлён — 0, перенесён — 1" in out.getvalue()

    call_command("import_products", SECOND_FILE, "--only", "alltion-am-5000vfr-fora", "--only",
                 "sirona-intego-vlazhnaya-aspiraciya", "--only", "intraoralnyy-skaner-shining-3d-aoralscan-3",
                 stdout=io.StringIO())
    scope = Product.objects.get(slug="alltion-am-5000vfr-fora")
    assert (scope.category.name, scope.category.parent) == ("Микроскопы", lercher_reference.category)
    assert scope.brand.country == "Китай" and scope.price_rub == Decimal("1518000") and not scope.is_loupe
    unit = Product.objects.get(slug="sirona-intego-vlazhnaya-aspiraciya")
    assert unit.category.name == "Установки" and unit.category.parent is None
    assert unit.price_rub == Decimal("1205400") and unit.brand.name == "Dentsply Sirona"
    assert list(unit.characteristics) == ["Модуль врача", "Модуль ассистента", "Гарантия и комплектация",
                                          "Конструкция и аксессуары"]
    scanner = Product.objects.get(slug="intraoralnyy-skaner-shining-3d-aoralscan-3")
    assert (scanner.category.name, scanner.category.parent.name) == ("Сканеры", "Цифровое оборудование")
    assert scanner.stock_qty == 0 and not scanner.in_stock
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
    call_command("import_products", OPTIKA_FILE, SECOND_FILE, "--update", stdout=io.StringIO())
    for name in (OPTIKA_FILE, SECOND_FILE):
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
    for name in (OPTIKA_FILE, SECOND_FILE):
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
