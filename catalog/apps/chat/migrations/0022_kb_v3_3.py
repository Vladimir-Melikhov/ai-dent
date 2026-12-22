"""База знаний 3.3 — решения владельца 2026-12-22.

1. Carl Zeiss OPMI Pico: встроенной камеры нет и не было. Раньше в 12 местах было «камера — опция» и строка «Встроенная
   камера» в ценах опций; консультант на «Zeiss с камерой» называл и Pico. Теперь: встроенной камеры нет, внешнюю ставят
   через фотоадаптер за отдельную плату, как у Classic Plus; на вопрос о Zeiss с камерой — только EXTARO 300 Essential
   и Premium.
2. EXTARO 300 Essential: модуль Fluorescence можно поставить за отдельную плату — только под заказ с завода, из наличия
   не будет, цену и срок уточнит менеджер. TrueLight и NoGlare к Essential по-прежнему нельзя.
3. Sirona Intego — четыре карточки (catalog 0022): подача TS и CS — отдельные карточки, у каждой аспирации; подачу больше
   не передают в форму заказа.

Как 0020 и 0021: активной становится файл knowledge_base/baza_znaniy.md целиком, прежняя версия остаётся в истории.
Активная уже совпадает с файлом — ничего не меняется. На базе без версий миграция ничего не делает: базу загружает
import_kb.
"""

from pathlib import Path

from django.conf import settings
from django.db import migrations

COMMENT = "База 3.3: у OPMI Pico нет встроенной камеры; Fluorescence к Essential под заказ; Intego — четыре карточки"


def load_v3_3(apps, schema_editor):
    Version = apps.get_model("chat", "KnowledgeBaseVersion")
    active = Version.objects.filter(is_active=True).first()
    content = (Path(settings.BASE_DIR) / "knowledge_base" / "baza_znaniy.md").read_text(encoding="utf-8").strip()
    if active is None or active.content.strip() == content:
        return
    # Активна ровно одна версия (частичный уникальный индекс): сначала снять отметку, потом создать новую
    Version.objects.filter(is_active=True).update(is_active=False)
    Version.objects.create(content=content, comment=COMMENT, source="import", is_active=True, char_count=len(content))


class Migration(migrations.Migration):

    dependencies = [
        ("chat", "0021_kb_nsk_devices"),
    ]

    operations = [
        migrations.RunPython(load_v3_3, migrations.RunPython.noop),
    ]
