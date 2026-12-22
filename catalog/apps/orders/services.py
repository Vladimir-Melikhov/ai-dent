"""Сервисный слой заказов: единая формула цены, правило допуска, версия корзины,
создание заказа, смена статуса, счёт при подтверждении, правка состава менеджером."""

import hashlib
import logging
import os
import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from apps.catalog.currency import rate_on, to_rub
from apps.catalog.models import Product, ProductOption
from apps.catalog import variants
from apps.catalog.mounts import mount_choices, with_mount
from .models import MAX_ITEM_QUANTITY, CartItem, Invoice, Order, OrderChange, OrderItem, OrderStatusHistory

logger = logging.getLogger(__name__)


class CartChanged(Exception):
    """Состав или цены корзины изменились после показа формы — заказ не создаётся (409)."""


class CartInvalid(Exception):
    """В корзине позиция, которую нельзя заказать — текст для клиента."""


def cart_item_allowed(product: Product) -> str | None:
    """Правило допуска — одно для витрины и агента: товар активен и у него есть цена в рублях больше нуля.

    Наличия на сайте нет, остаток не проверяется. Количество 1–999 закреплено в БД.
    """
    if not product.is_active:
        return "товар больше недоступен"
    if product.price_rub is None or product.price_rub <= 0:
        return "цена по запросу — оставьте заявку менеджеру"
    return None


def cart_variant(product, wanted) -> tuple[str, dict]:
    """Варианты установки GREEN DENT для строки корзины: метка строки и selected_options.

    Без галочки у товара — пусто, как раньше: одна строка на товар, опции не выбираются."""
    if not product.unit_variants:
        return "", {}
    chosen = variants.pick(list(product.options.all()), wanted)
    return variants.key(chosen), ({"option_ids": [o.id for o in chosen]} if chosen else {})


def line_variant(product, options) -> str:
    """Подпись варианта строки корзины: «верхняя подача, мягкая обивка»; не установка GREEN DENT — пусто."""
    return variants.label(options) if product.unit_variants else ""


def line_name(product, options) -> str:
    """Название строки корзины: у установки GREEN DENT — с вариантом в скобках, как потом в заказе и счёте."""
    return variants.with_variant(product.name, options) if product.unit_variants else product.name


def line_is_base(product, options) -> bool:
    """Строка с базовым вариантом (её показывает кнопка «В корзину» в каталоге); у остальных товаров — всегда."""
    return not product.unit_variants or variants.is_base(list(product.options.all()), options)


def option_ids(selected_options) -> list[int]:
    ids = (selected_options or {}).get("option_ids") if isinstance(selected_options, dict) else None
    return [int(i) for i in ids or [] if str(i).isdigit()]


def unit_price_rub(item: CartItem, options: list[ProductOption] | None = None) -> Decimal | None:
    """Единая формула: price_rub товара + доплаты опций по тому же курсу, до копеек.

    Без опций равна price_rub — поэтому корзина в Django и ответы агента дают одни и те же числа.
    """
    product = item.product
    if product.price_rub is None:
        return None
    if options is None:
        ids = option_ids(item.selected_options)
        options = list(ProductOption.objects.filter(product=product, id__in=ids)) if ids else []
    if not options:
        return product.price_rub
    rate = rate_on(product.currency)
    return product.price_rub + sum((to_rub(o.price_delta, rate) for o in options), Decimal(0))


@dataclass
class CartLine:
    item: CartItem
    unit_price: Decimal | None
    options: list[ProductOption]

    @property
    def line_total(self) -> Decimal | None:
        return self.unit_price * self.item.quantity if self.unit_price is not None else None


def cart_lines(owner) -> list[CartLine]:
    if owner is None:
        return []
    items = (
        CartItem.objects.filter(**owner)
        .select_related("product", "product__brand", "product__category")
        .order_by("-created_at", "-id")
    )
    lines = []
    for item in items:
        ids = option_ids(item.selected_options)
        options = list(ProductOption.objects.filter(product=item.product, id__in=ids)) if ids else []
        lines.append(CartLine(item, unit_price_rub(item, options), options))
    return lines


def cart_total(lines: list[CartLine]) -> Decimal:
    return sum((line.line_total or Decimal(0) for line in lines), Decimal(0))


def cart_version(lines: list[CartLine]) -> str:
    """Отпечаток состава и цен: форма отправляет его обратно, расхождение — 409."""
    parts = sorted(f"{l.item.id}:{l.item.product_id}:{l.item.quantity}:{l.unit_price}" for l in lines)
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def has_foreign_currency(lines: list[CartLine]) -> bool:
    return any(line.item.product.currency != Product.Currency.RUB for line in lines)


def loupe_selection(product, config) -> dict | None:
    """Параметры бинокулярной лупы из формы заказа: проверка по данным товара и строки для заказа.

    Не лупа — None. «Уточнит менеджер» (later) допустимо вместо выбора; иначе нужны увеличение,
    рабочее расстояние и, у индивидуальных, межзрачковое расстояние.
    """
    data = product.loupe_data()
    if data is None:
        return None
    config = config if isinstance(config, dict) else {}
    zero = "0"
    if config.get("later") is True:
        return {"summary": "параметры лупы уточнит менеджер",
                "options": [{"name": "Параметры лупы", "value": "уточнит менеджер", "price_delta": zero}]}
    zoom, distance = str(config.get("zoom") or ""), str(config.get("distance") or "")
    ipd = " ".join(str(config.get("ipd") or "").split())[:40]
    frames = data["frames"]
    frame = str(config.get("frame") or "") if len(frames) > 1 else (frames[0] if frames else "")
    if zoom not in [o["zoom"] for o in data["options"]]:
        raise CartInvalid(f"{product.name}: выберите увеличение или отметьте, что параметры уточнит менеджер")
    distance_skipped = config.get("distance_skip") is True  # «Пропустить»: рабочее расстояние уточнит менеджер
    if distance_skipped:
        distance = ""
    elif data["distances"] and distance not in data["distances"]:
        raise CartInvalid(f"{product.name}: выберите рабочее расстояние")
    if len(frames) > 1 and frame not in frames:
        raise CartInvalid(f"{product.name}: выберите оправу")
    ipds = data["ipds"]
    ipd_skipped = config.get("ipd_skip") is True and len(ipds) != 1  # «Пропустить»: межзрачковое уточнит менеджер
    if ipd_skipped:
        ipd = ""
    elif len(ipds) > 1 and ipd not in ipds:
        raise CartInvalid(f"{product.name}: выберите межзрачковое расстояние")
    if len(ipds) == 1:
        ipd = ipds[0]
    if data["ask_ipd"] and not ipds and not ipd and not ipd_skipped:
        raise CartInvalid(f"{product.name}: укажите межзрачковое расстояние или отметьте, что уточнит менеджер")
    options = [{"name": "Увеличение", "value": zoom, "price_delta": zero}]
    if distance:
        options.append({"name": "Рабочее расстояние", "value": distance, "price_delta": zero})
    elif distance_skipped and data["distances"]:
        options.append({"name": "Рабочее расстояние", "value": "уточнит менеджер", "price_delta": zero})
    if frame:
        options.append({"name": "Оправа", "value": frame, "price_delta": zero})
    if ipd:
        options.append({"name": "Межзрачковое расстояние", "value": ipd, "price_delta": zero})
    elif ipd_skipped and data["ask_ipd"]:
        options.append({"name": "Межзрачковое расстояние", "value": "уточнит менеджер", "price_delta": zero})
    return {"summary": ", ".join(o["value"] if o["name"] == "Увеличение" else f"{o['name'].lower()} {o['value']}"
                                 for o in options), "options": options}


def mount_rows(product, quantity: int, picked) -> list[tuple[str, int]]:
    """Крепление микроскопов из формы: [крепление каждой штуки] → строки заказа «крепление, количество».

    Чужое или не микроскоп — строка без крепления. Заказ из чата без крепления не принимает create_order_from_cart;
    с витрины (/checkout/) крепления нет — его уточнит менеджер."""
    choices = mount_choices(product)
    picked = picked[:quantity] if choices and isinstance(picked, list) else []
    rows: dict[str, int] = {}
    for mount in picked + [""] * (quantity - len(picked)):
        mount = mount if isinstance(mount, str) and mount in choices else ""
        rows[mount] = rows.get(mount, 0) + 1
    return list(rows.items())


@transaction.atomic
def create_order_from_cart(owner, data: dict, created_by: str, version: str, *, conversation=None, loupe=None, mounts=None,
                           actor=OrderStatusHistory.Actor.CUSTOMER, actor_user=None) -> Order:
    """Общая для /checkout/ и чата. Счёт здесь не создаётся."""
    lines = cart_lines(owner)
    if not lines:
        raise CartInvalid("Корзина пуста")
    if version != cart_version(lines):
        raise CartChanged()
    for line in lines:
        reason = cart_item_allowed(line.item.product)
        if reason:
            raise CartInvalid(f"{line.item.product.name}: {reason}")
        if not 1 <= line.item.quantity <= MAX_ITEM_QUANTITY:
            raise CartInvalid(f"{line.item.product.name}: некорректное количество")
        # Заказ из чата: крепление каждого микроскопа клиент выбирает сам — без него заказ и счёт не делаем
        if mounts is not None and mount_choices(line.item.product) and any(
                not mount for mount, _ in mount_rows(line.item.product, line.item.quantity,
                                                     mounts.get(str(line.item.product_id)))):
            raise CartInvalid(f"Выберите крепление: {line.item.product.name}")

    # Параметры лупы из формы в чате (loupe=None — заказ с витрины: параметры уточняет менеджер)
    loupe_lines = {line.item.id: loupe_selection(line.item.product, (loupe or {}).get(str(line.item.product_id)))
                   for line in lines} if loupe is not None else {}

    order = Order.objects.create(
        **owner, status=Order.Status.PENDING_CONFIRMATION, payment_status=Order.PaymentStatus.NONE,
        # Временный уникальный номер до получения id: пустые номера двух одновременных заказов конфликтуют
        currency="RUB", created_by=created_by, number=f"tmp-{uuid.uuid4().hex}", conversation=conversation, **data,
    )
    order.number = f"AD-{timezone.now():%Y%m%d}-{order.id:04d}"

    total = Decimal(0)
    today = timezone.localdate()
    for line in lines:
        product = line.item.product
        foreign = product.currency != Product.Currency.RUB
        total += line.line_total
        chosen = loupe_lines.get(line.item.id)
        # Установка GREEN DENT: вариант — в названии строки, как крепление у микроскопа
        title = line_name(product, line.options)
        # Одинаковые микроскопы с разным креплением — отдельные строки заказа и счёта, цена та же
        for mount, quantity in mount_rows(product, line.item.quantity, (mounts or {}).get(str(product.id))):
            name = f"{product.name} ({chosen['summary']})" if chosen else with_mount(title, mount)
            OrderItem.objects.create(
                order=order, product=product, product_name=name,
                unit_price=line.unit_price, quantity=quantity, line_total=line.unit_price * quantity,
                selected_options=[
                    {"id": o.id, "name": o.name, "value": o.value, "price_delta": str(o.price_delta)} for o in line.options
                ] + (chosen["options"] if chosen else [])
                + ([{"name": "Крепление", "value": mount, "price_delta": "0"}] if mount else []),
                source_price=product.price, source_currency=product.currency,
                exchange_rate=rate_on(product.currency, today) if foreign else None,
            )
    order.total_amount = total
    order.total_at_creation = total
    order.save()

    OrderStatusHistory.objects.create(
        order=order, from_status=Order.Status.DRAFT, to_status=Order.Status.PENDING_CONFIRMATION,
        actor=actor, actor_user=actor_user,
    )
    CartItem.objects.filter(**owner).delete()
    return order


# --- ИНН покупателя

INN10 = [2, 4, 10, 3, 5, 9, 4, 6, 8]
INN12_1 = [7, 2, 4, 10, 3, 5, 9, 4, 6, 8]
INN12_2 = [3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8]


def valid_inn(inn: str, length: int) -> bool:
    """Контрольная сумма ИНН: 10 цифр — юрлицо, 12 — ИП."""
    if len(inn) != length or not inn.isdigit():
        return False
    digits = [int(c) for c in inn]

    def check(coefficients):
        return sum(c * d for c, d in zip(coefficients, digits)) % 11 % 10

    if length == 10:
        return check(INN10) == digits[9]
    return check(INN12_1) == digits[10] and check(INN12_2) == digits[11]


# --- статусы

S = Order.Status
TRANSITIONS = {
    S.PENDING_CONFIRMATION: {S.CONFIRMED, S.CANCELLED},
    S.CONFIRMED: {S.PAID, S.CANCELLED},
}


class TransitionError(Exception):
    """Переход запрещён или невозможен — текст для менеджера."""


class InvoiceError(Exception):
    """PDF счёта не сформировался — подтверждение откатывается."""


def allowed_transitions(order) -> set[str]:
    return TRANSITIONS.get(order.status, set())


def invoice_path(invoice) -> str:
    return os.path.join(settings.MEDIA_ROOT, invoice.pdf_path) if invoice and invoice.pdf_path else ""


def invoice_available(order) -> bool:
    """Одно правило для скачивания, «Моих заказов» и чата: подтверждён или оплачен — счёт есть;
    старый счёт, выставленный при оформлении, продолжает выдаваться, пока заказ ждёт подтверждения; у отменённого — нет."""
    invoice = getattr(order, "invoice", None)
    if invoice is None or not os.path.exists(invoice_path(invoice) or "/nonexistent"):
        return False
    if order.status in (S.CONFIRMED, S.PAID):
        return True
    return invoice.legacy and order.status == S.PENDING_CONFIRMATION


def order_total(order) -> Decimal:
    return sum((item.line_total for item in order.items.all()), Decimal(0))


def _foreign_items(order):
    """Валютные товары, которые пересчитываются при подтверждении: без доставки и без цены менеджера."""
    return order.items.filter(kind=OrderItem.Kind.PRODUCT, price_overridden=False).exclude(source_currency__in=["", "RUB"])


def _foreign_unit_price(item, date) -> tuple[Decimal, Decimal]:
    """Цена за единицу в рублях по курсу ЦБ на дату и сам курс."""
    rate = rate_on(item.source_currency, date)
    if rate is None or item.source_price is None:
        raise TransitionError(f"Нет курса {item.source_currency} — обновите курсы ЦБ и повторите")
    options = item.selected_options if isinstance(item.selected_options, list) else []
    unit = to_rub(item.source_price, rate) + sum(
        (to_rub(Decimal(str(o.get("price_delta", 0))), rate) for o in options), Decimal(0)
    )
    return unit, rate


def recalc_foreign_items(order, date) -> None:
    """Пересчёт валютных товаров по курсу ЦБ на дату подтверждения.

    Доставка и позиции с ценой менеджера не пересчитываются; total_at_creation не меняется.
    """
    for item in _foreign_items(order):
        unit, rate = _foreign_unit_price(item, date)
        item.unit_price = unit
        item.line_total = unit * item.quantity
        item.exchange_rate = rate
        item.save(update_fields=["unit_price", "line_total", "exchange_rate"])
    order.total_amount = order_total(order)


def confirmation_total(order, date=None) -> Decimal | None:
    """Сумма, которая попадёт в счёт, если подтвердить заказ в эту дату (по умолчанию сегодня).

    На неё владелец создаёт ссылку СБП в банке до подтверждения. None — нет курса валюты.
    """
    date = date or timezone.localdate()
    foreign = {item.pk: item for item in _foreign_items(order)}
    total = Decimal(0)
    for item in order.items.all():
        if item.pk in foreign:
            try:
                unit, _ = _foreign_unit_price(item, date)
            except TransitionError:
                return None
            total += unit * item.quantity
        else:
            total += item.line_total
    return total


def issue_invoice(order, issued_at) -> Invoice:
    """Счёт с датой подтверждения; старый счёт перевыпускается, отметка legacy снимается."""
    from .invoice import generate_invoice_pdf

    try:
        path = generate_invoice_pdf(order, issued_at)
    except Exception as error:
        raise InvoiceError(str(error) or error.__class__.__name__) from error
    invoice, _ = Invoice.objects.update_or_create(order=order, defaults={
        "number": f"INV-{order.number}", "pdf_path": path, "issued_at": issued_at,
        "legacy": False, "emailed_at": None,
    })
    return invoice


def invoice_url(order) -> str:
    # urlconf сайта явно: из панели (свой хост и urlconf) ссылка на счёт всё равно ведёт на сайт
    return reverse("orders:invoice_download", args=[order.number], urlconf=settings.ROOT_URLCONF)


# --- оплата по СБП: ссылку владелец создаёт в банке, сайт только показывает её клиенту

PAYMENT_LINK_MAX = 500


def clean_payment_link(raw) -> str:
    """Ссылка из банка: только https и без пробелов. Ошибка — текст для владельца."""
    link = (raw or "").strip()
    if not link:
        raise TransitionError("Вставьте ссылку на оплату по СБП из банка")
    parts = urlsplit(link)
    bad_chars = any(ch.isspace() or ord(ch) < 32 for ch in link)
    if parts.scheme != "https" or not parts.hostname or "." not in parts.hostname or bad_chars or "\\" in link:
        raise TransitionError("Ссылка на оплату должна начинаться с https:// — скопируйте её из банка целиком")
    if len(link) > PAYMENT_LINK_MAX:
        raise TransitionError(f"Ссылка на оплату длиннее {PAYMENT_LINK_MAX} символов — проверьте, что скопирована только она")
    return link


def sbp_chosen(order) -> bool:
    """Клиент сам выбрал СБП — такому заказу ссылка обязательна; остальным её добавляют по желанию."""
    return order.payment_method == Order.PaymentMethod.SBP


def pay_link_available(order) -> bool:
    """Одно правило для «Моих заказов», чата, письма и перехода к оплате: ссылка видна, пока заказ ждёт оплату.
    От способа оплаты не зависит: ссылку СБП можно дать и к заказу по счёту."""
    return bool(order.payment_link) and order.status == S.CONFIRMED


def pay_url(order) -> str:
    # Через сайт, а не прямо в банк: ссылка в чате и «Моих заказах» остаётся одной, даже если владелец её заменит
    return reverse("orders:pay", args=[order.number], urlconf=settings.ROOT_URLCONF)


@transaction.atomic
def set_payment_link(order, raw) -> Order:
    """Добавить, заменить или убрать ссылку у подтверждённого заказа.
    Убрать (пустое значение) можно только там, где клиент не выбирал СБП."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status != S.CONFIRMED:
        raise TransitionError(f"Заказ № {order.number}: ссылку меняют только у подтверждённого неоплаченного заказа")
    link = (raw or "").strip()
    if not link and sbp_chosen(order):
        raise TransitionError(f"Заказ № {order.number}: клиент выбрал оплату по СБП — ссылку можно заменить, но не убрать")
    order.payment_link = clean_payment_link(link) if link else ""
    order.save(update_fields=["payment_link", "updated_at"])
    sync_pay_card(order)
    return order


def sync_pay_card(order) -> None:
    """Карточка «Заказ подтверждён» в чате: кнопка оплаты появляется и пропадает вместе со ссылкой в заказе."""
    from apps.chat.models import Message

    if not order.conversation_id:
        return
    card = Message.objects.filter(
        conversation_id=order.conversation_id, event_type=Message.EventType.ORDER_CONFIRMED,
        event_payload__number=order.number,
    ).order_by("-pk").first()
    if card is None:
        return
    payload = dict(card.event_payload or {})
    if pay_link_available(order):
        payload["pay_url"] = pay_url(order)
    elif payload.get("pay_url") == pay_url(order):
        del payload["pay_url"]
    if payload != card.event_payload:
        card.event_payload = payload
        card.save(update_fields=["event_payload"])


EVENT_TEXT = {
    S.CONFIRMED: "Заказ № {} подтверждён",
    S.PAID: "Заказ № {} оплачен",
    S.CANCELLED: "Заказ № {} отменён",
}


def _status_event(order, to_status) -> None:
    """Системная карточка в диалоге: номер, сумма, ссылка на счёт — без ПДн; хода агента нет."""
    from apps.chat.models import Message
    from apps.chat.services import add_event

    event_type = {S.CONFIRMED: Message.EventType.ORDER_CONFIRMED, S.PAID: Message.EventType.ORDER_PAID,
                  S.CANCELLED: Message.EventType.ORDER_CANCELLED}[to_status]
    payload = {"number": order.number, "total": float(order.total_amount or 0)}
    if to_status == S.CONFIRMED:
        payload["invoice_url"] = invoice_url(order)
        # счёт выставил владелец в панели, а не клиент оформил заказ на сайте — в чате текст другой
        if order.status_history.filter(from_status=S.DRAFT, actor=OrderStatusHistory.Actor.DIRECTOR).exists():
            payload["issued"] = True
        if pay_link_available(order):
            payload["pay_url"] = pay_url(order)
        elif settings.PAYMENT_LINK_ENABLED:
            from .payment import create_payment_stub
            payload["pay_url"] = create_payment_stub(order)["pay_url"]
    add_event(order.conversation, event_type, payload, content=EVENT_TEXT[to_status].format(order.number))


@transaction.atomic
def _change_status(order_id, to_status, actor, actor_user, payment_link=None) -> Order:
    order = Order.objects.select_for_update().get(pk=order_id)
    if to_status not in allowed_transitions(order):
        raise TransitionError(
            f"Заказ № {order.number}: переход «{order.get_status_display()}» → «{S(to_status).label}» не разрешён"
        )
    from_status = order.status
    now = timezone.now()
    if to_status == S.CONFIRMED:
        if not order.items.filter(kind=OrderItem.Kind.PRODUCT).exists():
            raise TransitionError(f"Заказ № {order.number}: в заказе нет товаров — его можно только отменить")
        # Ссылку СБП можно дать к любому заказу; обязательна она только там, где клиент сам выбрал СБП
        if payment_link is not None and payment_link.strip():
            order.payment_link = clean_payment_link(payment_link)
        if sbp_chosen(order) and not order.payment_link:
            raise TransitionError(
                f"Заказ № {order.number}: оплата по СБП — вставьте ссылку на оплату из банка, без неё заказ не подтверждается"
            )
        recalc_foreign_items(order, timezone.localdate(now))
        order.confirmed_at = now
        order.payment_status = Order.PaymentStatus.AWAITING
    elif to_status == S.PAID:
        order.paid_at = now
        order.payment_status = Order.PaymentStatus.PAID
    order.status = to_status
    order.save()
    OrderStatusHistory.objects.create(
        order=order, from_status=from_status, to_status=to_status, actor=actor, actor_user=actor_user,
    )
    if to_status == S.CONFIRMED:
        # Правило для остального кода: у заказа в confirmed или paid счёт есть всегда
        issue_invoice(order, now)
    if order.conversation_id:
        _status_event(order, to_status)

    from .notifications import notify_status
    transaction.on_commit(lambda: notify_status(order.pk, to_status))
    return order


def change_status(order, to_status, actor=OrderStatusHistory.Actor.MANAGER, actor_user=None, payment_link=None) -> Order:
    """Единственный путь смены статуса. Сбой PDF откатывает подтверждение целиком.

    payment_link — ссылка СБП из окна подтверждения; пусто или None — остаётся та, что уже есть в заказе.
    """
    try:
        return _change_status(order.pk, to_status, actor, actor_user, payment_link)
    except InvoiceError as error:
        logger.exception("Заказ %s: счёт не сформирован, заказ не подтверждён", order.number)
        from .telegram import send_telegram
        send_telegram(f"Не удалось сформировать счёт по заказу № {order.number}")
        raise InvoiceError(f"Счёт не сформирован, заказ не подтверждён: {error}") from error


# --- правка состава до подтверждения

class OrderEditError(Exception):
    """Правка не разрешена — текст для менеджера."""


def rub_text(value) -> str:
    text = f"{Decimal(value):,.2f}".replace(",", " ")
    return (text[:-3] if text.endswith(".00") else text.replace(".", ",")) + " ₽"


def _percent(before: Decimal, after: Decimal) -> str:
    if not before:
        return ""
    return str(((after - before) / before * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


@transaction.atomic
def edit_order_items(order, changes: list[dict], actor_user=None) -> Order:
    """Правки менеджера в одной транзакции; каждая — запись в OrderChange, итог пересчитывается.

    changes: {"action": "quantity"|"price"|"remove", "item_id", "value"} и {"action": "delivery", "value": сумма|None}.
    """
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status != S.PENDING_CONFIRMATION:
        raise OrderEditError("Состав заказа можно менять только до подтверждения")
    A = OrderChange.Action

    def log(action, details, total_before):
        order.total_amount = order_total(order)
        OrderChange.objects.create(order=order, actor_user=actor_user, action=action, details={
            **details, "total_before": str(total_before), "total_after": str(order.total_amount),
        })

    for change in changes:
        total_before = order_total(order)
        action = change["action"]
        if action == "delivery":
            delivery = order.items.filter(kind=OrderItem.Kind.DELIVERY).first()
            value = change.get("value")
            if value is None:
                if delivery:
                    before = delivery.line_total
                    delivery.delete()
                    log(A.DELIVERY_REMOVED, {"item": "Доставка", "before": str(before), "after": None,
                                             "diff": str(-before)}, total_before)
                continue
            value = Decimal(value).quantize(Decimal("0.01"))
            if value < 0:
                raise OrderEditError("Сумма доставки не может быть отрицательной")
            if delivery is None:
                OrderItem.objects.create(order=order, kind=OrderItem.Kind.DELIVERY, product_name="Доставка",
                                         quantity=1, unit_price=value, line_total=value)
                log(A.DELIVERY_ADDED, {"item": "Доставка", "before": None, "after": str(value), "diff": str(value)},
                    total_before)
            elif delivery.unit_price != value:
                before = delivery.unit_price
                delivery.unit_price = delivery.line_total = value
                delivery.save(update_fields=["unit_price", "line_total"])
                log(A.DELIVERY_CHANGED, {"item": "Доставка", "before": str(before), "after": str(value),
                                         "diff": str(value - before)}, total_before)
            continue

        item = order.items.filter(pk=change["item_id"], kind=OrderItem.Kind.PRODUCT).first()
        if item is None:
            raise OrderEditError("Позиция не найдена в заказе")
        if action == "remove":
            if order.items.filter(kind=OrderItem.Kind.PRODUCT).count() == 1:
                raise OrderEditError("Нельзя удалить последнюю товарную позицию — такой заказ отменяют")
            before = item.line_total
            item.delete()
            log(A.ITEM_REMOVED, {"item": item.product_name, "quantity": item.quantity, "before": str(before),
                                 "after": None, "diff": str(-before)}, total_before)
        elif action == "quantity":
            value = int(change["value"])
            if not 1 <= value <= MAX_ITEM_QUANTITY:
                raise OrderEditError(f"Количество — от 1 до {MAX_ITEM_QUANTITY}")
            if value == item.quantity:
                continue
            before = item.quantity
            item.quantity = value
            item.line_total = item.unit_price * value
            item.save(update_fields=["quantity", "line_total"])
            log(A.QUANTITY_CHANGED, {"item": item.product_name, "before": before, "after": value,
                                     "diff": value - before}, total_before)
        elif action == "price":
            value = Decimal(change["value"]).quantize(Decimal("0.01"))
            if value <= 0:
                raise OrderEditError("Цена за единицу должна быть больше нуля")
            if value == item.unit_price:
                continue
            before = item.unit_price
            item.unit_price = value
            item.line_total = value * item.quantity
            # Окончательная цена менеджера: при подтверждении по курсу не пересчитывается
            item.price_overridden = True
            # Снижение цены — скидка: запоминаем цену по прайсу, чтобы счёт её показал; вернули цену — скидки нет
            base = item.list_unit_price or before
            item.list_unit_price = base if value < base else None
            item.save(update_fields=["unit_price", "line_total", "price_overridden", "list_unit_price"])
            log(A.PRICE_CHANGED, {"item": item.product_name, "before": str(before), "after": str(value),
                                  "diff": str(value - before), "percent": _percent(before, value)}, total_before)
        else:
            raise OrderEditError(f"Неизвестная правка: {action}")

    order.total_amount = order_total(order)
    order.save(update_fields=["total_amount", "updated_at"])
    return order


def describe_change(change: OrderChange) -> str:
    """Строка для истории правок в админке: что, было → стало, разница, итог."""
    d = change.details or {}
    total = f"итог {rub_text(d['total_before'])} → {rub_text(d['total_after'])}" if d.get("total_after") else ""
    A = OrderChange.Action
    if change.action == A.QUANTITY_CHANGED:
        what = f"{d['item']}: количество {d['before']} → {d['after']} ({int(d['diff']):+d})"
    elif change.action == A.PRICE_CHANGED:
        diff = Decimal(d["diff"])
        sign = "+" if diff > 0 else "−"
        percent = f", {sign}{str(abs(Decimal(d['percent']))).replace('.', ',')} %" if d.get("percent") else ""
        what = (f"{d['item']}: цена за единицу {rub_text(d['before'])} → {rub_text(d['after'])} "
                f"({sign}{rub_text(abs(diff))}{percent})")
    elif change.action == A.ITEM_REMOVED:
        what = f"{d['item']} × {d.get('quantity')}: удалена ({rub_text(d['before'])})"
    elif change.action == A.DELIVERY_ADDED:
        what = f"Доставка добавлена: {rub_text(d['after'])}"
    elif change.action == A.DELIVERY_CHANGED:
        what = f"Доставка: {rub_text(d['before'])} → {rub_text(d['after'])}"
    else:
        what = f"Доставка удалена ({rub_text(d['before'])})"
    return f"{what}; {total}" if total else what
