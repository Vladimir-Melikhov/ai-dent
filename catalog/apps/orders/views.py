import logging
from decimal import Decimal

import redis
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.http import JsonResponse, FileResponse, Http404, HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.otp import redis_client
from apps.accounts.utils import get_client_ip, get_owner_filter, normalize_phone, parse_json_body
from apps.catalog.models import Product
from apps.catalog.mounts import mount_choices
from .models import MAX_ITEM_QUANTITY, CartItem, Order, OrderItem, OrderStatusHistory
from .services import (
    CartChanged, CartInvalid, cart_item_allowed, cart_lines, cart_total, cart_variant, cart_version,
    create_order_from_cart, has_foreign_currency, invoice_available, invoice_path, line_is_base, line_name,
    line_variant, pay_link_available,
    valid_inn,
)
from .emails import send_order_email
from .telegram import send_order_telegram

logger = logging.getLogger(__name__)

MAX_REQUISITES_LENGTH = 1000
# По счёту и по СБП (ссылку владелец вставляет при подтверждении). Оплата картой пока выключена:
# включить здесь, в checkout.html и в форме заказа в чате после интеграции провайдера (+ касса 54-ФЗ)
ENABLED_PAYMENT_METHODS = {Order.PaymentMethod.INVOICE, Order.PaymentMethod.SBP}

# Заказ шлёт письмо на указанный клиентом адрес и сообщение в Telegram: без лимита сайт можно
# превратить в рассылку спама с нашего ящика. Считаются только созданные заказы
ORDER_IP_LIMIT = 10     # заказов в час с одного IP
ORDER_OWNER_LIMIT = 5   # заказов в час от одной сессии или аккаунта
ORDER_LIMIT_TEXT = "Слишком много заказов подряд. Попробуйте через час или напишите нам"


def _order_limit_keys(request, owner) -> list[tuple[str, int]]:
    owner_key = f"u{owner['user'].pk}" if "user" in owner else f"s{owner['session'].pk}"
    return [(f"orders:ip:{get_client_ip(request)}", ORDER_IP_LIMIT), (f"orders:owner:{owner_key}", ORDER_OWNER_LIMIT)]


def _order_limit_reached(request, owner) -> bool:
    try:
        return any(int(redis_client.get(key) or 0) >= limit for key, limit in _order_limit_keys(request, owner))
    except redis.RedisError:
        logger.exception("Redis недоступен: лимит заказов не проверен")
        return False


def _count_order(request, owner) -> None:
    try:
        for key, _ in _order_limit_keys(request, owner):
            if redis_client.incr(key) == 1:
                redis_client.expire(key, 3600)
    except redis.RedisError:
        logger.exception("Redis недоступен: заказ не учтён в лимите")


def _bad_request(message):
    return JsonResponse({"error": message}, status=400)


def _parse_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@require_POST
def cart_add(request):
    data = parse_json_body(request)
    if data is None:
        return _bad_request("Некорректный запрос")
    product_id = _parse_int(data.get("product_id"))
    quantity = _parse_int(data.get("quantity", 1))
    if product_id is None:
        return _bad_request("product_id обязателен")
    if quantity is None or quantity <= 0 or quantity > MAX_ITEM_QUANTITY:
        return _bad_request("Некорректное количество")
    product = Product.objects.filter(id=product_id, is_active=True).first()
    if product is None:
        return JsonResponse({"error": "Товар не найден"}, status=404)
    # Правило допуска одно для витрины и агента; наличия на сайте нет, остаток не проверяется
    reason = cart_item_allowed(product)
    if reason:
        return _bad_request(f"Нельзя добавить в корзину: {reason}")

    owner = get_owner_filter(request, create=True)
    # Установка GREEN DENT: каждый набор вариантов — своя строка; без option_ids — базовый вариант
    variant, selected = cart_variant(product, data.get("option_ids"))
    item, created = CartItem.objects.get_or_create(
        **owner, product_id=product_id, variant=variant, defaults={"quantity": quantity, "selected_options": selected}
    )
    if not created:
        if item.quantity + quantity > MAX_ITEM_QUANTITY:
            return _bad_request(f"Максимум {MAX_ITEM_QUANTITY} шт. одного товара")
        item.quantity += quantity
        item.save()
    count = CartItem.objects.filter(**owner).count()
    return JsonResponse({"ok": True, "quantity": item.quantity, "count": count})


# «Подобрали для вас» в пустой корзине и избранном: товары с галочкой «Топ продаж» в админке; не отмечен ни один —
# эти три (решение владельца 2026-12-22: лупы 3.0, сканер Elite, установка S800; у SLT 3.0 Zumax нет фото — VisionX 3.0)
SUGGEST_FALLBACK = [
    "binokulyarnaya-lupa-ttl-visionx-30",
    "intraoralnyy-skaner-shining-3d-aoralscan-elite",
    "greenmed-s800-verhnyaya-podacha",
]


def cart_suggest(request):
    products = Product.objects.filter(is_active=True, price_rub__gt=0).select_related("category").prefetch_related("images")
    chosen = list(products.filter(is_top=True).order_by("category__parent__sort_order", "-priority", "name")[:8])
    if not chosen:
        found = {p.slug: p for p in products.filter(slug__in=SUGGEST_FALLBACK)}
        chosen = [found[slug] for slug in SUGGEST_FALLBACK if slug in found]
    items = []
    for p in chosen:
        image = p.images.all()[:1]
        items.append({"id": p.id, "slug": p.slug, "name": p.name, "category": p.category.name, "price": float(p.price_rub),
                      "image": image[0].image.url if image else None})
    return JsonResponse({"items": items})


def cart_list(request):
    lines = cart_lines(get_owner_filter(request))
    result = []
    for line in lines:
        p = line.item.product
        img = p.images.first()
        result.append({
            "id": line.item.id,
            "product_id": p.id,
            "name": line_name(p, line.options),  # у установки GREEN DENT — с вариантом в скобках
            "brand": p.brand.name,
            # Цена за единицу в рублях — по единой формуле, та же, что попадёт в заказ
            "price": float(line.unit_price) if line.unit_price is not None else None,
            "currency": p.currency,
            "quantity": line.item.quantity,
            "line_total": float(line.line_total) if line.line_total is not None else None,
            "image": img.image.url if img else None,
            "slug": p.slug,
            "loupe": p.loupe_data(),
            "mounts": mount_choices(p),  # крепление микроскопа для формы заказа; у остальных пусто
            # Установка GREEN DENT: выбранный вариант; у остальных товаров пусто
            "variant": line_variant(p, line.options),
            "option_ids": [o.id for o in line.options] if p.unit_variants else [],
            "base": line_is_base(p, line.options),
        })
    return JsonResponse({
        "items": result,
        "total": float(cart_total(lines)),
        "count": len(result),
        "version": cart_version(lines),
        "has_foreign_currency": has_foreign_currency(lines),
    })


@require_POST
def cart_update(request):
    data = parse_json_body(request)
    if data is None:
        return _bad_request("Некорректный запрос")
    item_id = _parse_int(data.get("item_id"))
    quantity = _parse_int(data.get("quantity", 1))
    # 0 — удалить позицию (так работает «−» в корзине), отрицательное — ошибка
    if item_id is None or quantity is None or quantity < 0 or quantity > MAX_ITEM_QUANTITY:
        return _bad_request("Некорректное количество")
    owner = get_owner_filter(request)
    item = CartItem.objects.filter(**owner, id=item_id).first() if owner else None
    if not item:
        return JsonResponse({"error": "Позиция не найдена"}, status=404)
    if quantity == 0:
        item.delete()
        return JsonResponse({"ok": True, "removed": True})
    item.quantity = quantity
    item.save()
    return JsonResponse({"ok": True, "quantity": item.quantity})


@require_POST
def cart_remove(request):
    data = parse_json_body(request)
    if data is None:
        return _bad_request("Некорректный запрос")
    item_id = _parse_int(data.get("item_id"))
    if item_id is None:
        return _bad_request("item_id обязателен")
    owner = get_owner_filter(request)
    item = CartItem.objects.filter(**owner, id=item_id).first() if owner else None
    if item:
        item.delete()
    return JsonResponse({"ok": True})


def cart_count(request):
    owner = get_owner_filter(request)
    if owner is None:
        return JsonResponse({"count": 0})
    count = CartItem.objects.filter(**owner).count()
    return JsonResponse({"count": count})


def _send_order_notifications(order_id):
    """Письмо и Telegram — после коммита заказа; ошибки не ломают оформление."""
    order = Order.objects.get(pk=order_id)
    try:
        send_order_email(order)
    except Exception:
        logger.exception("Заказ %s: ошибка отправки письма", order.number)
    try:
        send_order_telegram(order)
    except Exception:
        logger.exception("Заказ %s: ошибка отправки в Telegram", order.number)


@require_POST
@transaction.atomic
def checkout(request):
    data = parse_json_body(request)
    if data is None:
        return _bad_request("Некорректный запрос")

    def text(field, max_length):
        value = data.get(field)
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValidationError(field)
        value = value.strip()
        if len(value) > max_length:
            raise ValidationError(field)
        return value

    try:
        contact_name = text("contact_name", 255)
        contact_email = text("contact_email", 254)
        requisites = text("requisites", MAX_REQUISITES_LENGTH) or None
    except ValidationError:
        return _bad_request("Проверьте заполнение полей (реквизиты — до 1000 символов)")

    contact_phone = normalize_phone(data.get("contact_phone"))
    if not contact_phone:
        return _bad_request("Телефон обязателен")
    # Согласие на обработку ПДн — как у заказа из чата: без него заказ не создаётся, время сохраняется
    if data.get("consent") is not True:
        return _bad_request("Подтвердите согласие с политикой конфиденциальности и соглашением")

    if contact_email:
        try:
            validate_email(contact_email)
        except ValidationError:
            return _bad_request("Некорректный email")

    payment_method = data.get("payment_method", Order.PaymentMethod.INVOICE)
    if payment_method not in Order.PaymentMethod.values:
        return _bad_request("Неизвестный способ оплаты")
    if payment_method not in ENABLED_PAYMENT_METHODS:
        return _bad_request("Этот способ оплаты временно недоступен")

    owner = get_owner_filter(request)
    if owner is None:
        return _bad_request("Корзина пуста")
    version = data.get("cart_version")
    if not isinstance(version, str) or not version:
        return _bad_request("Обновите страницу и оформите заказ ещё раз")
    if _order_limit_reached(request, owner):
        return JsonResponse({"error": ORDER_LIMIT_TEXT}, status=429)
    try:
        order = create_order_from_cart(
            owner,
            {"contact_name": contact_name, "contact_phone": contact_phone, "contact_email": contact_email,
             "requisites": requisites, "payment_method": payment_method, "pd_consent_at": timezone.now()},
            Order.CreatedBy.CATALOG, version,
            actor_user=request.user if request.user.is_authenticated else None,
        )
    except CartChanged:
        return JsonResponse({"error": "cart_changed", "message": "Состав или цены изменились — проверьте заказ"},
                            status=409)
    except CartInvalid as error:
        return _bad_request(str(error))

    _count_order(request, owner)
    # Счёт выставляется при подтверждении менеджером, а не здесь
    # письмо и telegram — только после успешного коммита заказа
    transaction.on_commit(lambda: _send_order_notifications(order.pk))

    result = {"ok": True, "number": order.number, "total": float(order.total_amount)}

    # Онлайн-оплата — выключена до интеграции провайдера (ЮKassa / Т-Банк + чеки 54-ФЗ).
    # Чтобы включить: добавить ONLINE в ENABLED_PAYMENT_METHODS, вернуть вариант в checkout.html
    # и заменить заглушку в payment.py реальным созданием платежа.
    # if payment_method == Order.PaymentMethod.ONLINE:
    #     from .payment import create_payment_stub
    #     pay = create_payment_stub(order)
    #     result["pay_url"] = pay["pay_url"]

    return JsonResponse(result)


def orders_list(request):
    if not request.user.is_authenticated:
        return JsonResponse({"items": []})

    orders = (
        Order.objects.filter(user=request.user)
        .select_related("invoice")
        .prefetch_related("items")
        .order_by("-created_at")
    )
    result = []
    for o in orders:
        has_invoice = invoice_available(o)
        result.append({
            "number": o.number,
            "created_at": o.created_at.strftime("%d.%m.%Y"),
            "status": o.get_status_display(),
            # Код статуса — для цвета метки в карточке заказа; названия — первые товары заказа
            "status_code": o.status,
            "item_names": [i.product_name for i in o.items.all() if i.kind == OrderItem.Kind.PRODUCT][:3],
            "total": float(o.total_amount) if o.total_amount is not None else 0.0,
            "items_count": o.items.count(),
            "invoice_url": reverse("orders:invoice_download", args=[o.number]) if has_invoice else None,
            # Кнопка «Оплатить по СБП» — пока заказ подтверждён и не оплачен
            "pay_url": reverse("orders:pay", args=[o.number]) if pay_link_available(o) else None,
        })
    return JsonResponse({"items": result})


def _is_order_owner(request, order):
    if request.user.is_authenticated and order.user_id == request.user.id:
        return True
    session = getattr(request, "anon_session", None)
    return session is not None and order.session_id == session.pk


def invoice_download(request, number):
    order = Order.objects.filter(number=number).first()
    if not order or not _is_order_owner(request, order):
        raise Http404("Счёт не найден")
    # До подтверждения и у отменённого заказа счёта нет
    if not invoice_available(order):
        raise Http404("Счёт не найден")
    return FileResponse(
        open(invoice_path(order.invoice), "rb"),
        content_type="application/pdf",
        as_attachment=True,
        filename=f"schet-{number}.pdf",
    )


def pay(request, number):
    """Переход к оплате по СБП: ведёт владельца заказа на ссылку из банка, пока заказ ждёт оплату."""
    order = Order.objects.filter(number=number).first()
    if not order or not _is_order_owner(request, order) or not pay_link_available(order):
        raise Http404("Ссылка на оплату не найдена")
    return HttpResponseRedirect(order.payment_link)


# --- заказ из чата: данные покупателя идут в Django и в модель не попадают

CHAT_ORDER_LIMITS = {
    "company_name": 255, "buyer_name": 255, "contact_name": 255, "contact_email": 254,
    "delivery_city": 255, "delivery_address": 1000, "comment": 2000, "inn": 12,
}


class FormError(Exception):
    pass


def _inn_error(inn: str, length: int, whose: str) -> str:
    # Длина верная, но не сходится контрольная цифра — «10 цифр» клиента только запутает
    if len(inn) == length and inn.isdigit():
        return f"ИНН {whose} не проходит проверку — проверьте цифры"
    return f"ИНН {whose} — {length} цифр"


def _chat_order_data(data: dict) -> dict:
    """Поля покупателя по типу; ошибка — текст для клиента."""
    values = {}
    for field, limit in CHAT_ORDER_LIMITS.items():
        value = data.get(field)
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise FormError("Проверьте заполнение полей")
        value = " ".join(value.split()) if field not in ("delivery_address", "comment") else value.strip()
        if len(value) > limit:
            raise FormError("Слишком длинное значение — сократите текст")
        values[field] = value

    buyer_type = data.get("buyer_type")
    if buyer_type not in Order.BuyerType.values:
        raise FormError("Выберите тип покупателя")
    inn = values["inn"]
    if buyer_type == Order.BuyerType.LEGAL:
        if not values["company_name"]:
            raise FormError("Укажите название организации")
        if not valid_inn(inn, 10):
            raise FormError(_inn_error(inn, 10, "организации"))
        if not values["contact_name"]:
            raise FormError("Укажите контактное лицо")
        values["buyer_name"] = ""
    else:
        if not values["buyer_name"]:
            raise FormError("Укажите ФИО")
        if buyer_type == Order.BuyerType.IP:
            if not valid_inn(inn, 12):
                raise FormError(_inn_error(inn, 12, "ИП"))
        else:
            inn = ""
        values["company_name"] = ""
        # Для ИП и физлица контактное лицо — сам покупатель
        values["contact_name"] = values["buyer_name"]
    values["inn"] = inn

    phone = normalize_phone(data.get("contact_phone"))
    if not phone:
        raise FormError("Введите телефон в формате +7 999 123 45 67")
    if values["contact_email"]:
        try:
            validate_email(values["contact_email"])
        except ValidationError:
            raise FormError("Некорректный email") from None
    if not values["delivery_city"]:
        raise FormError("Укажите город доставки")
    if data.get("consent") is not True:
        raise FormError("Подтвердите согласие на обработку персональных данных")
    # Способ оплаты — любой включённый для любого покупателя; форма без этого поля — по счёту
    payment_method = data.get("payment_method", Order.PaymentMethod.INVOICE)
    if payment_method not in ENABLED_PAYMENT_METHODS:
        raise FormError("Выберите способ оплаты: по счёту или по СБП")
    return {
        **values, "buyer_type": buyer_type, "contact_phone": phone, "pd_consent_at": timezone.now(),
        "payment_method": payment_method,
    }


@require_POST
@transaction.atomic
def chat_order(request):
    """Заказ из формы в чате: статус pending_confirmation, created_by = ai, связь с диалогом."""
    from apps.chat.models import Message
    from apps.chat.services import add_event, current_conversation

    data = parse_json_body(request)
    if data is None:
        return _bad_request("Некорректный запрос")
    try:
        fields = _chat_order_data(data)
    except FormError as error:
        return _bad_request(str(error))
    version = data.get("cart_version")
    owner = get_owner_filter(request)
    if owner is None:
        return _bad_request("Корзина пуста")
    if not isinstance(version, str) or not version:
        return _bad_request("Обновите форму и оформите заказ ещё раз")
    if _order_limit_reached(request, owner):
        return JsonResponse({"error": ORDER_LIMIT_TEXT}, status=429)

    conversation = current_conversation(owner)
    try:
        order = create_order_from_cart(
            owner, fields, Order.CreatedBy.AI, version, conversation=conversation, loupe=data.get("loupe") or {},
            mounts=data.get("mounts") if isinstance(data.get("mounts"), dict) else {},  # из чата крепление обязательно
            actor=OrderStatusHistory.Actor.AI, actor_user=request.user if request.user.is_authenticated else None,
        )
    except CartChanged:
        return JsonResponse({"error": "cart_changed", "message": "Состав или цены изменились — проверьте заказ"},
                            status=409)
    except CartInvalid as error:
        return _bad_request(str(error))

    _count_order(request, owner)
    if conversation:
        # В диалог — только номер и сумма: данные покупателя модели не нужны
        add_event(conversation, Message.EventType.ORDER_CREATED,
                  {"number": order.number, "total": float(order.total_amount)}, content=f"Заказ № {order.number}")
    transaction.on_commit(lambda: _send_order_notifications(order.pk))
    return JsonResponse({"ok": True, "number": order.number, "total": float(order.total_amount)})
