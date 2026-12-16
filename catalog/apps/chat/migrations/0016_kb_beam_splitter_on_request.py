"""База знаний: про делитель луча — лишний раз не упоминать, говорить к месту (поправка владельца).

На просьбу о микроскопе с камерой консультант назвал делитель луча плюсом Zumax OMS 2050, хотя камера у него встроенная
и делитель клиенту не нужен. К правилу про делитель (раздел 5) добавлена поправка: говорить о нём к месту. Из сильных
сторон Zumax в разделе 12.1 (правило 6) делитель убран, остальной текст не меняется.

Как 0012: правки вносятся точечно в активную версию, правки из админки сохраняются; прежняя версия остаётся в истории.
Нет места для вставки или поправка уже есть — ничего не меняется.
"""

from django.db import migrations

COMMENT = "Делитель луча: лишний раз не упоминать, говорить к месту (поправка владельца)"

PAIRS = [
    (
        "Сумму не называть: стоимость и подробную актуальную информацию уточнит менеджер.",
        "Сумму не называть: стоимость и подробную актуальную информацию уточнит менеджер. **Поправка владельца:** "
        "лишний раз про делитель луча не упоминать. Нужен просто микроскоп с камерой — речь о встроенной камере, "
        "делитель для неё не нужен, среди плюсов модели его не называть. Говорить о нём к месту: клиент спрашивает про "
        "свой фотоаппарат, внешнюю камеру, съёмку на телефон, ассистентский тубус или про полную комплектацию.",
    ),
    (
        "четыре размера светового пятна, делитель луча, стул микроскописта в подарок. Не строить",
        "четыре размера светового пятна, стул микроскописта в подарок. Не строить",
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
        ("chat", "0015_kb_beam_splitter"),
    ]

    operations = [
        migrations.RunPython(add_rule, migrations.RunPython.noop),
    ]
