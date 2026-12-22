import re
from decimal import Decimal, InvalidOperation

from django import forms

from apps.catalog.models import Brand, Category as CatalogCategory, Product

from .models import Category, Condition, Deal, Entry, Server


class MoneyField(forms.DecimalField):
    """Сумма как её пишут: «1 500,50», «1500.5»."""

    def to_python(self, value):
        if isinstance(value, str):
            value = re.sub(r"[\s ₽]", "", value).replace(",", ".")
        return super().to_python(value)


class PercentField(forms.DecimalField):
    """Процент как его пишут: «12,5», «20 %»."""

    def to_python(self, value):
        if isinstance(value, str):
            value = re.sub(r"[\s %]", "", value).replace(",", ".")
        return super().to_python(value)


def money(**kwargs):
    return MoneyField(max_digits=12, decimal_places=2, widget=forms.TextInput(attrs={"inputmode": "decimal"}), **kwargs)


class DealForm(forms.ModelForm):
    amount = money(min_value=Decimal("0"), label="Сумма, ₽", required=False)
    cost = money(min_value=Decimal("0"), label="Закупка, ₽", required=False)

    class Meta:
        model = Deal
        fields = ["title", "client", "contact", "amount", "cost", "source", "expected_date", "note"]
        widgets = {
            "expected_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "note": forms.Textarea(attrs={"rows": 3}),
        }

    # У карточек с сайта и из чата этап, сумму и клиента задаёт заказ; менеджер правит только заметку и срок
    SYSTEM_LOCKED = ("title", "client", "contact", "amount", "source")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.is_system:
            for name in self.SYSTEM_LOCKED:
                self.fields[name].disabled = True

    def clean_amount(self):
        return self.cleaned_data.get("amount") or Decimal("0")

    def clean_cost(self):
        return self.cleaned_data.get("cost")  # пусто остаётся пустым: закупка не указана


class EntryForm(forms.ModelForm):
    amount = money(min_value=Decimal("0.01"), label="Сумма, ₽")

    class Meta:
        model = Entry
        fields = ["kind", "category", "amount", "date", "title", "note"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "note": forms.Textarea(attrs={"rows": 2}),
        }

    def clean(self):
        cleaned = super().clean()
        category, kind = cleaned.get("category"), cleaned.get("kind")
        if category and kind and category.kind != kind:
            self.add_error("category", "Категория другого вида — выберите из списка")
        return cleaned


class CostForm(forms.Form):
    """Закупка по заказу целиком: спрашивается, когда заказ или сделка становятся оплаченными."""

    cost = money(min_value=Decimal("0"), label="Закупка, ₽")


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ["kind", "name", "color"]

    def clean(self):
        cleaned = super().clean()
        kind, name = cleaned.get("kind"), (cleaned.get("name") or "").strip()
        if kind and name:
            same = Category.objects.filter(kind=kind, name__iexact=name).exclude(pk=self.instance.pk)
            if same.exists():
                self.add_error("name", "Такая категория уже есть")
        return cleaned


class ServerForm(forms.ModelForm):
    monthly_cost = money(min_value=Decimal("0"), label="Стоимость в месяц, ₽", required=False)

    class Meta:
        model = Server
        fields = ["name", "kind", "url", "purpose", "provider", "address", "login_url", "login", "monthly_cost", "note"]
        widgets = {"note": forms.Textarea(attrs={"rows": 3})}

    def clean_monthly_cost(self):
        return self.cleaned_data.get("monthly_cost") or Decimal("0")


class ConditionForm(forms.ModelForm):
    """Условие поставщика: на что (бренд, категория или товар) и какое (входная цена и РРЦ или скидка от РРЦ)."""

    purchase_price = money(min_value=Decimal("0.01"), label="Входная цена, ₽", required=False)
    rrp = money(min_value=Decimal("0.01"), label="РРЦ, ₽", required=False)
    discount_percent = PercentField(max_digits=5, decimal_places=2, min_value=Decimal("0.01"),
                                          max_value=Decimal("99.99"), label="Скидка от РРЦ, %", required=False,
                                          widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "20"}))

    class Meta:
        model = Condition
        fields = ["brand", "category", "product", "kind", "purchase_price", "rrp", "discount_percent", "supplier", "note"]
        widgets = {
            "note": forms.Textarea(attrs={"rows": 3, "placeholder": "Отсрочка, предоплата, бонусы за объём, сроки поставки…"}),
            "supplier": forms.TextInput(attrs={"placeholder": "Например, GREEN DENT"}),
            "kind": forms.RadioSelect,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["brand"].queryset = Brand.objects.order_by("name")
        self.fields["brand"].empty_label = "Любой бренд"
        categories = list(CatalogCategory.objects.select_related("parent").order_by("sort_order", "name"))
        tops = [c for c in categories if c.parent_id is None]
        ordered = []
        for top in tops:
            ordered.append((top.pk, top.name))
            ordered += [(c.pk, f"{top.name} / {c.name}") for c in categories if c.parent_id == top.pk]
        self.fields["category"].choices = [("", "Любая категория")] + ordered
        self.fields["product"].queryset = Product.objects.select_related("brand").order_by("brand__name", "name")
        self.fields["product"].label_from_instance = lambda p: f"{p.brand.name} · {p.name}"
        self.fields["product"].empty_label = "— не выбран: условие на бренд или категорию —"

    def clean(self):
        cleaned = super().clean()
        product, brand, category = cleaned.get("product"), cleaned.get("brand"), cleaned.get("category")
        kind = cleaned.get("kind")
        if product:
            # условие на товар: бренд и категорию берём у самого товара
            cleaned["brand"], cleaned["category"] = product.brand, product.category
        elif not brand and not category:
            raise forms.ValidationError("Выберите бренд, категорию или конкретный товар")
        if kind == Condition.Kind.PRICES:
            if not product:
                self.add_error("product", "Входная цена и РРЦ — только у конкретного товара; "
                                          "для бренда или категории выберите «Скидка от РРЦ»")
            if not cleaned.get("purchase_price"):
                self.add_error("purchase_price", "Укажите входную цену")
            cleaned["discount_percent"] = None
        elif kind == Condition.Kind.DISCOUNT:
            if not cleaned.get("discount_percent"):
                self.add_error("discount_percent", "Укажите скидку от РРЦ")
            cleaned["purchase_price"] = cleaned["rrp"] = None
        return cleaned

    def _post_clean(self):
        # бренд и категория товара — в сам объект, а не только в cleaned_data
        super()._post_clean()
        if self.cleaned_data.get("product"):
            self.instance.brand = self.cleaned_data["brand"]
            self.instance.category = self.cleaned_data["category"]
