"""Варианты установки GREEN DENT: подача и обивка с доплатой (галочка «Установка GREEN DENT» у товара).

Строки товара «Варианты установки» (ProductOption): name — что выбирают («Подача», «Обивка»), value — вариант
(«верхняя подача»), price_delta — доплата. Первый вариант в каждой группе — базовый, без доплаты: цена карточки —
за базовые варианты. В корзине, заказе, КП и счёте из каждой группы ровно один вариант; чего не выбрали или выбрали
чужое — берётся базовый, так что ошибка в выборе не останавливает покупку и не меняет цену в большую сторону.

Без галочки варианты товара не показываются и в корзину не попадают: товар работает как раньше.
Файл одинаковый в catalog/apps/catalog/variants.py и api/app/ai/variants.py (сервисы отдельные) — совпадение
проверяет тест.
"""


def _norm(text) -> str:
    return " ".join(str(text).lower().replace("ё", "е").split())


def groups(options) -> dict[str, list]:
    """Строки по группам в порядке строк: {«Подача»: [нижняя, верхняя], «Обивка»: [...]}."""
    result: dict[str, list] = {}
    for option in options:
        result.setdefault(option.name, []).append(option)
    return result


def pick(options, wanted=None) -> list:
    """По одному варианту из каждой группы. wanted — id строк (из корзины и формы) или {группа: вариант}."""
    ids, texts = set(), {}
    if isinstance(wanted, dict):
        texts = {_norm(k): _norm(v) for k, v in wanted.items() if isinstance(k, str) and isinstance(v, str)}
    elif isinstance(wanted, (list, tuple)):
        ids = {int(i) for i in wanted if str(i).isdigit()}
    chosen = []
    for name, rows in groups(options).items():
        hit = next((o for o in rows if o.id in ids), None)
        hit = hit or next((o for o in rows if _norm(o.value) == texts.get(_norm(name))), None)
        chosen.append(hit or rows[0])
    return chosen


def is_base(options, chosen) -> bool:
    return {o.id for o in chosen} == {o.id for o in pick(options)}


def key(chosen) -> str:
    """Метка строки корзины: одна строка на товар и набор вариантов."""
    return ",".join(str(o.id) for o in chosen)


def label(chosen) -> str:
    return ", ".join(o.value for o in chosen)


def with_variant(name: str, chosen) -> str:
    """Название строки корзины, заказа, КП и счёта."""
    return f"{name} ({label(chosen)})" if chosen else name
