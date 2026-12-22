from django.db.models import Q
from django.utils.functional import SimpleLazyObject


def _menu_categories():
    """Верхние разделы каталога для мобильного меню — только те, где есть активные товары (сами или в подразделах)."""
    from .models import Category

    has_products = Q(products__is_active=True) | Q(children__products__is_active=True)
    return list(Category.objects.filter(parent__isnull=True).filter(has_products).distinct()
                .order_by("sort_order", "name").values("slug", "name"))


def menu(request):
    # Ленивый список: запрос в базу — только когда шаблон меню его выводит
    return {"menu_categories": SimpleLazyObject(_menu_categories)}
