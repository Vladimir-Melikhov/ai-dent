"""База знаний: крепление микроскопа в КП, заказе и счёте (решение владельца).

В КП теперь можно указать крепление, если клиент сам его назвал, а в форме заказа клиент выбирает его из списка, и оно
попадает в счёт. К пункту 6 раздела 8.3 добавлена поправка, прежний текст не меняется.

Как 0012: поправка вставляется в активную версию, правки из админки сохраняются; прежняя версия остаётся в истории.
Нет места для вставки или поправка уже есть — ничего не меняется.
"""

from django.db import migrations

COMMENT = "Крепление микроскопа в КП, заказе и счёте (решение владельца)"

PAIRS = [
    (
        "В КП попадает только базовая модель: опции и их цены агент называет в чате.",
        "В КП попадает только базовая модель: опции и их цены агент называет в чате. **Поправка владельца:** крепление "
        "микроскопа в КП указать можно — только если клиент сам его назвал. Два одинаковых микроскопа с разным "
        "креплением (например, напольное на колёсах и потолочное) — одно КП, две строки, цена одинаковая. Не назвал "
        "или у модели такого крепления нет — КП без крепления, его уточнит менеджер. В форме заказа клиент выбирает "
        "крепление сам, оно попадает в счёт; агент его не выбирает и не вписывает.",
    ),
]


def patch(content: str) -> str:
    for old, new in PAIRS:
        if new not in content and content.count(old) == 1:
            content = content.replace(old, new)
    return content


def add_rule(apps, schema_editor):
    Version = apps.get_model("chat", "KnowledgeBaseVersion")
    active = Version.objects.filter(is_active=True).first()
    if active is None:
        return
    content = patch(active.content)
    if content == active.content:
        return
    # Активна ровно одна версия (частичный уникальный индекс): сначала снять отметку, потом создать новую
    Version.objects.filter(is_active=True).update(is_active=False)
    Version.objects.create(content=content, comment=COMMENT, source=active.source or "import", is_active=True,
                           char_count=len(content))


class Migration(migrations.Migration):

    dependencies = [
        ("chat", "0016_kb_beam_splitter_on_request"),
    ]

    operations = [
        migrations.RunPython(add_rule, migrations.RunPython.noop),
    ]
