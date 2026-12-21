"""Галочка «Топ продаж» в админке: значок на карточке каталога ставится только по ней.

Раньше значок зависел от приоритета (10 и выше — «Топ продаж», 5–9 — «Новинка»); приоритет теперь — только порядок.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0019_catalog_default_order"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="is_top",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text="Значок «Топ продаж» на карточке товара в каталоге и в чате.",
                verbose_name="Топ продаж",
            ),
        ),
        migrations.AlterField(
            model_name="product",
            name="priority",
            field=models.IntegerField(
                db_index=True,
                default=0,
                help_text="Порядок внутри раздела: больше — выше.",
                verbose_name="Приоритет",
            ),
        ),
    ]
