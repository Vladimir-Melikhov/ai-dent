# Варианты установок GREEN DENT: одна строка корзины на товар и набор вариантов (у остальных товаров вариант пустой)

from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0002_normalize_phones"),
        ("catalog", "0018_unit_variants"),
        ("orders", "0006_orderitem_under_order"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterUniqueTogether(
            name="cartitem",
            unique_together=set(),
        ),
        migrations.AddField(
            model_name="cartitem",
            name="variant",
            field=models.CharField(
                blank=True,
                db_default="",
                default="",
                max_length=100,
                verbose_name="Вариант",
            ),
        ),
        migrations.AddConstraint(
            model_name="cartitem",
            constraint=models.UniqueConstraint(
                fields=("user", "product", "variant"),
                name="cart_item_user_product_variant",
            ),
        ),
        migrations.AddConstraint(
            model_name="cartitem",
            constraint=models.UniqueConstraint(
                fields=("session", "product", "variant"),
                name="cart_item_session_product_variant",
            ),
        ),
    ]
