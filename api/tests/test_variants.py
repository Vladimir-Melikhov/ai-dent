"""Установки GREEN DENT глазами агента: обивка с доплатой — только та, что клиент назвал сам."""

import json
import uuid
from pathlib import Path

import pytest

from .conftest import admin_sql
from .test_cart_tools import cart_rows, owner, run_tool  # noqa: F401 — фикстура и запуск инструмента
from .test_mounts import client_says

ROOT = Path(__file__).resolve().parents[2]


def test_both_services_use_the_same_variants_file():
    assert (ROOT / "api/app/ai/variants.py").read_text() == (ROOT / "catalog/apps/catalog/variants.py").read_text()


@pytest.fixture
def unit(catalog):
    """EXTARO на время теста — установка с галочкой: бесшовная обивка (база) и мягкая +38 020 ₽."""
    product = catalog["extaro"]
    admin_sql("UPDATE catalog_product SET unit_variants = true WHERE id = $1", product)
    base, soft = (admin_sql("INSERT INTO catalog_productoption(product_id, name, value, price_delta, sort_order)"
                            " VALUES ($1, 'Обивка', $2, $3, $4) RETURNING id", product, value, delta, order,
                            fetch=True)[0]["id"]
                  for value, delta, order in (("бесшовная обивка", 0, 1), ("мягкая обивка", 38020, 2)))
    yield {"product": product, "base": base, "soft": soft, "name": f"Микроскоп EXTARO 300 {catalog['tag']}"}
    admin_sql("DELETE FROM orders_cartitem WHERE product_id = $1", product)
    admin_sql("DELETE FROM catalog_productoption WHERE product_id = $1", product)


def test_product_brief_lists_variants(owner, unit):  # noqa: F811
    data = run_tool(owner, "get_product", {"product_id": unit["product"]}).result
    group = data["variants"]["groups"][0]
    assert group["name"] == "Обивка" and [o["surcharge_rub"] for o in group["options"]] == [0.0, 38020.0]
    assert "option_ids" in data["variants"]["note"]


def test_cart_lines_per_upholstery(owner, conversation, unit):  # noqa: F811
    client_says(conversation, "Положите две с мягкой обивкой и одну обычную")
    run_tool(owner, "cart_set_item", {"product_id": unit["product"], "quantity": 1})
    result = run_tool(owner, "cart_set_item",
                      {"product_id": unit["product"], "quantity": 2, "option_ids": [unit["soft"]]}).result
    lines = {i["name"]: i for i in result["items"]}
    soft = lines[f"{unit['name']} (мягкая обивка)"]
    assert soft["quantity"] == 2 and soft["unit_price_rub"] == 2924329.0 + 38020.0
    assert soft["option_ids"] == [unit["soft"]] and lines[f"{unit['name']} (бесшовная обивка)"]["quantity"] == 1
    assert "не попал" not in result.get("note", "")

    quote = run_tool(owner, "create_quote", {"source": "cart"})
    items = json.loads(admin_sql("SELECT items FROM chat_quote WHERE id = $1",
                                 uuid.UUID(quote.widget["quote_id"]), fetch=True)[0]["items"])
    by_name = {i["name"]: i for i in items}
    assert by_name[f"{unit['name']} (мягкая обивка)"]["unit_price_rub"] == "2962349.00"
    assert by_name[f"{unit['name']} (мягкая обивка)"]["options"][0]["id"] == unit["soft"]

    run_tool(owner, "cart_set_item", {"product_id": unit["product"], "quantity": 0})
    assert cart_rows(conversation) == []


def test_upholstery_client_did_not_name_is_dropped(owner, conversation, unit):  # noqa: F811
    client_says(conversation, "Добавьте установку в корзину")
    result = run_tool(owner, "cart_set_item",
                      {"product_id": unit["product"], "quantity": 1, "option_ids": [unit["soft"]]}).result
    assert [i["name"] for i in result["items"]] == [f"{unit['name']} (бесшовная обивка)"]
    assert "не попал" in result["note"]

    output = run_tool(owner, "create_quote", {"source": "items", "items": [
        {"product_id": unit["product"], "quantity": 1, "option_ids": [unit["soft"]]}]})
    items = json.loads(admin_sql("SELECT items FROM chat_quote WHERE id = $1",
                                 uuid.UUID(output.widget["quote_id"]), fetch=True)[0]["items"])
    assert items[0]["name"] == f"{unit['name']} (бесшовная обивка)" and items[0]["unit_price_rub"] == "2924329.00"
    assert "не попал" in output.result["note"]


def test_option_ids_ignored_for_ordinary_product(owner, conversation, catalog, unit):  # noqa: F811
    client_says(conversation, "Лупу, мягкая обивка")
    result = run_tool(owner, "cart_set_item",
                      {"product_id": catalog["loupe"], "quantity": 1, "option_ids": [unit["soft"]]}).result
    assert result["items"][0]["name"] == f"Лупа Zumax SLF {catalog['tag']}" and "option_ids" not in result["items"][0]
    assert cart_rows(conversation)[0]["options"] == "{}"


def slug_of(product_id):
    return admin_sql("SELECT slug FROM catalog_product WHERE id = $1", product_id, fetch=True)[0]["slug"]


def test_product_page_gets_variants_only_with_checkbox(client, catalog, unit):
    """Карточка установки: группы и доплаты в рублях, первый вариант — базовый; без галочки — пусто."""
    data = client.get(f"/api/catalog/products/{slug_of(unit['product'])}").json()
    assert data["variants"] == [{"name": "Обивка", "options": [
        {"id": unit["base"], "value": "бесшовная обивка", "price_delta_rub": "0.00"},
        {"id": unit["soft"], "value": "мягкая обивка", "price_delta_rub": "38020.00"}]}]
    assert client.get(f"/api/catalog/products/{slug_of(catalog['loupe'])}").json()["variants"] == []

    admin_sql("UPDATE catalog_product SET unit_variants = false WHERE id = $1", unit["product"])
    assert client.get(f"/api/catalog/products/{slug_of(unit['product'])}").json()["variants"] == []


def test_quote_items_with_named_upholstery_and_mount(owner, conversation, unit):  # noqa: F811
    """Две позиции одной модели с разной обивкой в одном КП: у каждой своя цена, итог — их сумма."""
    client_says(conversation, "КП на две: одну с мягкой обивкой, вторую бесшовную")
    output = run_tool(owner, "create_quote", {"source": "items", "items": [
        {"product_id": unit["product"], "quantity": 1, "option_ids": [unit["soft"]]},
        {"product_id": unit["product"], "quantity": 1, "option_ids": [unit["base"]]}]})
    row = admin_sql("SELECT items, total FROM chat_quote WHERE id = $1", uuid.UUID(output.widget["quote_id"]),
                    fetch=True)[0]
    items = json.loads(row["items"])
    assert [i["name"] for i in items] == [f"{unit['name']} (мягкая обивка)", f"{unit['name']} (бесшовная обивка)"]
    assert row["total"] == 2924329 * 2 + 38020 and "не попал" not in output.result["note"]


def test_quote_with_foreign_option_ids_falls_back_to_base(owner, conversation, catalog, unit):  # noqa: F811
    """id чужой опции (другого товара) — не ошибка: позиция идёт с базовой обивкой по цене карточки."""
    client_says(conversation, "КП, мягкая обивка")
    other = admin_sql("INSERT INTO catalog_productoption(product_id, name, value, price_delta)"
                      " VALUES ($1, 'Обивка', 'мягкая обивка', 1) RETURNING id", catalog["pico"], fetch=True)[0]["id"]
    try:
        output = run_tool(owner, "create_quote", {"source": "items", "items": [
            {"product_id": unit["product"], "quantity": 1, "option_ids": [other]}]})
        items = json.loads(admin_sql("SELECT items FROM chat_quote WHERE id = $1",
                                     uuid.UUID(output.widget["quote_id"]), fetch=True)[0]["items"])
        assert items[0]["name"] == f"{unit['name']} (бесшовная обивка)" and items[0]["unit_price_rub"] == "2924329.00"
    finally:
        admin_sql("DELETE FROM catalog_productoption WHERE id = $1", other)


def test_cart_set_zero_with_option_ids_removes_only_that_line(owner, conversation, unit):  # noqa: F811
    client_says(conversation, "Одну мягкую и одну бесшовную")
    run_tool(owner, "cart_set_item", {"product_id": unit["product"], "quantity": 1})
    run_tool(owner, "cart_set_item", {"product_id": unit["product"], "quantity": 1, "option_ids": [unit["soft"]]})
    result = run_tool(owner, "cart_set_item",
                      {"product_id": unit["product"], "quantity": 0, "option_ids": [unit["soft"]]}).result
    assert [i["name"] for i in result["items"]] == [f"{unit['name']} (бесшовная обивка)"]


def test_tool_schemas_offer_option_ids():
    from app.ai.tools import registry

    tools = registry()
    assert "option_ids" in tools["cart_set_item"].schema["properties"]
    assert "option_ids" in tools["create_quote"].schema["properties"]["items"]["items"]["properties"]
