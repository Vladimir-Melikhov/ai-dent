"""База знаний: режимы TrueLight, NoGlare, Fluorescence у Carl Zeiss EXTARO 300.

В базе было, что режимам нужен «набор для режимов визуализации», который у Essential можно докупить. Такого набора
у поставщика нет: у Essential только оранжевый и зелёный светофильтры, режимов нет ни в базе, ни в опциях — добавить
их нельзя. У Classic Plus и Premium TrueLight, NoGlare и Fluorescence — в «Аксессуарах к дооснащению», за доплату
(карточки nsella.ru, правило владельца). Консультант говорил клиенту, что Essential можно дооснастить режимами.

Как и 0010: активная версия не заменяется файлом целиком — в её текст вносятся только эти места, правки из админки
сохраняются. Получается новая активная версия, прежняя остаётся в истории — откатить: сделать её активной в админке.
Места, которых в активной версии нет (текст переписан в админке), пропускаются; второй прогон ничего не меняет.
"""

from django.db import migrations

COMMENT = "Режимы TrueLight, NoGlare, Fluorescence: у Essential нет, у Classic Plus и Premium — за доплату"

# (было, стало): каждое «было» в базе встречается один раз, «стало» его не содержит — повторный прогон не найдёт «было»
PAIRS = [
    (
        "- Режимы TrueLight, NoGlare, Fluorescence — опции у всех EXTARO 300 (раздел 13): говорить «можно добавить», "
        "не «есть».",
        "- Режимы TrueLight, NoGlare, Fluorescence — только у EXTARO 300 Classic Plus и Premium, за доплату (раздел 13): "
        "говорить «можно добавить», не «есть». У Essential режимов нет и добавить их нельзя — только оранжевый и зелёный "
        "светофильтры.",
    ),
    (
        "режимы TrueLight, NoGlare, Fluorescence требуют набора для режимов визуализации, которого в базе Essential нет.",
        "режимов TrueLight, NoGlare, Fluorescence у Essential нет и добавить их нельзя — только оранжевый и зелёный "
        "светофильтры.",
    ),
    (
        "Мора-интерфейс и LightBoost в базе, набор для режимов визуализации тоже в базе — режимы добавляются как модули.",
        "Мора-интерфейс и LightBoost в базе, режимы TrueLight, NoGlare, Fluorescence добавляются за доплату.",
    ),
    (
        "| Набор для режимов визуализации | нет (опция) | в базе | в базе |\n"
        "| TrueLight, NoGlare, Fluorescence | опции (нужен набор) | опции | опции |",
        "| TrueLight, NoGlare, Fluorescence | нет, добавить нельзя | за доплату | за доплату |",
    ),
    (
        "- Режимам визуализации нужен специальный набор: в Classic Plus и Premium он в базе, в Essential — нет.",
        "- Режимы TrueLight, NoGlare, Fluorescence добавляются за доплату у Classic Plus и Premium. У Essential их нет "
        "и добавить нельзя: только оранжевый и зелёный светофильтры.",
    ),
    (
        "- **EXTARO Essential + режимы визуализации** против **Classic Plus / Premium**: режимам нужен набор, который у "
        "Classic Plus и Premium уже в базе.",
        "- Клиенту нужны режимы TrueLight, NoGlare или Fluorescence → только **Classic Plus** или **Premium**, режимы "
        "за доплату: у Essential их нет и добавить нельзя.",
    ),
    (  # строку опции Essential убрать из таблицы цен
        "| EXTARO 300 Essential | LightBoost | — |\n"
        "| EXTARO 300 Essential | Набор и модули TrueLight, NoGlare, Fluorescence | — |",
        "| EXTARO 300 Essential | LightBoost | — |",
    ),
]


def patch(content: str) -> str:
    for old, new in PAIRS:
        if content.count(old) == 1:
            content = content.replace(old, new)
    return content


def fix_modes(apps, schema_editor):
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
        ("chat", "0010_kb_essential_mora"),
    ]

    operations = [
        migrations.RunPython(fix_modes, migrations.RunPython.noop),
    ]
