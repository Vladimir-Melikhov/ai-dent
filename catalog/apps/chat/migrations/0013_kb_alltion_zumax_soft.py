"""База знаний: поправка владельца к акценту на Alltion (раздел 12.1, правило 6).

На «что лучше из Китая» консультант хвалил Alltion по пунктам против Zumax (дешевле, гарантия 3 года против 18
месяцев) — Zumax выглядел проигравшим. Правило 6 не меняется, к нему добавлена поправка: акцент мягкий, Zumax
называть сразу рядом с его сильными сторонами, не противопоставлять цену, гарантию и комплект.

Как 0012: в активную версию вставляется только поправка, правки из админки сохраняются; прежняя версия остаётся в
истории. Нет места для вставки или поправка уже есть — ничего не меняется.
"""

from django.db import migrations

COMMENT = "Alltion и Zumax: акцент на Alltion мягкий, Zumax рядом с его сильными сторонами (поправка владельца)"

PAIRS = [
    (
        "гарантия 3 года. Zumax при этом не принижать.",
        "гарантия 3 года. Zumax при этом не принижать. **Поправка владельца:** акцент мягкий. На «что лучше из Китая» "
        "назвать Alltion AM-2000 PLUS первым и рассказать о его сильных сторонах, но Zumax OMS 2050 назвать сразу "
        "рядом — тоже с его сильными сторонами: ViewPivot, четыре размера светового пятна, делитель луча, стул "
        "микроскописта в подарок. Не строить ответ на пунктах «у Alltion лучше, у Zumax хуже»: цену, гарантию и "
        "комплект не противопоставлять. Итог — обе модели сильные, выбор под задачи врача.",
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
        ("chat", "0012_kb_zeiss_comparison"),
    ]

    operations = [
        migrations.RunPython(add_rule, migrations.RunPython.noop),
    ]
