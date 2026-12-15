"""База знаний: правило владельца «EXTARO 300 Essential + Мора-интерфейс всегда дешевле Premium».

Консультант вёл клиента, которому нужна Мора, на Premium. Теперь в разделах 12.3, 14.1 и 17 сказано: нужна Мора —
первым Essential + Мора-интерфейс (камера Full HD уже в базе), цену опции рассчитает менеджер; Premium — только если
нужна именно камера 4K с Wi-Fi в ZEISS Connect или клиент сам его выбирает.

Базу на сайте ведут в админке, поэтому активная версия не заменяется файлом целиком: в её текст вставляются только эти
четыре места (правки из админки сохраняются). Получается новая активная версия, прежняя остаётся в истории — откатить:
сделать её активной в админке. Если нужных мест в активной версии нет (текст переписан в админке) или правило уже
есть — ничего не меняется. На новой базе без версий миграция ничего не делает: базу загружает import_kb.
"""

from django.db import migrations

COMMENT = "Essential + Мора-интерфейс всегда дешевле Premium (правило владельца)"

PAIRS = [
    (
        "Premium — Мора и встроенная камера 4K. Без камеры и электроники — OPMI Pico |",
        "Premium — Мора и встроенная камера 4K. Нужна Мора — первым Essential + Мора-интерфейс: это всегда дешевле "
        "Premium (раздел 17). Без камеры и электроники — OPMI Pico |",
    ),
    (
        "режимы TrueLight, NoGlare, Fluorescence требуют набора для режимов визуализации, которого в базе Essential нет.",
        "режимы TrueLight, NoGlare, Fluorescence требуют набора для режимов визуализации, которого в базе Essential нет. "
        "Нужна Мора — Essential + Мора-интерфейс: всегда дешевле Premium (раздел 17).",
    ),
    (
        "Кому: клиникам, где камера — часть работы: объяснения пациенту, документация, обучение.",
        "Кому: клиникам, где камера — часть работы: объяснения пациенту, документация, обучение. Нужны Мора и камера, "
        "а 4K и Wi-Fi не принципиальны — Essential + Мора-интерфейс: это всегда дешевле Premium.",
    ),
    (
        "Типовые развилки:\n- **EXTARO Essential + Мора-интерфейс** против **Classic Plus**",
        "Типовые развилки:\n"
        "- **EXTARO Essential + Мора-интерфейс** против **Premium** — правило владельца, без расчёта: Essential + Мора "
        "**всегда дешевле Premium**. Клиенту нужна Мора — первым предлагать Essential + Мора-интерфейс (камера Full HD "
        "уже в базе); цену опции не называть — её рассчитает менеджер. Premium — только если клиенту нужна именно "
        "встроенная камера 4K с Wi-Fi в ZEISS Connect или он сам выбирает Premium. Не вести клиента на Premium из-за Моры.\n"
        "- **EXTARO Essential + Мора-интерфейс** против **Classic Plus**",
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
        ("chat", "0009_kb_v2"),
    ]

    operations = [
        migrations.RunPython(add_rule, migrations.RunPython.noop),
    ]
