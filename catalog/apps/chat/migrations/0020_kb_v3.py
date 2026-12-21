"""База знаний консультанта 3.0: общая коммерческая логика и правила одной версией.

Новое: разделы 2.3–2.8 (приоритеты, этапы покупателя, подбор, конкретная модель и готовность купить, как рекомендовать,
цена, КП, демонстрация, возражения). Оплата Carl Zeiss — обычная везде, схемы 20/80 больше нет. Установки агент
подбирает и рекомендует сам. От выбранного сканера не отговаривает. Крепление микроскопа входит в цену, КП и заказ на
микроскоп — только с креплением. Прочерк в цене опции — «цены пока нет». Поправки и дополнения поверх старых правил
заменены одной версией каждого правила, заметки для разработчика убраны.

Правил стало по одному, поэтому точечные вставки, как в 0010–0019, здесь не годятся: активной становится текст файла
knowledge_base/baza_znaniy.md целиком. Прежняя версия остаётся в истории: откатить — сделать её активной в админке.
Правки, внесённые в админке после 0019, в новую версию не переносятся. В активной версии уже есть 3.0 — ничего не
меняется. На новой базе без версий миграция ничего не делает: базу загружает import_kb.
"""

from pathlib import Path

from django.conf import settings
from django.db import migrations

MARKER = "### 2.3. Коммерческая логика"
COMMENT = "База 3.1: коммерческая логика, правила одной версией, GreenMED в основной базе"


def load_v3(apps, schema_editor):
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
        ("chat", "0019_kb_nsk"),
    ]

    operations = [
        migrations.RunPython(load_v3, migrations.RunPython.noop),
    ]
