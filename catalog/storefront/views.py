from django.conf import settings
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie

from apps.accounts.utils import get_owner_filter
from django.db.models import Count, Q

from apps.catalog.models import Brand, Product
from apps.chat.services import agent_unavailable, current_conversation


def has_dialog(request) -> bool:
    """Есть ли у посетителя начатый диалог — тогда чат на главной подключается сразу и показывает его."""
    owner = get_owner_filter(request)  # гостевая сессия здесь не создаётся
    conversation = current_conversation(owner) if owner else None
    return conversation is not None and conversation.messages.exists()


def landing(request):
    """Главная: чат встроен в первый экран, плавающей кнопки нет."""
    unavailable = agent_unavailable()
    return render(request, "storefront/landing.html", {
        "agent_unavailable": unavailable,
        "chat_inline": True,
        "chat_has_dialog": settings.CHAT_WIDGET_ENABLED and not unavailable and has_dialog(request),
        "hero_phrases": settings.HERO_PHRASES,
        "hero_first_lines": settings.HERO_PHRASES[0].split("/"),
        "hero_hold_ms": int(settings.HERO_TYPING_HOLD_SECONDS * 1000),
        # колесо брендов слева от разделов (только большой экран): бренды, у которых есть товары на сайте
        "wheel_brands": Brand.objects.annotate(n=Count("products", filter=Q(products__is_active=True)))
                        .filter(n__gt=0).order_by("-n", "name").values("name", "slug"),
    })


def catalog(request):
    return render(request, "storefront/catalog.html")


def product(request, slug):
    if not Product.objects.filter(slug=slug, is_active=True).exists():
        raise Http404("Товар не найден")
    return render(request, "storefront/product.html", {"slug": slug})


def checkout(request):
    return render(request, "storefront/checkout.html")


def delivery(request):
    return render(request, "storefront/delivery.html")


def about(request):
    return render(request, "storefront/about.html")


def contacts(request):
    from django.conf import settings

    phone = settings.CONTACT_PHONE
    return render(request, "storefront/contacts.html", {
        "contact_phone": phone,
        "contact_phone_href": "".join(ch for ch in phone if ch.isdigit() or ch == "+"),
        "contact_email": settings.CONTACT_EMAIL,
        "contact_telegram": settings.CONTACT_TELEGRAM,
        "contact_instagram": settings.CONTACT_INSTAGRAM,
    })


@ensure_csrf_cookie
def privacy(request):
    return render(request, "storefront/privacy.html")


@ensure_csrf_cookie
def terms(request):
    return render(request, "storefront/terms.html")
