"""База знаний 3.2: наконечники и приборы NSK — новый раздел 27 (95 товаров) и связанные места.

Раздел 27 переписан целиком: 61 наконечник и 34 прибора, подбор, совместимость, уход, доводы, дополнительные товары,
частые вопросы. Обновлены роль агента, гарантия, доставка, передача менеджеру и раздел установок: электромоторы и скалеры
теперь в каталоге есть.

Как в 0020: активной становится файл knowledge_base/baza_znaniy.md целиком, прежняя версия остаётся в истории. Правки из
админки после 0020 в новую версию не переносятся. Новый раздел в активной версии уже есть (0020 на новом сервере берёт тот
же файл) — ничего не меняется. На базе без версий миграция ничего не делает: базу загружает import_kb.
"""

from pathlib import Path

from django.conf import settings
from django.db import migrations

MARKER = "### 27.13. Доводы, дополнительные товары, возражения"
COMMENT = "База 3.2: наконечники и приборы NSK, 95 товаров"


def load_nsk(apps, schema_editor):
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
        ("chat", "0020_kb_v3"),
    ]

    operations = [
        migrations.RunPython(load_nsk, migrations.RunPython.noop),
    ]
