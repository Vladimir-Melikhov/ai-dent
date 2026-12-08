from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0004_discount_and_quote_client"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="payment_link",
            field=models.CharField(
                blank=True, default="", max_length=500, verbose_name="Ссылка на оплату по СБП",
                help_text="Создайте ссылку в своём банке и вставьте сюда: без неё заказ с оплатой по СБП не подтверждается.",
            ),
        ),
        migrations.AlterField(
            model_name="order",
            name="payment_method",
            field=models.CharField(
                blank=True, choices=[("invoice", "Счёт"), ("sbp", "СБП"), ("online", "Онлайн")],
                max_length=20, null=True, verbose_name="Метод оплаты",
            ),
        ),
    ]
