"""Заказ из чата, статусы, счёт при подтверждении, правка состава."""

import datetime
import json
import os
from decimal import Decimal
from html.parser import HTMLParser
from smtplib import SMTPException
from unittest import mock

import pytest
from django.core import mail
from django.core.mail.backends.base import BaseEmailBackend
from django.utils import timezone

from apps.catalog.models import Brand, Category, CurrencyRate, LoupeDistance, LoupeFrame, LoupeIpd, LoupeOption, Product
from apps.chat.models import Conversation, Message
from conftest import next_published
from .models import Invoice, Order, OrderChange, OrderItem, OrderStatusHistory
from .invoice import buyer_lines, invoice_items, invoice_notes
from .services import (
    InvoiceError, OrderEditError, TransitionError, change_status, confirmation_total, edit_order_items,
    invoice_available, set_payment_link, valid_inn,
)

pytestmark = pytest.mark.django_db
S = Order.Status
LEGAL = {
    "buyer_type": "legal", "company_name": "ООО «Улыбка»", "inn": "1234567894", "contact_name": "Пётр Сидоров",
    "contact_phone": "+7 999 111 22 33", "contact_email": "client@example.com", "delivery_city": "Казань",
    "delivery_address": "ул. Баумана, 1", "comment": "Позвонить заранее", "consent": True,
}


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    settings.MANAGER_EMAIL = "admin@example.com"
    settings.NOTIFY_EMAILS = ["sales@example.com"]


@pytest.fixture(autouse=True)
def no_telegram():
    with mock.patch("apps.orders.notifications.send_telegram") as status, \
            mock.patch("apps.orders.telegram.send_telegram") as failure, \
            mock.patch("apps.orders.views.send_order_telegram"):
        yield {"status": status, "failure": failure}


@pytest.fixture
def products():
    CurrencyRate.objects.create(currency="USD", date=timezone.localdate(), rate=Decimal("95.5"))
    brand, category = Brand.objects.create(name="Zumax"), Category.objects.create(name="Оптика")
    return {
        "loupe": Product.objects.create(name="Лупа Галилей", brand=brand, category=category, price=48500, stock_qty=3),
        "usd": Product.objects.create(name="Микроскоп Labomed", brand=brand, category=category,
                                      price=Decimal("1000"), currency="USD", stock_qty=0),
    }


def post(client, url, body):
    return client.post(url, data=json.dumps(body), content_type="application/json")


def add(client, product, quantity=1):
    assert post(client, "/cart/add/", {"product_id": product.pk, "quantity": quantity}).status_code == 200


def version(client):
    return client.get("/cart/").json()["version"]


@pytest.fixture
def dialog(client, redis_client):
    """Гость открыл чат — у сессии есть текущий диалог."""
    return Conversation.objects.get(pk=post(client, "/chat/ticket/", {}).json()["conversation_id"])


def chat_order(client, **fields):
    return post(client, "/chat/order/", {**LEGAL, "cart_version": version(client), **fields})


def make_order(client, products, capture, **fields):
    add(client, products["loupe"], 2)
    add(client, products["usd"])
    with capture(execute=True):
        response = chat_order(client, **fields)
    assert response.status_code == 200, response.content
    return Order.objects.get(number=response.json()["number"])


# --- ИНН и поля покупателя


def test_inn_checksum():
    assert valid_inn("1234567894", 10) and valid_inn("771234567859", 12)
    assert not valid_inn("1234567895", 10) and not valid_inn("771234567850", 12)
    assert not valid_inn("1234567894", 12) and not valid_inn("77070838ab", 10)


def test_chat_order_full_path(client, products, dialog, channel, django_capture_on_commit_callbacks):
    """Заказ в pending_confirmation, created_by = ai, цены из каталога, связь с диалогом, уведомления."""
    listener = channel(dialog.pk)
    order = make_order(client, products, django_capture_on_commit_callbacks)

    assert order.status == S.PENDING_CONFIRMATION and order.created_by == Order.CreatedBy.AI
    assert order.conversation == dialog and order.payment_method == Order.PaymentMethod.INVOICE
    assert (order.buyer_type, order.company_name, order.inn, order.contact_name) == (
        "legal", "ООО «Улыбка»", "1234567894", "Пётр Сидоров")
    assert order.contact_phone == "+79991112233" and order.delivery_city == "Казань" and order.pd_consent_at
    # Сумма — по каталогу, другой у агента взяться неоткуда
    assert order.total_amount == order.total_at_creation == Decimal("48500") * 2 + Decimal("95500")
    assert order.status_history.get().actor == OrderStatusHistory.Actor.AI
    assert not hasattr(order, "invoice") and not invoice_available(order)

    # В диалог — только номер и сумма; данные покупателя в событие не попадают
    event = next_published(listener)
    assert event["event_type"] == "order_created"
    assert event["payload"] == {"number": order.number, "total": 192500.0}
    stored = Message.objects.get(role="event")
    assert "Улыбка" not in json.dumps(stored.event_payload, ensure_ascii=False) + stored.content
    assert mail.outbox[0].subject.startswith(f"Заказ №{order.number}")  # письмо о новом заказе — как раньше


@pytest.mark.parametrize("fields, error", [
    ({"inn": "1234567895"}, "ИНН организации не проходит проверку"),
    ({"inn": "12345"}, "ИНН организации — 10 цифр"),
    ({"contact_name": ""}, "контактное лицо"),
    ({"company_name": ""}, "название организации"),
    ({"buyer_type": "ip", "buyer_name": "Иванов Иван Иванович", "inn": "1234567894"}, "ИНН ИП — 12 цифр"),
    ({"buyer_type": "individual", "buyer_name": ""}, "ФИО"),
    ({"delivery_city": ""}, "город"),
    ({"consent": False}, "согласие"),
    ({"contact_phone": "123"}, "телефон"),
    ({"contact_email": "не почта"}, "email"),
    ({"buyer_type": "robot"}, "тип покупателя"),
])
def test_chat_order_validates_buyer_by_type(client, products, fields, error):
    add(client, products["loupe"])
    response = chat_order(client, **fields)
    assert response.status_code == 400 and error.lower() in response.json()["error"].lower()
    assert not Order.objects.exists()


def test_ip_and_individual_contact_is_buyer(client, products, django_capture_on_commit_callbacks):
    ip = make_order(client, products, django_capture_on_commit_callbacks,
                    buyer_type="ip", buyer_name="Иванов Иван Иванович", inn="771234567859", company_name="лишнее")
    assert (ip.contact_name, ip.company_name, ip.inn) == ("Иванов Иван Иванович", "", "771234567859")
    assert buyer_lines(ip)[:2] == ["ИП Иванов Иван Иванович", "ИНН: 771234567859"]

    person = make_order(client, products, django_capture_on_commit_callbacks,
                        buyer_type="individual", buyer_name="Петрова Анна", inn="1234567894")
    assert (person.contact_name, person.inn) == ("Петрова Анна", "")
    assert buyer_lines(person)[0] == "Петрова Анна"


@pytest.fixture
def scope(products):
    from apps.catalog.models import Category

    category = Category.objects.create(name="Микроскопы")
    assert category.slug == "mikroskopy"
    product = products["usd"]
    product.category = category
    product.characteristics = {"Конструкция": ["Крепление: напольное на колёсах или потолочное"]}
    product.save()
    return product


def test_mounts_split_order_and_invoice_lines(client, products, scope, django_capture_on_commit_callbacks):
    """Два одинаковых микроскопа с разным креплением — две строки заказа и счёта, цена та же."""
    from .invoice import invoice_lines

    add(client, scope, 2)
    cart = client.get("/cart/").json()["items"][0]
    assert cart["mounts"] == ["напольное на колёсах", "потолочное"]
    with django_capture_on_commit_callbacks(execute=True):
        response = chat_order(client, mounts={str(scope.pk): ["напольное на колёсах", "потолочное"]})
    assert response.status_code == 200, response.content.decode()
    order = Order.objects.get()
    assert [(i.product_name, i.quantity, i.unit_price) for i in order.items.order_by("pk")] == [
        ("Микроскоп Labomed (крепление: напольное на колёсах)", 1, Decimal("95500")),
        ("Микроскоп Labomed (крепление: потолочное)", 1, Decimal("95500"))]
    assert order.total_amount == Decimal("191000")
    confirmed = change_status(order, S.CONFIRMED, actor=OrderStatusHistory.Actor.DIRECTOR)
    assert confirmed.total_amount == Decimal("191000")  # пересчёт по курсу с креплением не ломается
    assert [line["name"] for line in invoice_lines(confirmed)] == [
        "Микроскоп Labomed (крепление: напольное на колёсах)", "Микроскоп Labomed (крепление: потолочное)"]


@pytest.mark.parametrize("picked", [None, "потолочное", ["", ""], ["на орбите", {"a": 1}], []])
def test_order_goes_without_mount_when_something_is_off(client, scope, picked, django_capture_on_commit_callbacks):
    add(client, scope, 2)
    with django_capture_on_commit_callbacks(execute=True):
        response = chat_order(client, mounts={str(scope.pk): picked})
    assert response.status_code == 200
    item = Order.objects.get().items.get()
    assert (item.product_name, item.quantity, item.selected_options) == ("Микроскоп Labomed", 2, [])


def test_mount_is_ignored_for_other_products(client, products, django_capture_on_commit_callbacks):
    add(client, products["loupe"])
    assert client.get("/cart/").json()["items"][0]["mounts"] == []
    with django_capture_on_commit_callbacks(execute=True):
        assert chat_order(client, mounts={str(products["loupe"].pk): ["потолочное"]}).status_code == 200
    assert "крепление" not in Order.objects.get().items.get().product_name


def test_chat_order_rejects_changed_cart(client, products):
    """Заказ из чата: состав изменился после показа формы — 409, заказ не создан."""
    add(client, products["loupe"])
    stale = version(client)
    add(client, products["loupe"])
    response = post(client, "/chat/order/", {**LEGAL, "cart_version": stale})
    assert response.status_code == 409 and response.json()["error"] == "cart_changed"
    assert not Order.objects.exists()


@pytest.fixture
def binocular(products):
    """Индивидуальная бинокулярная лупа с двумя увеличениями и двумя рабочими расстояниями."""
    product = products["loupe"]
    Product.objects.filter(pk=product.pk).update(is_loupe=True, loupe_kind="individual")
    for i, (zoom, field) in enumerate([("2.5×", "130 мм"), ("3.5×", "95 мм")]):
        LoupeOption.objects.create(product=product, zoom=zoom, field_of_view=field, sort_order=i)
    for i, distance in enumerate(["340 мм", "420 мм"]):
        LoupeDistance.objects.create(product=product, distance=distance, sort_order=i)
    return product


def test_cart_tells_the_form_about_loupe_choices(client, binocular):
    add(client, binocular)
    loupe = client.get("/cart/").json()["items"][0]["loupe"]
    assert loupe["ask_ipd"] is True and loupe["distances"] == ["340 мм", "420 мм"]
    assert [o["zoom"] for o in loupe["options"]] == ["2.5×", "3.5×"]


def test_chat_order_needs_loupe_choice_or_later(client, binocular):
    add(client, binocular)
    for loupe in ({}, {str(binocular.pk): {"zoom": "2.5×", "distance": "340 мм"}},  # нет межзрачкового
                  {str(binocular.pk): {"zoom": "9×", "distance": "340 мм", "ipd": "62"}}):  # такого увеличения нет
        response = chat_order(client, loupe=loupe)
        assert response.status_code == 400, loupe
    assert not Order.objects.exists()


def test_loupe_choice_goes_into_the_order(client, binocular, django_capture_on_commit_callbacks):
    add(client, binocular)
    with django_capture_on_commit_callbacks(execute=True):
        response = chat_order(client, loupe={str(binocular.pk): {"zoom": "3.5×", "distance": "420 мм", "ipd": "62"}})
    assert response.status_code == 200, response.content
    item = Order.objects.get().items.get()
    assert item.product_name.endswith("(3.5×, рабочее расстояние 420 мм, межзрачковое расстояние 62)")
    assert [o["name"] for o in item.selected_options] == ["Увеличение", "Рабочее расстояние", "Межзрачковое расстояние"]
    assert item.unit_price == binocular.price_rub


def test_loupe_choice_can_be_left_to_manager(client, binocular, django_capture_on_commit_callbacks):
    add(client, binocular)
    with django_capture_on_commit_callbacks(execute=True):
        assert chat_order(client, loupe={str(binocular.pk): {"later": True}}).status_code == 200
    assert "уточнит менеджер" in Order.objects.get().items.get().product_name


def test_loupe_ipd_variants_are_chosen_from_the_list(client, binocular, django_capture_on_commit_callbacks):
    for i, value in enumerate(["54–60 мм", "60–66 мм", "66–74 мм"]):
        LoupeIpd.objects.create(product=binocular, value=value, sort_order=i)
    add(client, binocular)
    assert client.get("/cart/").json()["items"][0]["loupe"]["ipds"] == ["54–60 мм", "60–66 мм", "66–74 мм"]
    base = {"zoom": "2.5×", "distance": "340 мм"}
    for wrong in ({}, {"ipd": "62"}):  # не выбрано или не из списка
        assert chat_order(client, loupe={str(binocular.pk): {**base, **wrong}}).status_code == 400
    with django_capture_on_commit_callbacks(execute=True):
        assert chat_order(client, loupe={str(binocular.pk): {**base, "ipd": "60–66 мм"}}).status_code == 200
    assert "межзрачковое расстояние 60–66 мм" in Order.objects.get().items.get().product_name


def test_ipd_can_be_skipped(client, binocular, django_capture_on_commit_callbacks):
    LoupeIpd.objects.create(product=binocular, value="54–60 мм", sort_order=0)
    LoupeIpd.objects.create(product=binocular, value="60–66 мм", sort_order=1)
    add(client, binocular)
    with django_capture_on_commit_callbacks(execute=True):
        response = chat_order(client, loupe={str(binocular.pk): {"zoom": "2.5×", "distance": "340 мм", "ipd_skip": True}})
    assert response.status_code == 200, response.content
    options = Order.objects.get().items.get().selected_options
    assert {"name": "Межзрачковое расстояние", "value": "уточнит менеджер", "price_delta": "0"} in options


def test_distance_can_be_skipped(client, binocular, django_capture_on_commit_callbacks):
    add(client, binocular)
    with django_capture_on_commit_callbacks(execute=True):
        response = chat_order(client, loupe={str(binocular.pk): {"zoom": "2.5×", "distance_skip": True, "ipd": "62"}})
    assert response.status_code == 200, response.content
    options = Order.objects.get().items.get().selected_options
    assert {"name": "Рабочее расстояние", "value": "уточнит менеджер", "price_delta": "0"} in options


def test_universal_loupe_never_asks_ipd(client, binocular, django_capture_on_commit_callbacks):
    Product.objects.filter(pk=binocular.pk).update(loupe_kind="universal")
    LoupeIpd.objects.create(product=binocular, value="58 мм")
    add(client, binocular)
    assert client.get("/cart/").json()["items"][0]["loupe"]["ipds"] == []
    with django_capture_on_commit_callbacks(execute=True):
        assert chat_order(client, loupe={str(binocular.pk): {"zoom": "2.5×", "distance": "340 мм"}}).status_code == 200


def test_loupe_frame_is_asked_only_when_there_are_several(client, binocular, django_capture_on_commit_callbacks):
    LoupeFrame.objects.create(product=binocular, name="Классическая", sort_order=0)
    LoupeFrame.objects.create(product=binocular, name="Спортивная", sort_order=1)
    add(client, binocular)
    choice = {"zoom": "2.5×", "distance": "340 мм", "ipd": "62"}
    assert chat_order(client, loupe={str(binocular.pk): choice}).status_code == 400  # оправа не выбрана
    with django_capture_on_commit_callbacks(execute=True):
        assert chat_order(client, loupe={str(binocular.pk): {**choice, "frame": "Спортивная"}}).status_code == 200
    assert "оправа Спортивная" in Order.objects.get().items.get().product_name


def test_under_order_product_can_be_ordered(client, products, settings, django_capture_on_commit_callbacks):
    """Товар «под заказ» оформляется; позиция помечена «Под заказ» в заказе, письме и Telegram."""
    order = make_order(client, products, django_capture_on_commit_callbacks)
    items = {item.product: item.under_order for item in order.items.all()}
    assert items == {products["loupe"]: False, products["usd"]: True}

    letter = mail.outbox[0]
    assert "Микроскоп Labomed × 1 = 95500 ₽ (под заказ)" in letter.body
    assert "Лупа Галилей × 2 = 97000 ₽\n" in letter.body
    assert "Срок поставки товаров «Под заказ» менеджер уточнит" in letter.body
    html = letter.alternatives[0][0]
    assert html.count("Под заказ</div>") == 1 and "Срок поставки товаров «Под заказ»" in html

    # Отметка — снимок на момент оформления: товар пришёл на склад, а заказ остался «под заказ»
    Product.objects.filter(pk=products["usd"].pk).update(stock_qty=5)
    assert order.items.get(product=products["usd"]).under_order is True

    from .telegram import send_order_telegram
    settings.TELEGRAM_BOT_TOKEN, settings.TELEGRAM_CHAT_ID = "token", "chat"
    with mock.patch("apps.orders.telegram._post") as sent:
        send_order_telegram(order)
    assert "Под заказ: 1 из 2" in sent.call_args.args[0]


def test_in_stock_order_has_no_under_order_note(client, products, django_capture_on_commit_callbacks):
    add(client, products["loupe"])
    with django_capture_on_commit_callbacks(execute=True):
        assert chat_order(client).status_code == 200
    assert Order.objects.get().items.get().under_order is False
    assert "под заказ" not in mail.outbox[0].body.lower()


# --- статусы


@pytest.fixture
def order(client, products, django_capture_on_commit_callbacks):
    return make_order(client, products, django_capture_on_commit_callbacks)


ALLOWED = {(S.PENDING_CONFIRMATION, S.CONFIRMED), (S.PENDING_CONFIRMATION, S.CANCELLED),
           (S.CONFIRMED, S.PAID), (S.CONFIRMED, S.CANCELLED)}


@pytest.mark.parametrize("start", [S.PENDING_CONFIRMATION, S.CONFIRMED, S.PAID, S.CANCELLED, S.DRAFT])
@pytest.mark.parametrize("target", [S.CONFIRMED, S.PAID, S.CANCELLED, S.PENDING_CONFIRMATION])
def test_only_allowed_transitions(order, start, target, django_capture_on_commit_callbacks):
    Order.objects.filter(pk=order.pk).update(status=start)
    if (start, target) in ALLOWED:
        with django_capture_on_commit_callbacks(execute=True):
            change_status(order, target)
        assert Order.objects.get(pk=order.pk).status == target
    else:
        with pytest.raises(TransitionError):
            change_status(order, target)
        assert Order.objects.get(pk=order.pk).status == start


def test_confirm_issues_invoice_and_sends_it(client, dialog, order, channel, no_telegram, admin_user,
                                              django_capture_on_commit_callbacks):
    """Заказ из чата: до подтверждения счёта нет, после — есть, письма с PDF ушли, событие в диалоге."""
    url = f"/cart/invoice/{order.number}/"
    assert client.get(url).status_code == 404
    listener = channel(dialog.pk)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED, actor_user=admin_user)

    order.refresh_from_db()
    invoice = order.invoice
    assert order.status == S.CONFIRMED and order.payment_status == Order.PaymentStatus.AWAITING and order.confirmed_at
    assert invoice.issued_at == order.confirmed_at and not invoice.legacy and invoice.emailed_at
    assert client.get(url).status_code == 200
    history = order.status_history.get(to_status=S.CONFIRMED)
    assert history.actor == OrderStatusHistory.Actor.MANAGER and history.actor_user == admin_user

    internal, personal = mail.outbox
    assert internal.to == ["admin@example.com", "sales@example.com"] and personal.to == ["client@example.com"]
    for letter in (internal, personal):
        name, content, mimetype = letter.attachments[0]
        assert name == f"schet-{order.number}.pdf" and mimetype == "application/pdf" and content.startswith(b"%PDF")
    assert f"http://testserver{url}" in personal.body and "admin@example.com" not in personal.body
    assert "1234567894" in internal.body  # внутри компании — полные данные

    event = next_published(listener)
    assert event["event_type"] == "order_confirmed"
    assert event["payload"] == {"number": order.number, "total": float(order.total_amount), "invoice_url": url}
    # Telegram — без ПДн: тип, номер, статус, ссылка
    text = no_telegram["status"].call_args.args[0]
    assert text.startswith(f"Заказ № {order.number}: подтверждён") and "Улыбка" not in text and "+7" not in text


def test_checkout_order_gets_invoice_after_confirmation(client, products, django_capture_on_commit_callbacks):
    """Заказ с /checkout/: при оформлении счёта нет, в ответе нет invoice_url; после подтверждения — есть."""
    add(client, products["loupe"])
    body = {"contact_phone": "+7 999 000 00 01", "contact_email": "buyer@example.com", "payment_method": "invoice",
            "cart_version": version(client), "contact_name": "Анна", "requisites": "ООО Ромашка, ИНН 1234567894",
            "consent": True}
    with django_capture_on_commit_callbacks(execute=True):
        data = post(client, "/cart/checkout/", body).json()
    assert data["ok"] and "invoice_url" not in data
    order = Order.objects.get(number=data["number"])
    assert not Invoice.objects.exists() and client.get(f"/cart/invoice/{order.number}/").status_code == 404

    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED)
    assert client.get(f"/cart/invoice/{order.number}/").status_code == 200
    assert [m.to for m in mail.outbox] == [["admin@example.com", "sales@example.com"], ["buyer@example.com"]]
    # Покупатель с /checkout/ — как раньше: имя, контакты, реквизиты текстом
    assert buyer_lines(order)[0] == "Анна"


def test_pdf_failure_keeps_order_pending(order, no_telegram, django_capture_on_commit_callbacks):
    with mock.patch("apps.orders.invoice.generate_invoice_pdf", side_effect=OSError("диск переполнен")), \
            django_capture_on_commit_callbacks(execute=True) as callbacks:
        with pytest.raises(InvoiceError, match="Счёт не сформирован, заказ не подтверждён: диск переполнен"):
            change_status(order, S.CONFIRMED)
    order.refresh_from_db()
    assert order.status == S.PENDING_CONFIRMATION and order.confirmed_at is None
    assert not Invoice.objects.exists() and not order.status_history.filter(to_status=S.CONFIRMED).exists()
    assert not Message.objects.filter(event_type="order_confirmed").exists() and not callbacks
    no_telegram["failure"].assert_called_once_with(f"Не удалось сформировать счёт по заказу № {order.number}")


class FailingBackend(BaseEmailBackend):
    def send_messages(self, messages):
        raise SMTPException("SMTP недоступен")


def test_smtp_failure_and_resend(order, settings, no_telegram, admin_client, django_capture_on_commit_callbacks):
    settings.EMAIL_BACKEND = "apps.orders.test_status.FailingBackend"
    with django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED)
    order.refresh_from_db()
    assert order.status == S.CONFIRMED and order.invoice.emailed_at is None
    assert no_telegram["status"].call_args.args[0].startswith(f"Письмо со счётом по заказу № {order.number} не отправлено")

    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    mail.outbox.clear()
    response = admin_client.post("/admin/orders/order/", {"action": "resend_invoices", "_selected_action": [order.pk]},
                                 follow=True)
    assert "счёт отправлен повторно" in response.content.decode()
    order.invoice.refresh_from_db()
    assert order.invoice.emailed_at and len(mail.outbox) == 2


def test_paid_and_cancelled(client, order, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED)
        change_status(order, S.PAID)
    order.refresh_from_db()
    assert order.payment_status == Order.PaymentStatus.PAID and order.paid_at
    assert client.get(f"/cart/invoice/{order.number}/").status_code == 200
    assert not Message.objects.exists()  # заказ без диалога — событий нет
    with pytest.raises(TransitionError):
        change_status(order, S.CANCELLED)  # оплаченный — конечный статус


def test_cancelled_order_has_no_invoice(client, order, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED)
        change_status(order, S.CANCELLED)
    assert client.get(f"/cart/invoice/{order.number}/").status_code == 404


def test_legacy_invoice(client, order, settings, django_capture_on_commit_callbacks):
    """Старый счёт по неподтверждённому заказу скачивается; при подтверждении перевыпускается."""
    os.makedirs(os.path.join(settings.MEDIA_ROOT, "invoices"))
    with open(os.path.join(settings.MEDIA_ROOT, "invoices", "old.pdf"), "wb") as f:
        f.write(b"%PDF old")
    old = Invoice.objects.create(order=order, number=f"INV-{order.number}", pdf_path="invoices/old.pdf", legacy=True,
                                 issued_at=timezone.now() - datetime.timedelta(days=30))
    url = f"/cart/invoice/{order.number}/"
    assert client.get(url).status_code == 200

    with django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED)
    invoice = Invoice.objects.get(pk=old.pk)
    assert not invoice.legacy and invoice.issued_at > old.issued_at and invoice.pdf_path != "invoices/old.pdf"

    with django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CANCELLED)
    assert client.get(url).status_code == 404


def test_legacy_invoice_of_cancelled_order_is_hidden(client, order, settings):
    Invoice.objects.create(order=order, number="INV-old", pdf_path="invoices/old.pdf", legacy=True)
    Order.objects.filter(pk=order.pk).update(status=S.CANCELLED)
    assert client.get(f"/cart/invoice/{order.number}/").status_code == 404


# --- валюта при подтверждении и правка состава


def tomorrow():
    return timezone.now() + datetime.timedelta(days=1)


def test_currency_recalculated_at_confirmation(order, django_capture_on_commit_callbacks):
    CurrencyRate.objects.create(currency="USD", date=timezone.localdate(tomorrow()), rate=Decimal("100"))
    microscope = order.items.get(source_currency="USD")
    assert microscope.unit_price == Decimal("95500") and microscope.exchange_rate == Decimal("95.5")

    with mock.patch("apps.orders.services.timezone.now", return_value=tomorrow()), \
            django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED)

    order.refresh_from_db()
    microscope.refresh_from_db()
    assert microscope.unit_price == Decimal("100000") and microscope.exchange_rate == Decimal("100")
    assert order.items.get(source_currency="RUB").unit_price == Decimal("48500")
    assert order.total_amount == Decimal("197000") and order.total_at_creation == Decimal("192500")
    assert invoice_notes(order) == ["Цены товаров в иностранной валюте пересчитаны в рубли по курсу ЦБ РФ на дату счёта."]


def test_manager_edits_before_confirmation(order, admin_user, django_capture_on_commit_callbacks):
    """Количество, цена (скидка), удаление, доставка — в истории; итог пересчитан."""
    loupe = order.items.get(source_currency="RUB")
    microscope = order.items.get(source_currency="USD")
    edit_order_items(order, [
        {"action": "quantity", "item_id": loupe.pk, "value": 3},
        {"action": "price", "item_id": microscope.pk, "value": "90000"},
        {"action": "delivery", "value": "1500"},
    ], admin_user)
    order.refresh_from_db()
    assert order.total_amount == Decimal("48500") * 3 + Decimal("90000") + Decimal("1500")
    assert order.total_at_creation == Decimal("192500")

    changes = list(order.changes.order_by("pk"))
    assert [c.action for c in changes] == ["quantity_changed", "price_changed", "delivery_added"]
    assert all(c.actor_user == admin_user for c in changes)
    price = changes[1].details
    assert (price["before"], price["after"], price["diff"], price["percent"]) == ("95500.00", "90000.00", "-5500.00", "-5.76")
    assert price["total_before"] == "241000.00" and price["total_after"] == "235500.00"

    # Цена менеджера при подтверждении по курсу не пересчитывается; доставка — отдельной строкой последней
    CurrencyRate.objects.create(currency="USD", date=timezone.localdate(tomorrow()), rate=Decimal("100"))
    with mock.patch("apps.orders.services.timezone.now", return_value=tomorrow()), \
            django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED)
    order.refresh_from_db()
    microscope.refresh_from_db()
    assert microscope.unit_price == Decimal("90000") and microscope.price_overridden
    lines = invoice_items(order)
    assert [(i.product_name, i.line_total) for i in lines][-1] == ("Доставка", Decimal("1500"))
    assert [i.kind for i in lines] == ["product", "product", "delivery"]
    assert order.total_amount == Decimal("237000")

    with pytest.raises(OrderEditError, match="только до подтверждения"):
        edit_order_items(order, [{"action": "quantity", "item_id": loupe.pk, "value": 1}], admin_user)


def test_edit_limits(order, admin_user):
    loupe = order.items.get(source_currency="RUB")
    microscope = order.items.get(source_currency="USD")
    edit_order_items(order, [{"action": "remove", "item_id": microscope.pk}], admin_user)
    with pytest.raises(OrderEditError, match="последнюю товарную позицию"):
        edit_order_items(order, [{"action": "remove", "item_id": loupe.pk}], admin_user)
    for bad in ({"action": "quantity", "item_id": loupe.pk, "value": 1000},
                {"action": "price", "item_id": loupe.pk, "value": "0"},
                {"action": "delivery", "value": "-1"}):
        with pytest.raises(OrderEditError):
            edit_order_items(order, [bad], admin_user)
    edit_order_items(order, [{"action": "delivery", "value": "700"}], admin_user)
    edit_order_items(order, [{"action": "delivery", "value": "900"}], admin_user)
    edit_order_items(order, [{"action": "delivery", "value": None}], admin_user)
    assert list(order.changes.order_by("pk").values_list("action", flat=True)) == [
        "item_removed", "delivery_added", "delivery_changed", "delivery_removed"]
    order.refresh_from_db()
    assert order.total_amount == Decimal("97000") and not order.items.filter(kind="delivery").exists()


# --- админка


class FormFields(HTMLParser):
    """Поля формы со страницы админки — чтобы отправить её так, как отправил бы браузер."""

    def __init__(self):
        super().__init__()
        self.data, self._select, self._textarea = {}, None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        name = a.get("name")
        if tag == "input" and name and a.get("type") not in ("submit", "button", "checkbox", "file"):
            self.data[name] = a.get("value", "")
        elif tag == "input" and name and a.get("type") == "checkbox" and "checked" in a:
            self.data[name] = "on"
        elif tag == "select" and name:
            self._select = name
            self.data.setdefault(name, "")
        elif tag == "option" and self._select and "selected" in a:
            self.data[self._select] = a.get("value", "")
        elif tag == "textarea" and name:
            self._textarea = name
            self.data[name] = ""

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None
        elif tag == "textarea":
            self._textarea = None

    def handle_data(self, data):
        if self._textarea:
            self.data[self._textarea] += data


def form_data(admin_client, url):
    parser = FormFields()
    parser.feed(admin_client.get(url).content.decode())
    return parser.data


def test_admin_edits_and_confirms_from_order_page(admin_client, order, django_capture_on_commit_callbacks):
    url = f"/admin/orders/order/{order.pk}/change/"
    page = admin_client.get(url).content.decode()
    assert 'name="_status_confirmed"' in page and 'name="_status_cancelled"' in page and 'name="_status_paid"' not in page
    assert 'name="status"' not in page  # статус — только для чтения

    data = form_data(admin_client, url)
    items = {data[f"items-{i}-id"]: i for i in range(2)}
    loupe = order.items.get(source_currency="RUB")
    data[f"items-{items[str(loupe.pk)]}-unit_price"] = "45000.00"
    data["delivery_price"] = "1200"
    data["_status_confirmed"] = "Подтвердить"
    with django_capture_on_commit_callbacks(execute=True):
        response = admin_client.post(url, data)
    assert response.status_code == 302, response.content.decode()[:2000]

    order.refresh_from_db()
    assert order.status == S.CONFIRMED and order.invoice
    assert list(order.changes.values_list("action", flat=True).order_by("pk")) == ["price_changed", "delivery_added"]
    assert order.total_amount == Decimal("45000") * 2 + Decimal("95500") + Decimal("1200")
    page = admin_client.get(url).content.decode()
    assert 'name="_status_paid"' in page and "Отправить счёт повторно" in page
    assert "цена за единицу 48 500 ₽ → 45 000 ₽ (−3 500 ₽, −7,22 %)" in page


def test_admin_bulk_confirm_reports_each_order(admin_client, order, client, products,
                                               django_capture_on_commit_callbacks):
    second = make_order(client, products, django_capture_on_commit_callbacks)
    Order.objects.filter(pk=second.pk).update(status=S.CANCELLED)
    with django_capture_on_commit_callbacks(execute=True):
        response = admin_client.post("/admin/orders/order/", {
            "action": "confirm_orders", "_selected_action": [order.pk, second.pk]}, follow=True)
    text = response.content.decode()
    assert f"Подтверждены: {order.number}" in text and f"Заказ № {second.number}: переход" in text
    assert Order.objects.get(pk=order.pk).status == S.CONFIRMED


# --- оплата по СБП: способ выбирает клиент, ссылку из банка вставляет владелец при подтверждении

SBP_LINK = "https://qr.nspk.ru/AS1A0012345?type=01&bank=100000000004&sum=19250000&cur=RUB"


@pytest.fixture
def sbp_order(client, products, dialog, django_capture_on_commit_callbacks):
    return make_order(client, products, django_capture_on_commit_callbacks, payment_method="sbp")


@pytest.mark.parametrize("buyer", [
    {},  # юрлицо
    {"buyer_type": "ip", "buyer_name": "Иванов Иван Иванович", "inn": "771234567859"},
    {"buyer_type": "individual", "buyer_name": "Иванов Иван Иванович", "inn": ""},
])
def test_any_buyer_can_choose_sbp(client, products, buyer, django_capture_on_commit_callbacks):
    order = make_order(client, products, django_capture_on_commit_callbacks, payment_method="sbp", **buyer)
    assert order.payment_method == Order.PaymentMethod.SBP and order.payment_link == ""


@pytest.mark.parametrize("method", ["online", "cash", "", None, 5])
def test_chat_order_rejects_disabled_payment_methods(client, products, method):
    """Карта выключена: заказ с ней не создаётся ни из чата, ни со страницы оформления."""
    add(client, products["loupe"])
    response = chat_order(client, payment_method=method)
    assert response.status_code == 400 and "способ оплаты" in response.json()["error"]
    assert not Order.objects.exists()


def test_checkout_accepts_sbp_and_rejects_card(client, products, django_capture_on_commit_callbacks):
    add(client, products["loupe"])
    body = {"contact_phone": "+7 999 000 00 01", "cart_version": version(client), "consent": True}
    rejected = post(client, "/cart/checkout/", {**body, "payment_method": "online"})
    assert rejected.status_code == 400 and "временно недоступен" in rejected.json()["error"]
    with django_capture_on_commit_callbacks(execute=True):
        data = post(client, "/cart/checkout/", {**body, "payment_method": "sbp"}).json()
    assert Order.objects.get(number=data["number"]).payment_method == Order.PaymentMethod.SBP


def test_sbp_order_is_not_confirmed_without_link(sbp_order):
    with pytest.raises(TransitionError, match="вставьте ссылку"):
        change_status(sbp_order, S.CONFIRMED)
    with pytest.raises(TransitionError, match="вставьте ссылку"):
        change_status(sbp_order, S.CONFIRMED, payment_link="   ")
    sbp_order.refresh_from_db()
    assert sbp_order.status == S.PENDING_CONFIRMATION and not Invoice.objects.exists()


@pytest.mark.parametrize("link", [
    "http://qr.nspk.ru/AS1A0012345", "qr.nspk.ru/AS1A0012345", "javascript:alert(1)", "https://",
    "https://qr.nspk.ru/AS1A 0012345", "https://localhost/pay", "https://qr.nspk.ru/" + "a" * 500,
])
def test_payment_link_must_be_a_clean_https_address(sbp_order, link):
    with pytest.raises(TransitionError):
        change_status(sbp_order, S.CONFIRMED, payment_link=link)
    assert Order.objects.get(pk=sbp_order.pk).status == S.PENDING_CONFIRMATION


def test_sbp_link_reaches_the_client_after_confirmation(client, dialog, sbp_order, channel,
                                                        django_capture_on_commit_callbacks):
    """Ссылка — там же, где счёт: «Мои заказы», карточка в чате и письмо; переход ведёт в банк."""
    order, pay = sbp_order, f"/cart/pay/{sbp_order.number}/"
    assert client.get(pay).status_code == 404
    listener = channel(dialog.pk)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED, payment_link=f"  {SBP_LINK}  ")

    order.refresh_from_db()
    assert order.status == S.CONFIRMED and order.payment_link == SBP_LINK and order.invoice
    event = next_published(listener)
    assert event["payload"] == {"number": order.number, "total": float(order.total_amount),
                                "invoice_url": f"/cart/invoice/{order.number}/", "pay_url": pay}
    response = client.get(pay)
    assert response.status_code == 302 and response["Location"] == SBP_LINK

    internal, personal = mail.outbox
    assert f"Оплатить по СБП: {SBP_LINK}" in personal.body and "Оплата: по СБП" in internal.body
    html = personal.alternatives[0][0]
    assert "Оплатить по СБП" in html and SBP_LINK.replace("&", "&amp;") in html


def test_sbp_link_is_private_and_disappears_after_payment(client, sbp_order, django_user_model,
                                                          django_capture_on_commit_callbacks):
    from django.test import Client

    pay = f"/cart/pay/{sbp_order.number}/"
    with django_capture_on_commit_callbacks(execute=True):
        change_status(sbp_order, S.CONFIRMED, payment_link=SBP_LINK)
    assert client.get(pay).status_code == 302
    assert Client().get(pay).status_code == 404  # чужой посетитель ссылку не получит

    # «Мои заказы» — у вошедшего покупателя: кнопка оплаты рядом со счётом
    user = django_user_model.objects.create_user("+79991112233", "pass-12345")
    Order.objects.filter(pk=sbp_order.pk).update(user=user)
    client.force_login(user)
    item = client.get("/cart/orders/").json()["items"][0]
    assert item["pay_url"] == pay and item["invoice_url"] == f"/cart/invoice/{sbp_order.number}/"

    with django_capture_on_commit_callbacks(execute=True):
        change_status(sbp_order, S.PAID)
    assert client.get(pay).status_code == 404
    assert client.get("/cart/orders/").json()["items"][0]["pay_url"] is None


def test_invoice_order_is_confirmed_without_link(client, dialog, order, django_capture_on_commit_callbacks):
    """Оплата по счёту — как раньше: ссылка не обязательна, без неё кнопки оплаты у клиента нет."""
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED, payment_link="  ")
    order.refresh_from_db()
    assert order.status == S.CONFIRMED and order.payment_link == "" and order.invoice
    assert client.get(f"/cart/pay/{order.number}/").status_code == 404
    card = Message.objects.get(conversation=order.conversation, event_type="order_confirmed")
    assert "pay_url" not in card.event_payload
    assert all("Оплатить по СБП" not in message.body for message in mail.outbox)


def test_invoice_order_gets_sbp_link_on_confirmation(client, dialog, order, django_capture_on_commit_callbacks):
    """Ссылку СБП можно дать к любому заказу: клиент выбрал счёт, а получил и счёт, и кнопку оплаты."""
    pay = f"/cart/pay/{order.number}/"
    mail.outbox.clear()
    with pytest.raises(TransitionError, match="https://"):
        change_status(order, S.CONFIRMED, payment_link="http://qr.nspk.ru/x")  # кривая ссылка не проходит молча
    with django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED, payment_link=SBP_LINK)
    order.refresh_from_db()
    assert order.status == S.CONFIRMED and order.payment_method == "invoice" and order.payment_link == SBP_LINK
    assert client.get(pay)["Location"] == SBP_LINK
    card = Message.objects.get(conversation=order.conversation, event_type="order_confirmed")
    assert card.event_payload["pay_url"] == pay
    internal, personal = mail.outbox
    assert f"Оплатить по СБП: {SBP_LINK}" in personal.body and personal.attachments


def test_sbp_link_is_added_to_confirmed_invoice_order_and_removed(client, dialog, order,
                                                                  django_capture_on_commit_callbacks):
    """К подтверждённому заказу по счёту ссылку добавляют позже и убирают — карточка в чате идёт следом."""
    pay = f"/cart/pay/{order.number}/"
    with django_capture_on_commit_callbacks(execute=True):
        change_status(order, S.CONFIRMED)
    card = Message.objects.get(conversation=order.conversation, event_type="order_confirmed")

    set_payment_link(order, SBP_LINK)
    card.refresh_from_db()
    assert client.get(pay)["Location"] == SBP_LINK and card.event_payload["pay_url"] == pay
    assert card.event_payload["invoice_url"] == f"/cart/invoice/{order.number}/"  # остальное в карточке на месте

    set_payment_link(order, "  ")
    card.refresh_from_db()
    assert Order.objects.get(pk=order.pk).payment_link == "" and "pay_url" not in card.event_payload
    assert client.get(pay).status_code == 404


def test_sbp_link_of_sbp_order_cannot_be_removed(sbp_order, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        change_status(sbp_order, S.CONFIRMED, payment_link=SBP_LINK)
    with pytest.raises(TransitionError, match="не убрать"):
        set_payment_link(sbp_order, "")
    assert Order.objects.get(pk=sbp_order.pk).payment_link == SBP_LINK


def test_sbp_link_can_be_replaced_until_paid(client, sbp_order, django_capture_on_commit_callbacks):
    with pytest.raises(TransitionError, match="подтверждённого"):
        set_payment_link(sbp_order, SBP_LINK)
    with django_capture_on_commit_callbacks(execute=True):
        change_status(sbp_order, S.CONFIRMED, payment_link=SBP_LINK)
    new = "https://qr.nspk.ru/BD2B0098765"
    set_payment_link(sbp_order, new)
    assert client.get(f"/cart/pay/{sbp_order.number}/")["Location"] == new
    with pytest.raises(TransitionError):
        set_payment_link(sbp_order, "http://qr.nspk.ru/x")
    with django_capture_on_commit_callbacks(execute=True):
        change_status(sbp_order, S.CANCELLED)
    with pytest.raises(TransitionError, match="подтверждённого"):
        set_payment_link(sbp_order, new)


def test_confirmation_total_shows_the_sum_for_the_bank_link(sbp_order, django_capture_on_commit_callbacks):
    """Сумма «к оплате» до подтверждения совпадает с суммой счёта после него — и при смене курса."""
    assert confirmation_total(sbp_order) == Decimal("192500")
    CurrencyRate.objects.create(currency="USD", date=timezone.localdate(tomorrow()), rate=Decimal("100"))
    preview = confirmation_total(sbp_order, timezone.localdate(tomorrow()))
    assert preview == Decimal("197000")
    assert Order.objects.get(pk=sbp_order.pk).total_amount == Decimal("192500")  # предпросмотр ничего не сохраняет

    with mock.patch("apps.orders.services.timezone.now", return_value=tomorrow()), \
            django_capture_on_commit_callbacks(execute=True):
        change_status(sbp_order, S.CONFIRMED, payment_link=SBP_LINK)
    assert Order.objects.get(pk=sbp_order.pk).total_amount == preview

    CurrencyRate.objects.all().delete()
    assert confirmation_total(sbp_order) is None  # нет курса — сумму панель не называет


def test_admin_confirms_sbp_order_with_link_from_order_page(admin_client, sbp_order,
                                                            django_capture_on_commit_callbacks):
    url = f"/admin/orders/order/{sbp_order.pk}/change/"
    data = form_data(admin_client, url)
    assert "payment_link" in data
    data["_status_confirmed"] = "Подтвердить"
    response = admin_client.post(url, data, follow=True)
    assert "вставьте ссылку" in response.content.decode()
    assert Order.objects.get(pk=sbp_order.pk).status == S.PENDING_CONFIRMATION

    data["payment_link"] = "http://qr.nspk.ru/x"
    # форма не принимает ссылку без https: заказ не сохраняется и не подтверждается
    assert "скопируйте её из банка целиком" in admin_client.post(url, data).content.decode()
    assert Order.objects.get(pk=sbp_order.pk).payment_link == ""

    data["payment_link"] = SBP_LINK
    with django_capture_on_commit_callbacks(execute=True):
        assert admin_client.post(url, data).status_code == 302
    sbp_order.refresh_from_db()
    assert sbp_order.status == S.CONFIRMED and sbp_order.payment_link == SBP_LINK


def test_admin_offers_optional_link_for_invoice_orders(admin_client, dialog, order,
                                                       django_capture_on_commit_callbacks):
    url = f"/admin/orders/order/{order.pk}/change/"
    data = form_data(admin_client, url)
    assert data["payment_link"] == "" and "Необязательно" in admin_client.get(url).content.decode()

    data["_status_confirmed"] = "Подтвердить"  # без ссылки заказ по счёту подтверждается, как раньше
    with django_capture_on_commit_callbacks(execute=True):
        assert admin_client.post(url, data).status_code == 302
    order.refresh_from_db()
    assert order.status == S.CONFIRMED and order.payment_link == ""

    # ссылку добавили уже после подтверждения: кнопка оплаты появилась и в карточке заказа в чате
    data = form_data(admin_client, url)
    data["payment_link"] = SBP_LINK
    assert admin_client.post(url, data).status_code == 302
    order.refresh_from_db()
    card = Message.objects.get(conversation=order.conversation, event_type="order_confirmed")
    assert order.payment_link == SBP_LINK and card.event_payload["pay_url"] == f"/cart/pay/{order.number}/"


def test_admin_keeps_link_of_confirmed_sbp_order(admin_client, sbp_order, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        change_status(sbp_order, S.CONFIRMED, payment_link=SBP_LINK)
    url = f"/admin/orders/order/{sbp_order.pk}/change/"
    data = form_data(admin_client, url)
    data["payment_link"] = ""
    assert "заменить, но не убрать" in admin_client.post(url, data).content.decode()
    assert Order.objects.get(pk=sbp_order.pk).payment_link == SBP_LINK
