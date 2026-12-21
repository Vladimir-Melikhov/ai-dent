from decimal import Decimal
from pydantic import BaseModel, ConfigDict


class BrandOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    slug: str


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    slug: str
    parent_id: int | None = None


class ProductImageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    image: str
    alt_text: str
    is_primary: bool
    sort_order: int


class ProductOptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    value: str
    price_delta: Decimal


class VariantOptionOut(BaseModel):
    id: int
    value: str
    price_delta_rub: Decimal


class VariantGroupOut(BaseModel):
    """Установка GREEN DENT: что выбирают («Подача», «Обивка»); первый вариант — базовый, без доплаты."""
    name: str
    options: list[VariantOptionOut]


class ContentBlockOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    block_type: str
    title: str
    subtitle: str
    body: str
    image: str | None = None
    video_url: str
    data: list
    sort_order: int


class ProductListItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    slug: str
    price: Decimal  # исходная цена в валюте каталога
    currency: str
    # Цена в рублях по курсу ЦБ — её показывают карточки, она попадает в корзину и счёт
    price_rub: Decimal | None
    is_top: bool
    priority: int
    category: CategoryOut
    brand: BrandOut
    primary_image_path: str | None = None


class LoupeZoomOut(BaseModel):
    zoom: str
    field: str


class LoupeModelOut(BaseModel):
    name: str
    slug: str
    zooms: list[LoupeZoomOut]


class LoupeBrandOut(BaseModel):
    name: str
    slug: str
    loupes: list[LoupeModelOut]


class LoupeDemoOut(BaseModel):
    """Блок «Поле обзора»: все бренды, у которых есть бинокулярные лупы."""
    brands: list[LoupeBrandOut]


class ProductDetailOut(ProductListItemOut):
    description: str
    characteristics: dict
    images: list[ProductImageOut]
    options: list[ProductOptionOut]
    # Выбор подачи и обивки на карточке: только у товаров с галочкой «Установка GREEN DENT»
    variants: list[VariantGroupOut] = []
    content_blocks: list[ContentBlockOut] = []
    # Не «loupe_demo»: так называется галочка у товара, и pydantic принял бы её за этот блок
    loupe_showcase: LoupeDemoOut | None = None


class ProductPageOut(BaseModel):
    items: list[ProductListItemOut]
    page: int
    page_size: int
    total: int
    total_pages: int
