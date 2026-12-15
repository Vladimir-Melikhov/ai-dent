"""База знаний консультанта: раздел 17 «Интраоральные сканеры», гарантия на Aoralscan Elite и Elite Wireless — 3 года.

Базу после первого запуска ведут в админке, поэтому правка файла knowledge_base/baza_znaniy.md до работающего
сайта не доходит. Здесь в активную версию дописывается раздел 17 — его текст берётся из того же файла, отдельного
файла про сканеры нет, — а в разделах 1, 2.1, 3, 12, 15 и 16 появляются ссылки на него (замены ниже; строки,
которые уже переписали в админке, не трогаются). Появляется новая версия, прежняя остаётся в истории: откатить —
сделать прежнюю активной в админке. Раздел 17 в активной версии уже есть — ничего не меняется.
"""

from pathlib import Path

from django.conf import settings
from django.db import migrations

HEADING = "## 17. Интраоральные сканеры"
REPLACEMENTS = [
    (
        "15. Частые вопросы (FAQ)\n16. Передача менеджеру\n",
        "15. Частые вопросы (FAQ)\n16. Передача менеджеру\n17. Интраоральные сканеры\n",
    ),
    (
        "Подробно в базе описаны **стоматологические микроскопы** и **бинокулярные лупы** (плюс осветители к лупам и камеры к микроскопам);",
        "Подробно в базе описаны **стоматологические микроскопы**, **бинокулярные лупы** (плюс осветители к лупам и камеры к микроскопам) и **интраоральные сканеры** (раздел 17);",
    ),
    (
        "1. Что ищет: лупы или микроскоп? (Обычно клиент приходит с готовым запросом.)",
        "1. Что ищет: лупы, микроскоп или интраоральный сканер? (Обычно клиент приходит с готовым запросом.) Подбор сканера — раздел 17.4.",
    ),
    (
        "В работе пять брендов: **Carl Zeiss, Zumax, Alltion, I.C. Lercher, Labomed.**",
        "В оптике пять брендов: **Carl Zeiss, Zumax, Alltion, I.C. Lercher, Labomed.** Интраоральные сканеры — **Shining 3D** и **Dentsply Sirona**, о них раздел 17.",
    ),
    (
        "- **12 месяцев на все товары** (предварительно; позже по отдельным товарам срок может измениться).",
        "- **12 месяцев на все товары** (предварительно; позже по отдельным товарам срок может измениться). **Исключение — интраоральные сканеры Aoralscan Elite и Elite Wireless: 3 года.**",
    ),
    (
        "**Гарантия?**\n12 месяцев. Заводские дефекты",
        "**Гарантия?**\n12 месяцев; на сканеры Aoralscan Elite и Elite Wireless — 3 года. Заводские дефекты",
    ),
    (
        "- любые вопросы, ответа на которые нет в базе.",
        "- вопросы по интраоральным сканерам из списка раздела 17.17;\n- любые вопросы, ответа на которые нет в базе.",
    ),
]
COMMENT = "Интраоральные сканеры: раздел 17, гарантия Elite и Elite Wireless — 3 года"


def scanners_section(text: str) -> str:
    """Раздел 17 из файла базы: от заголовка до следующего раздела или до конца файла."""
    start = text.index(HEADING)
    end = text.find("\n## ", start + len(HEADING))
    section = text[start:] if end == -1 else text[start:end]
    return section.strip().removesuffix("---").strip()


def add_scanners(apps, schema_editor):
    Version = apps.get_model("chat", "KnowledgeBaseVersion")
    active = Version.objects.filter(is_active=True).first()
    if active is None or HEADING in active.content:
        return
    source = (Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md").read_text(encoding="utf-8")
    if HEADING not in source:
        return  # файл уже в формате базы 2.0 (сканеры — раздел 25): базу целиком ставит 0009
    content = active.content
    for old, new in REPLACEMENTS:
        content = content.replace(old, new)
    content = content.rstrip() + "\n\n---\n\n" + scanners_section(source)
    # Активна ровно одна версия (частичный уникальный индекс): сначала снять отметку, потом создать новую
    Version.objects.filter(is_active=True).update(is_active=False)
    Version.objects.create(content=content, comment=COMMENT, source="import", is_active=True, char_count=len(content))


class Migration(migrations.Migration):

    dependencies = [
        ("chat", "0007_kb_payment_sbp"),
    ]

    operations = [
        migrations.RunPython(add_scanners, migrations.RunPython.noop),
    ]
