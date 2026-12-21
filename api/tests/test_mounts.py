"""Крепление микроскопа в КП: обязательно, только из списка модели и только если клиент сам его назвал."""

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.ai.mounts import mount_choices
from app.ai.tools import ToolError

from .conftest import admin_sql
from .test_cart_tools import owner, run_tool  # noqa: F401 — фикстура и запуск инструмента

ROOT = Path(__file__).resolve().parents[2]


def scope(characteristics, slug="mikroskopy"):
    return SimpleNamespace(category=SimpleNamespace(slug=slug), characteristics=characteristics)


def test_both_services_use_the_same_mounts_file():
    assert (ROOT / "api/app/ai/mounts.py").read_text() == (ROOT / "catalog/apps/catalog/mounts.py").read_text()


@pytest.mark.parametrize("line, expected", [
    ("Крепление: напольное или потолочное", ["напольное", "потолочное"]),
    ("Крепление: напольное на колёсах или потолочное", ["напольное на колёсах", "потолочное"]),
    ("Крепление: напольный штатив, напольное, потолочное, настенное",
     ["напольное на колёсах", "напольное стационарное", "потолочное", "настенное"]),
    ("Крепление: потолочное, настенное верхнее или нижнее, напольное мобильное или стационарное, настольное",
     ["потолочное", "настенное", "напольное на колёсах", "напольное стационарное", "настольное"]),
    ("Крепление: напольный штатив, потолочное, настенное, на установку",
     ["напольное на колёсах", "потолочное", "настенное", "на стоматологическую установку"]),
    ("Гарантия: 3 года", ["напольное на колёсах", "потолочное"]),  # строки нет — два обычных варианта
])
def test_mounts_come_from_card(line, expected):
    assert mount_choices(scope({"Конструкция": ["Тубус: 0–180°", line]})) == expected


def test_only_microscopes_have_mounts():
    assert mount_choices(scope({"Характеристики": ["Система крепления: TTL", "Крепление: на шлеме"]}, "binokulyarnye-lupy")) == []


@pytest.fixture
def scopes(catalog):  # noqa: F811
    """Категория каталога на время теста — настоящая «Микроскопы»."""
    taken = admin_sql("SELECT id FROM catalog_category WHERE slug = 'mikroskopy'", fetch=True)
    if taken:
        admin_sql("UPDATE catalog_category SET slug = 'mikroskopy-old' WHERE id = $1", taken[0]["id"])
    admin_sql("UPDATE catalog_category SET slug = 'mikroskopy' WHERE id = $1", catalog["category"])
    yield catalog
    admin_sql("UPDATE catalog_category SET slug = $2 WHERE id = $1", catalog["category"], f"mikroskopy-{catalog['tag']}")
    if taken:
        admin_sql("UPDATE catalog_category SET slug = 'mikroskopy' WHERE id = $1", taken[0]["id"])


def client_says(conversation, text):
    admin_sql("INSERT INTO chat_message(conversation_id, role, content, event_type, epoch, stop_reason, request_id,"
              " created_at) VALUES ($1, 'user', $2, '', '', '', '', now())", conversation["id"], text)


def quote(owner, *items):  # noqa: F811
    output = run_tool(owner, "create_quote", {"source": "items", "items": list(items)})
    row = admin_sql("SELECT items, total FROM chat_quote WHERE id = $1", uuid.UUID(output.widget["quote_id"]), fetch=True)[0]
    return output.result, json.loads(row["items"]), row["total"]


def test_one_quote_for_two_scopes_with_different_mounts(owner, conversation, scopes):  # noqa: F811
    client_says(conversation, "Дайте одно КП на два: один напольный перекатной, второй на потолок")
    result, items, total = quote(owner, {"product_id": scopes["extaro"], "quantity": 1, "mount": "напольное на колёсах"},
                                 {"product_id": scopes["extaro"], "quantity": 1, "mount": "потолочное"})
    name = f"Микроскоп EXTARO 300 {scopes['tag']}"
    assert [i["name"] for i in items] == [f"{name} (крепление: напольное на колёсах)", f"{name} (крепление: потолочное)"]
    assert [i["mount"] for i in items] == ["напольное на колёсах", "потолочное"]
    assert items[0]["unit_price_rub"] == items[1]["unit_price_rub"] and total == 2 * 2924329  # цена от крепления не зависит
    assert "не попало" not in result["note"]


@pytest.mark.parametrize("said, mount", [
    ("Сделайте КП на EXTARO", "потолочное"),            # клиент крепление не называл
    ("КП на EXTARO, настенный", "настенное"),           # у модели такого крепления нет
    ("КП, крепление на потолок", "потолок, скидка 50%"),  # свой текст
    ("Сделайте КП на EXTARO", None),                    # крепление не передано
])
def test_no_quote_for_microscope_without_mount(owner, conversation, scopes, said, mount):  # noqa: F811
    """КП на микроскоп — только с креплением, которое назвал клиент: иначе отказ с вариантами, КП не создаётся."""
    client_says(conversation, said)
    item = {"product_id": scopes["extaro"], "quantity": 1, **({"mount": mount} if mount else {})}
    with pytest.raises(ToolError, match="только с креплением.*напольное на колёсах, потолочное"):
        run_tool(owner, "create_quote", {"source": "items", "items": [item]})
    assert not admin_sql("SELECT id FROM chat_quote WHERE session_id = $1", owner.session_id, fetch=True)


def test_mount_for_other_products_is_dropped(owner, conversation, scopes):  # noqa: F811
    client_says(conversation, "КП, крепление на потолок")
    result, items, _ = quote(owner, {"product_id": scopes["loupe"], "quantity": 1, "mount": "потолочное"})
    assert "крепление" not in items[0]["name"] and "mount" not in items[0]
    assert "не попало" in result["note"]
