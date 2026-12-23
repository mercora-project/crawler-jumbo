import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

MERCORA_STORE_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, "mercora.io")


def get_store_id(store_name: str, country_code: str) -> str:
    store = store_name.strip().lower()
    country = country_code.strip().lower()
    env_key = f"MERCORA_STORE_ID_{store.upper()}_{country.upper()}"
    override = os.getenv(env_key, "").strip()
    if override:
        return override
    return str(uuid.uuid5(MERCORA_STORE_NAMESPACE, f"{store}:{country}"))


def iso_utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class DiscoveredItem:
    sku: str
    url: str
    title: Optional[str] = None
    brand: Optional[str] = None
    price: Optional[float] = None
    sale_price: Optional[float] = None
    is_buyable: bool = True
    category_id: str = ""
    category_name: str = ""
    country_code: str = "ae"
    country_prefix: str = "ae-en"
    currency: str = "AED"
    store_id: Optional[str] = None
    discovered_at_utc: str = field(default_factory=iso_utc_now)


@dataclass
class ProductDetail:
    sku: str
    url: str
    title: str
    brand: Optional[str] = None
    model_number: Optional[str] = None
    mpn: Optional[str] = None
    category_path: Optional[str] = None
    current_price: Optional[float] = None
    original_price: Optional[float] = None
    currency: str = "AED"
    country_code: str = "ae"
    in_stock: bool = True
    seller_name: Optional[str] = None
    express_delivery: bool = False
    rating: Optional[float] = None
    rating_count: Optional[int] = None
    images: List[str] = field(default_factory=list)
    specifications: Dict[str, Any] = field(default_factory=dict)
    store_id: Optional[str] = None
    category_id: Optional[str] = None
    category_name: Optional[str] = None
    raw_attributes_json: Optional[str] = None
    scraped_at_utc: str = field(default_factory=iso_utc_now)


@dataclass
class ScrapedListingRecord:
    StoreId: str
    StoreSku: str
    Url: str
    RawTitle: str
    RawBrand: Optional[str] = None
    CurrentPrice: Optional[float] = None
    OriginalPrice: Optional[float] = None
    InStock: bool = True
    SellerName: Optional[str] = None
    IsPrimeOrExpress: bool = False
    RawAttributesJson: str = "{}"
    CrawledAt: str = field(default_factory=iso_utc_now)
    Currency: str = "AED"

    def to_backend_dict(self) -> Dict[str, Any]:
        return {
            "StoreId": self.StoreId,
            "StoreSku": self.StoreSku,
            "Url": self.Url,
            "RawTitle": self.RawTitle,
            "RawBrand": self.RawBrand,
            "CurrentPrice": self.CurrentPrice,
            "OriginalPrice": self.OriginalPrice,
            "InStock": self.InStock,
            "SellerName": self.SellerName,
            "IsPrimeOrExpress": self.IsPrimeOrExpress,
            "RawAttributesJson": self.RawAttributesJson,
            "CrawledAt": self.CrawledAt,
            "Currency": self.Currency,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_backend_dict(), ensure_ascii=False)

    @classmethod
    def from_product_detail(
        cls,
        detail: ProductDetail,
        default_store_id: Optional[str] = None,
    ) -> "ScrapedListingRecord":
        raw_attrs = detail.raw_attributes_json
        if not raw_attrs:
            specs = detail.specifications or {}
            raw_attrs = json.dumps(specs, ensure_ascii=False)

        resolved_default = default_store_id or get_store_id("jumbo", detail.country_code or "ae")

        return cls(
            StoreId=detail.store_id or resolved_default,
            StoreSku=detail.sku,
            Url=detail.url,
            RawTitle=detail.title,
            RawBrand=detail.brand,
            CurrentPrice=detail.current_price,
            OriginalPrice=detail.original_price,
            InStock=detail.in_stock,
            SellerName=detail.seller_name,
            IsPrimeOrExpress=detail.express_delivery,
            RawAttributesJson=raw_attrs,
            CrawledAt=detail.scraped_at_utc or iso_utc_now(),
            Currency=detail.currency or "AED",
        )
