from dataclasses import dataclass
from typing import Optional


@dataclass
class DiscoveredUrlItem:
    sku: str
    url: str
    title: Optional[str] = None
    brand: Optional[str] = None
    price: Optional[float] = None
    sale_price: Optional[float] = None
    is_buyable: bool = True
    category_id: str = ""
    category_name: str = ""
    country_code: str = ""
    country_prefix: str = ""
    currency: str = ""
    store_id: Optional[str] = None
    discovered_at_utc: str = ""


@dataclass
class ProductDetailItem:
    sku: str
    url: str
    title: str
    brand: Optional[str] = None
    model_number: Optional[str] = None
    current_price: Optional[float] = None
    original_price: Optional[float] = None
    currency: str = ""
    country_code: str = ""
    in_stock: bool = True
    seller_name: Optional[str] = None
    express_delivery: bool = False
    rating: Optional[float] = None
    rating_count: Optional[int] = None
    images: Optional[list] = None
    specifications: Optional[dict] = None
    category_id: Optional[str] = None
    category_name: Optional[str] = None
    store_id: Optional[str] = None
    raw_attributes_json: Optional[str] = None
    scraped_at_utc: str = ""
    variants: Optional[list] = None
