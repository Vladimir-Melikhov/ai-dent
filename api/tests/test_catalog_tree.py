"""Подкатегории: товары из «Оптика / Микроскопы» и «Оптика / Бинокулярные лупы» находятся и по «Оптике»."""

import pytest

from .conftest import admin_sql
from .test_tools import names, run_tool


@pytest.fixture
def optics(catalog):
    """«Оптика» сверху, микроскопы и лупы из фикстуры catalog — её подкатегории."""
    tag = catalog["tag"]
    parent = admin_sql("INSERT INTO catalog_category(name, slug, sort_order) VALUES ($1, $2, 0) RETURNING id",
                       f"Оптика {tag}", f"optika-{tag}", fetch=True)[0]["id"]
    loupes = admin_sql("SELECT category_id FROM catalog_product WHERE id = $1", catalog["loupe"], fetch=True)[0]["category_id"]
    # Лупы — первыми, как в админке: порядок подкатегорий задаёт sort_order, а не название
    admin_sql("UPDATE catalog_category SET parent_id = $1, sort_order = 1 WHERE id = $2", parent, loupes)
    admin_sql("UPDATE catalog_category SET parent_id = $1, sort_order = 2 WHERE id = $2", parent, catalog["category"])
    yield {"id": parent, "slug": f"optika-{tag}", "loupes": loupes}
    admin_sql("UPDATE catalog_category SET parent_id = NULL WHERE parent_id = $1", parent)
    admin_sql("DELETE FROM catalog_category WHERE id = $1", parent)


def test_products_of_parent_category_include_subcategories(client, catalog, optics):
    response = client.get("/api/catalog/products", params={"category": optics["slug"], "page_size": 50})
    assert response.status_code == 200
    found = {item["id"] for item in response.json()["items"]}
    assert found == {catalog["extaro"], catalog["pico"], catalog["loupe"], catalog["usd"]}  # снятый не виден
    assert response.json()["total"] == 4

    only_loupes = client.get("/api/catalog/products", params={"category": f"lupy-{catalog['tag']}"}).json()
    assert [item["id"] for item in only_loupes["items"]] == [catalog["loupe"]]


def test_categories_list_is_a_tree(client, catalog, optics):
    tag = catalog["tag"]
    categories = client.get("/api/catalog/categories").json()
    ours = [c for c in categories if c["slug"].endswith(tag)]
    assert [(c["slug"], c["parent_id"]) for c in ours] == [
        (f"optika-{tag}", None),
        (f"lupy-{tag}", optics["id"]),
        (f"mikroskopy-{tag}", optics["id"]),
    ]
    # Подкатегории идут сразу за своей категорией, а не по алфавиту среди всех
    position = [c["slug"] for c in categories].index(f"optika-{tag}")
    assert [c["slug"] for c in categories[position:position + 3]] == [c["slug"] for c in ours]


def test_chat_search_and_overview_see_subcategories(catalog, optics):
    tag = catalog["tag"]
    found = run_tool("search_products", {"category": f"Оптика {tag}", "limit": 10}).result
    assert set(names(found)) == {"Микроскоп EXTARO 300", "Микроскоп OPMI Pico", "Лупа Zumax SLF",
                                 "Микроскоп импортный"}
    by_slug = run_tool("search_products", {"category": optics["slug"], "query": "лупа", "limit": 10}).result
    assert names(by_slug) == ["Лупа Zumax SLF"]

    overview = run_tool("catalog_overview", {}).result
    rows = {c["slug"]: c for c in overview["categories"] if c["slug"].endswith(tag)}
    assert rows[optics["slug"]]["products"] == 4  # сама «Оптика» пустая, но в подкатегориях — 4 товара
    assert rows[optics["slug"]]["price_rub_from"] == 48500.0 and rows[optics["slug"]]["price_rub_to"] == 2924329.0
    assert rows[f"mikroskopy-{tag}"]["products"] == 3 and rows[f"mikroskopy-{tag}"]["parent"] == f"Оптика {tag}"


def test_default_order_follows_catalog_tree_and_top_badge_is_only_a_flag(client, catalog, optics):
    """По умолчанию — разделами, как в каталоге: лупы (sort_order 1) раньше микроскопов (2), хотя у EXTARO приоритет 10;
    внутри раздела — приоритет. Значок «Топ продаж» — только галочка is_top, приоритет его не даёт."""
    def items():
        return client.get("/api/catalog/products", params={"category": optics["slug"], "page_size": 50}).json()["items"]

    ids = [item["id"] for item in items()]
    assert ids[:2] == [catalog["loupe"], catalog["extaro"]]
    assert not any(item["is_top"] for item in items())

    admin_sql("UPDATE catalog_product SET is_top = true WHERE id = $1", catalog["pico"])
    try:
        top = {item["id"]: item["is_top"] for item in items()}
        assert top[catalog["pico"]] is True and top[catalog["extaro"]] is False
    finally:
        admin_sql("UPDATE catalog_product SET is_top = false WHERE id = $1", catalog["pico"])


def test_brands_list_follows_category(client, catalog, optics):
    """В фильтре каталога — только бренды с товарами на сайте; с категорией — только те, что в ней есть."""
    tag = catalog["tag"]
    loupe_brand = admin_sql("INSERT INTO catalog_brand(name, slug, country) VALUES ($1, $2, 'Китай') RETURNING id",
                            f"Lupa {tag}", f"lupa-brand-{tag}", fetch=True)[0]["id"]
    empty_brand = admin_sql("INSERT INTO catalog_brand(name, slug, country) VALUES ($1, $2, 'Китай') RETURNING id",
                            f"Pusto {tag}", f"pusto-{tag}", fetch=True)[0]["id"]
    admin_sql("INSERT INTO catalog_product(name, slug, brand_id, category_id, price, currency, price_rub, stock_qty,"
              " description, characteristics, priority, is_active, created_at, updated_at)"
              " VALUES ($1, $2, $3, $4, 100, 'RUB', 100, 1, '', '{}'::jsonb, 0, $5, now(), now())",
              f"Лупа другая {tag}", f"p-l-{tag}", loupe_brand, optics["loupes"], True)
    admin_sql("INSERT INTO catalog_product(name, slug, brand_id, category_id, price, currency, price_rub, stock_qty,"
              " description, characteristics, priority, is_active, created_at, updated_at)"
              " VALUES ($1, $2, $3, $4, 100, 'RUB', 100, 1, '', '{}'::jsonb, 0, $5, now(), now())",
              f"Снятая {tag}", f"p-e-{tag}", empty_brand, optics["loupes"], False)
    try:
        def ours(**params):
            return {b["slug"] for b in client.get("/api/catalog/brands", params=params).json() if b["slug"].endswith(tag)}

        assert ours() == {f"zeiss-{tag}", f"lupa-brand-{tag}"}  # бренд только со снятым товаром не виден
        assert ours(category=f"mikroskopy-{tag}") == {f"zeiss-{tag}"}
        assert ours(category=f"lupy-{tag}") == {f"zeiss-{tag}", f"lupa-brand-{tag}"}
        assert ours(category=optics["slug"]) == {f"zeiss-{tag}", f"lupa-brand-{tag}"}  # с подкатегориями
    finally:
        admin_sql("DELETE FROM catalog_product WHERE brand_id = ANY($1::bigint[])", [loupe_brand, empty_brand])
        admin_sql("DELETE FROM catalog_brand WHERE id = ANY($1::bigint[])", [loupe_brand, empty_brand])
