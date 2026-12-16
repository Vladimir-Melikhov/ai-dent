"""База знаний: Мора, FORA и ViewPivot — одно и то же (правило владельца).

Консультант подал неподвижное световое пятно как особенность Zumax ViewPivot, а про Alltion FORA сказал «производитель
не пишет». По словам владельца, у всех трёх наклоняется оптика, а голова врача и световое пятно остаются на месте.
Прежний текст не меняется: к описанию в глоссарии (раздел 5) и к ответу «Чем Мора-интерфейс отличается от FORA и
ViewPivot?» добавлены поправки.

Как 0012: в активную версию вставляются только поправки, правки из админки сохраняются; прежняя версия остаётся в
истории. Нет места для вставки или поправка уже есть — ничего не меняется.
"""

from django.db import migrations

COMMENT = "Мора, FORA и ViewPivot — одно и то же: голова врача и световое пятно на месте (правило владельца)"

PAIRS = [
    (
        "наклонить оптическую ось, не меняя позы врача. У ViewPivot, по данным поставщика, — до 23° влево и вправо.",
        "наклонить оптическую ось, не меняя позы врача. У ViewPivot, по данным поставщика, — до 23° влево и вправо. "
        "**Правило владельца:** Мора, FORA и ViewPivot — по сути одно и то же, разницы никакой нет: наклоняется "
        "оптика, а голова врача (бинокуляр) и световое пятно остаются на месте — у всех трёх. Неподвижное световое "
        "пятно не выдавать за особенность Zumax и не говорить, что про FORA это неизвестно; ViewPivot не называть преимуществом Zumax перед "
        "Alltion, FORA — перед Zumax.",
    ),
    (
        "Мора — у Zeiss, FORA — у Alltion, ViewPivot — у Zumax».",
        "Мора — у Zeiss, FORA — у Alltion, ViewPivot — у Zumax. Голова врача и световое пятно при наклоне остаются на "
        "месте у всех трёх».",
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
        ("chat", "0013_kb_alltion_zumax_soft"),
    ]

    operations = [
        migrations.RunPython(add_rule, migrations.RunPython.noop),
    ]
