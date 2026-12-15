"""База знаний консультанта 2.0: оптика по новой базе, стоматологические установки, единая нумерация разделов.

Базу на работающем сайте ведут в админке, поэтому правка файла knowledge_base/baza_znaniy.md до сайта сама не доходит.
Здесь активной становится новая версия — текст файла целиком: общие разделы 1–4, оптика 5–24 (лупы, осветители,
микроскопы — переписаны по официальным данным и решениям владельца), интраоральные сканеры 25, установки Intego 26.
Прежняя версия остаётся в истории: откатить — сделать её активной в админке. Правки, внесённые в админке после 0008,
в новую версию не переносятся — они остаются в прежней. В активной версии раздел 26 уже есть — ничего не меняется.
На новой базе без версий миграция ничего не делает: базу загружает import_kb.
"""

from pathlib import Path

from django.conf import settings
from django.db import migrations

MARKER = "## 26. Стоматологические установки"
COMMENT = "База 2.0: оптика по новой базе, установки Intego, единая нумерация"


def load_v2(apps, schema_editor):
    Version = apps.get_model("chat", "KnowledgeBaseVersion")
    active = Version.objects.filter(is_active=True).first()
    if active is None or MARKER in active.content:
        return
    content = (Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md").read_text(encoding="utf-8").strip()
    # Активна ровно одна версия (частичный уникальный индекс): сначала снять отметку, потом создать новую
    Version.objects.filter(is_active=True).update(is_active=False)
    Version.objects.create(content=content, comment=COMMENT, source="import", is_active=True, char_count=len(content))


class Migration(migrations.Migration):

    dependencies = [
        ("chat", "0008_kb_scanners"),
    ]

    operations = [
        migrations.RunPython(load_v2, migrations.RunPython.noop),
    ]
