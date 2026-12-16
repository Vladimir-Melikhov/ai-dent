"""Крепление микроскопа в КП, заказе и счёте.

Варианты — из строки «Крепление: …» карточки; строки нет — напольное на колёсах и потолочное. Только у микроскопов:
у остальных товаров выбора нет. Цена от крепления не зависит. Всё, чего нет в списке, отбрасывается: документ выходит
без крепления, его уточняет менеджер.

Файл одинаковый в catalog/apps/catalog/mounts.py и api/app/ai/mounts.py (сервисы отдельные) — совпадение проверяет тест.
"""
import re

MICROSCOPES = "mikroskopy"  # адрес категории «Микроскопы»
WHEELS, FIXED, FLOOR = "напольное на колёсах", "напольное стационарное", "напольное"
CEILING, WALL, TABLE, UNIT = "потолочное", "настенное", "настольное", "на стоматологическую установку"
MOUNTS = [WHEELS, FIXED, FLOOR, CEILING, WALL, TABLE, UNIT]
DEFAULT = [WHEELS, CEILING]


def _card_lines(value, key=""):
    """Строки карточки: {группа: [строки]}, {название: значение} и вложенные списки."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _card_lines(v, str(k))
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _card_lines(v)
    elif value:
        yield f"{key}: {value}" if key else str(value)


def _parse(text: str) -> list[str]:
    parts = re.split(r",|;|/|\bили\b", text.lower().replace("ё", "е"))
    on_wheels = [bool(re.search(r"мобильн|колес|штатив|перекат", p)) for p in parts]
    found = []
    for part, wheels in zip(parts, on_wheels):
        if wheels:
            mount = WHEELS
        elif "стационар" in part:
            mount = FIXED
        elif "напольн" in part:
            mount = FIXED if any(on_wheels) else FLOOR  # «напольный штатив, напольное» — мобильный и стационарный
        else:
            mount = next((m for stem, m in (("потолочн", CEILING), ("настенн", WALL), ("настольн", TABLE),
                                            ("установк", UNIT)) if stem in part), "")
        if mount and mount not in found:
            found.append(mount)
    return found


def mount_choices(product) -> list[str]:
    """Какие крепления можно указать у товара; не микроскоп — пустой список."""
    if product.category.slug != MICROSCOPES:
        return []
    for line in _card_lines(product.characteristics):
        name, _, value = line.partition(":")
        if name.strip().lower() == "крепление" and (found := _parse(value)):
            return found
    return list(DEFAULT)


def clean_mount(product, mount) -> str:
    """Крепление, если оно есть у этого товара, иначе пусто."""
    return mount if isinstance(mount, str) and mount in mount_choices(product) else ""


def with_mount(name: str, mount: str) -> str:
    """Название строки КП, заказа и счёта."""
    return f"{name} (крепление: {mount})" if mount else name
