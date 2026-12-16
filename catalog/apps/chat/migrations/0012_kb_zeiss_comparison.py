"""База знаний: как сравнивать микроскопы Zeiss (правило владельца).

На «сравни Zeiss» консультант показал четыре карточки вместо таблицы: Zeiss у нас четыре, а в таблице сравнения — не
больше трёх моделей. Теперь в разделе 15: в таблицу — EXTARO 300 Essential, Classic Plus и Premium, а OPMI Pico
сравнивается в тексте, название жирным. Есть предпосылка к OPMI Pico (не нужна камера, нужна простая механика и
т. п.) — в таблицу OPMI Pico, Essential и Classic Plus, без Premium; небольшой бюджет — только OPMI Pico и Essential.

Как 0010: в активную версию вставляется только этот абзац, правки из админки сохраняются; новая версия становится
активной, прежняя остаётся в истории. Нет места для вставки или абзац уже есть — ничего не меняется.
"""

from django.db import migrations

COMMENT = "Сравнение Zeiss: три EXTARO в таблице, OPMI Pico — в тексте жирным или в таблице, если к нему есть повод"

PAIRS = [
    (
        "| Тубус PROMAG, асептический комплект | опции | опции | опции |\n\n### OPMI Pico против EXTARO 300 Essential",
        "| Тубус PROMAG, асептический комплект | опции | опции | опции |\n\n"
        "**Сравнение Zeiss (правило владельца).** Клиент просит сравнить микроскопы Zeiss — в таблицу сравнения "
        "EXTARO 300 Essential, Classic Plus и Premium. **OPMI Pico** тоже сравнить, но в тексте, а не в таблице: "
        "назвать жирным и коротко сказать, чем он отличается, — самый доступный Zeiss, простая механика, объектив "
        "фиксированный, вариоскоп и камера — опции. Есть любая предпосылка к OPMI Pico — камера не нужна, нужна простая "
        "механика без электроники, вариоскоп не нужен, клиенту важно имя Zeiss, а не оснащение, и т. п. — в таблицу "
        "OPMI Pico, EXTARO 300 Essential и Classic Plus, без Premium. Небольшой бюджет или просьба подешевле — в "
        "таблицу только OPMI Pico и EXTARO 300 Essential. Главное — по смыслу: в таблице модели, между которыми клиент "
        "реально выбирает, а то, что ему явно не подходит, в таблицу не ставить.\n\n"
        "### OPMI Pico против EXTARO 300 Essential",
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
        ("chat", "0011_kb_zeiss_modes"),
    ]

    operations = [
        migrations.RunPython(add_rule, migrations.RunPython.noop),
    ]
