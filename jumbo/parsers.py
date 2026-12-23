from datetime import datetime, timezone
import hashlib
import html
import json
import logging
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlparse

from jumbo.services.contracts import get_store_id
from jumbo.services.tools import (
    calculate_discount_percent,
    canonicalize_url,
    clean_title,
    normalize_brand,
    normalize_specs,
    parse_price,
    validate_gtin,
)

logger = logging.getLogger("JumboParsers")

JUMBO_API_BASE = "https://www.jumbo.ae/api/catalog"
JUMBO_MEDIA_BASE = "https://mcprod.jumbo.ae/media/catalog/product"
JUMBO_STOREFRONT_BASE = "https://www.jumbo.ae"
JUMBO_EN_PRODUCTS_URL = f"{JUMBO_API_BASE}/magento_en/product/_search"
JUMBO_AR_PRODUCTS_URL = f"{JUMBO_API_BASE}/magento_ar/product/_search"
JUMBO_EN_CATEGORIES_URL = f"{JUMBO_API_BASE}/magento_en/category/_search"
JUMBO_AR_CATEGORIES_URL = f"{JUMBO_API_BASE}/magento_ar/category/_search"
JUMBO_EN_ATTRIBUTES_URL = f"{JUMBO_API_BASE}/magento_en/attribute/_search"

JUMBO_DISCOVERY_PAGE_SIZE = 500
JUMBO_PRODUCT_BATCH_SIZE = 100
PRODUCT_SOURCE_EXCLUDES = ["vas_products", "product_links", "configurable_children"]
GTIN_LENGTH_PRIORITY = (13, 12, 14, 8)
IGNORED_BRAND_VALUES = {"generic", "unbranded", "no brand", "oem", "unknown", "other", "n/a", "none"}

SPEC_ATTRIBUTE_CODES = (
    "RAM",
    "InternalStorage",
    "ScreenSize",
    "ProcessorBrand",
    "ProcessorModel",
    "ProcessorType",
    "BatteryCapacity",
    "RearCamera",
    "FrontCamera",
    "DisplayType",
    "Resolution",
    "color",
    "NetworkType",
    "NumberOfSims",
    "OperatingSystem",
    "GraphicsCard",
    "RefreshRate",
    "Connectivity",
    "Warranty",
    "Capacity",
    "Weight",
)


def build_discovery_query(
    search_after: Optional[Sequence[Any]] = None,
    size: int = JUMBO_DISCOVERY_PAGE_SIZE,
    in_stock_only: bool = False,
) -> Dict[str, Any]:
    must: List[Dict[str, Any]] = [
        {"term": {"status": 1}},
        {"terms": {"visibility": [2, 3, 4]}},
        {"term": {"type_id": "simple"}},
    ]
    if in_stock_only:
        must.append({"term": {"stock.is_in_stock": True}})

    body: Dict[str, Any] = {
        "size": int(size),
        "_source": ["id", "sku"],
        "sort": [{"id": "asc"}],
        "query": {
            "bool": {
                "must": must,
                "must_not": [{"term": {"isVAS": "1"}}],
            }
        },
    }
    if search_after is not None:
        body["search_after"] = list(search_after)
    return body


def build_products_by_ids_query(ids: Sequence[Any], size: Optional[int] = None) -> Dict[str, Any]:
    normalized: List[Any] = []
    for raw in ids:
        s = str(raw).strip()
        if not s:
            continue
        normalized.append(int(s) if s.isdigit() else s)
    return {
        "size": int(size if size is not None else max(len(normalized), 1)),
        "_source": {"excludes": list(PRODUCT_SOURCE_EXCLUDES)},
        "query": {"terms": {"id": normalized}},
    }


def build_products_by_skus_query(skus: Sequence[str], size: Optional[int] = None) -> Dict[str, Any]:
    clean = [str(s).strip() for s in skus if str(s).strip()]
    return {
        "size": int(size if size is not None else max(len(clean), 1)),
        "_source": {"excludes": list(PRODUCT_SOURCE_EXCLUDES)},
        "query": {"terms": {"sku": clean}},
    }


def build_products_by_url_paths_query(url_paths: Sequence[str], size: Optional[int] = None) -> Dict[str, Any]:
    clean = [str(p).strip().lstrip("/") for p in url_paths if str(p).strip().lstrip("/")]
    return {
        "size": int(size if size is not None else max(len(clean), 1)),
        "_source": {"excludes": list(PRODUCT_SOURCE_EXCLUDES)},
        "query": {"terms": {"url_path": clean}},
    }


def extract_url_path_from_jumbo_url(url: str) -> Optional[str]:
    if not url:
        return None
    text = url.strip()
    if "/api/catalog/" in text:
        return None
    parsed = urlparse(text)
    if parsed.netloc and "jumbo.ae" not in parsed.netloc.lower():
        return None
    path = parsed.path.strip().lstrip("/")
    return path or None


def make_batch_sku(country_code: str, values: Sequence[Any]) -> str:
    payload = ",".join(str(v).strip() for v in values if str(v).strip())
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]
    return f"batch:{country_code.strip().lower()}:{digest}"


def build_batch_target_url(ids: Sequence[Any]) -> str:
    joined = ",".join(str(i).strip() for i in ids if str(i).strip())
    return f"{JUMBO_EN_PRODUCTS_URL}?ids={joined}"


def extract_ids_from_batch_url(url: str) -> List[str]:
    if not url:
        return []
    parsed = urlparse(url)
    raw_values = parse_qs(parsed.query).get("ids", [])
    ids: List[str] = []
    for entry in raw_values:
        for tok in entry.split(","):
            cleaned = tok.strip()
            if cleaned:
                ids.append(cleaned)
    return ids


def chunk_values(values: Sequence[Any], batch_size: int = JUMBO_PRODUCT_BATCH_SIZE) -> List[List[Any]]:
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    deduped: List[Any] = []
    seen = set()
    for val in values:
        key = str(val).strip()
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(val)
    return [deduped[i : i + batch_size] for i in range(0, len(deduped), batch_size)]


def _parse_es_hits(raw_body: Any) -> List[Dict[str, Any]]:
    if isinstance(raw_body, dict):
        payload = raw_body
    else:
        if isinstance(raw_body, (bytes, bytearray)):
            text = raw_body.decode("utf-8", errors="ignore").strip()
        else:
            text = str(raw_body or "").strip()
        if not text:
            return []
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            logger.warning("Invalid JSON in Jumbo ES response: %s", exc)
            return []

    hits = (payload.get("hits") or {}).get("hits", []) if isinstance(payload, dict) else []
    return hits if isinstance(hits, list) else []


def parse_discovery_page(raw_body: Any) -> Tuple[List[Dict[str, Any]], Optional[List[Any]]]:
    hits = _parse_es_hits(raw_body)
    if not hits:
        return [], None

    docs: List[Dict[str, Any]] = []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        src = hit.get("_source")
        if isinstance(src, dict) and src.get("id") is not None:
            docs.append(src)

    last_sort = hits[-1].get("sort") if isinstance(hits[-1], dict) else None
    return docs, (list(last_sort) if isinstance(last_sort, list) and last_sort else None)


def parse_product_hits_by_id(raw_body: Any) -> Dict[str, Dict[str, Any]]:
    result: Dict[str, Dict[str, Any]] = {}
    for hit in _parse_es_hits(raw_body):
        if not isinstance(hit, dict):
            continue
        src = hit.get("_source")
        if isinstance(src, dict) and src.get("id") is not None:
            result[str(src["id"])] = src
    return result


def build_category_lookup(raw_body: Any) -> Dict[int, Dict[str, Any]]:
    cat_map: Dict[int, Dict[str, Any]] = {}
    for hit in _parse_es_hits(raw_body):
        src = hit.get("_source") if isinstance(hit, dict) else None
        if not isinstance(src, dict) or src.get("id") is None:
            continue
        try:
            cat_id = int(src["id"])
        except (TypeError, ValueError):
            continue
        name = html.unescape(str(src.get("name") or "")).strip()
        try:
            parent_id = int(src["parent_id"]) if src.get("parent_id") is not None else 0
        except (TypeError, ValueError):
            parent_id = 0
        try:
            level = int(src["level"]) if src.get("level") is not None else 0
        except (TypeError, ValueError):
            level = 0
        cat_map[cat_id] = {
            "id": cat_id,
            "name": name,
            "parent_id": parent_id,
            "level": level,
        }
    return cat_map


def build_attribute_lookup(raw_body: Any) -> Dict[str, Dict[str, str]]:
    attr_map: Dict[str, Dict[str, str]] = {}
    for hit in _parse_es_hits(raw_body):
        src = hit.get("_source") if isinstance(hit, dict) else None
        if not isinstance(src, dict):
            continue
        code = str(src.get("attribute_code") or "").strip()
        if not code:
            continue
        options = src.get("options")
        if not isinstance(options, list):
            continue
        value_map: Dict[str, str] = {}
        for opt in options:
            if not isinstance(opt, dict):
                continue
            val = opt.get("value")
            label = opt.get("label")
            if val is None or label is None:
                continue
            label_clean = str(label).strip()
            if label_clean:
                value_map[str(val).strip()] = label_clean
        if value_map:
            attr_map[code] = value_map
    return attr_map


def build_attribute_labels(raw_body: Any) -> Dict[str, str]:
    labels: Dict[str, str] = {}
    for hit in _parse_es_hits(raw_body):
        src = hit.get("_source") if isinstance(hit, dict) else None
        if not isinstance(src, dict):
            continue
        code = str(src.get("attribute_code") or "").strip()
        label = str(src.get("default_frontend_label") or "").strip()
        if code and label:
            labels[code] = label
    return labels


def reconstruct_breadcrumbs(
    category_ids: Optional[Sequence[Any]],
    category_map: Optional[Dict[int, Dict[str, Any]]],
) -> List[str]:
    if not category_ids or not category_map:
        return []

    best_path: List[str] = []
    for raw_cid in category_ids:
        try:
            cid = int(raw_cid)
        except (TypeError, ValueError):
            continue
        if cid not in category_map:
            continue

        chain: List[str] = []
        visited = set()
        curr: Optional[int] = cid
        while curr is not None and curr in category_map and curr not in visited:
            visited.add(curr)
            node = category_map[curr]
            if node.get("level", 0) >= 2 and node.get("name"):
                chain.append(node["name"])
            parent = node.get("parent_id", 0)
            curr = parent if parent and parent != curr else None

        chain.reverse()
        if len(chain) > len(best_path):
            best_path = chain

    return best_path


def decode_attribute_value(
    code: str,
    raw_value: Any,
    attr_map: Optional[Dict[str, Dict[str, str]]],
) -> Optional[str]:
    if raw_value is None:
        return None
    code_map = (attr_map or {}).get(code, {})

    def _decode_one(val: Any) -> Optional[str]:
        if val is None:
            return None
        s = str(val).strip()
        if not s:
            return None
        if s in code_map:
            return code_map[s]
        if code_map and s.isdigit():
            return None
        return s

    if isinstance(raw_value, (list, tuple)):
        parts: List[str] = []
        seen = set()
        for item in raw_value:
            decoded = _decode_one(item)
            if decoded and decoded not in seen:
                seen.add(decoded)
                parts.append(decoded)
        return ", ".join(parts) if parts else None

    return _decode_one(raw_value)


def _is_restricted_gs1_prefix(digits: str) -> bool:
    length = len(digits)
    if length == 13:
        prefix2 = digits[:2]
        return prefix2 in ("02", "04") or ("20" <= prefix2 <= "29")
    if length == 12:
        return digits[0] in ("2", "4")
    if length == 8:
        return digits[0] in ("0", "2")
    if length == 14:
        inner = digits[1:]
        prefix2 = inner[:2]
        return prefix2 in ("02", "04") or ("20" <= prefix2 <= "29")
    return False


def extract_valid_gtin(raw_barcodes: Any) -> Optional[str]:
    if raw_barcodes is None:
        return None

    entries: List[Any]
    if isinstance(raw_barcodes, str):
        text = raw_barcodes.strip()
        if not text:
            return None
        if text.startswith("[") or text.startswith("{"):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                entries = [text]
            else:
                if isinstance(parsed, list):
                    entries = parsed
                elif isinstance(parsed, dict):
                    entries = [parsed]
                else:
                    entries = [parsed]
        else:
            entries = [text]
    elif isinstance(raw_barcodes, (list, tuple)):
        entries = list(raw_barcodes)
    else:
        entries = [raw_barcodes]

    valid_by_length: Dict[int, List[str]] = {length: [] for length in GTIN_LENGTH_PRIORITY}
    for entry in entries:
        if isinstance(entry, dict):
            raw_val = entry.get("BarCodeValue") or entry.get("barcode") or entry.get("value")
        else:
            raw_val = entry
        if raw_val is None:
            continue
        digits = re.sub(r"\D", "", str(raw_val))
        if not digits:
            continue
        if len(digits) == 11:
            digits = "0" + digits
        if len(digits) not in GTIN_LENGTH_PRIORITY:
            continue
        if len(set(digits)) <= 1:
            continue
        if _is_restricted_gs1_prefix(digits):
            continue
        if not validate_gtin(digits):
            continue
        valid_by_length[len(digits)].append(digits)

    for length in GTIN_LENGTH_PRIORITY:
        if valid_by_length[length]:
            return valid_by_length[length][0]
    return None


def extract_prices(doc: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    raw_curr = doc.get("final_price_incl_tax")
    current_price = parse_price(raw_curr) if raw_curr is not None else None
    if current_price is None or current_price <= 0:
        current_price = parse_price(doc.get("final_price"))

    if current_price is None or current_price <= 0:
        return None, None

    cost = parse_price(doc.get("cost"))
    original_price = cost if (cost is not None and cost > current_price) else None
    return current_price, original_price


def extract_images(doc: Dict[str, Any], media_base: str = JUMBO_MEDIA_BASE) -> List[str]:
    gallery = doc.get("media_gallery")
    if not isinstance(gallery, list):
        return []

    def _sort_key(item: Any) -> int:
        if not isinstance(item, dict):
            return 9999
        try:
            return int(item.get("pos", 9999))
        except (TypeError, ValueError):
            return 9999

    base = media_base.rstrip("/")
    urls: List[str] = []
    seen = set()
    for entry in sorted(gallery, key=_sort_key):
        if not isinstance(entry, dict):
            continue
        typ = str(entry.get("typ") or "").strip().lower()
        if typ and typ != "image":
            continue
        raw_path = str(entry.get("image") or entry.get("url") or "").strip()
        if not raw_path:
            continue
        if raw_path.startswith(("http://", "https://")):
            full = raw_path
        else:
            full = f"{base}/{raw_path.lstrip('/')}"
        if full not in seen:
            seen.add(full)
            urls.append(full)

    if not urls:
        for field in ("image", "small_image", "thumbnail"):
            raw_path = str(doc.get(field) or "").strip()
            if not raw_path or raw_path.lower() == "no_selection":
                continue
            full = raw_path if raw_path.startswith(("http://", "https://")) else f"{base}/{raw_path.lstrip('/')}"
            if full not in seen:
                seen.add(full)
                urls.append(full)
    return urls


def extract_features(doc: Dict[str, Any]) -> List[str]:
    raw = doc.get("KeyProductFeatures")
    if not raw or not isinstance(raw, str):
        return []
    return [part.strip() for part in raw.split(";") if part.strip()]


def _extract_brand(doc: Dict[str, Any], attr_map: Optional[Dict[str, Dict[str, str]]]) -> Optional[str]:
    decoded = decode_attribute_value("Brand", doc.get("Brand"), attr_map)
    if decoded and not decoded.isdigit() and decoded.lower() not in IGNORED_BRAND_VALUES:
        return normalize_brand(decoded)

    brand_code = doc.get("BrandCode")
    if brand_code is not None:
        text = str(brand_code).strip()
        if text and not text.isdigit() and text.lower() not in IGNORED_BRAND_VALUES:
            return normalize_brand(text)
    return None


VARIANT_DIMENSION_MAP = {
    "color": "color",
    "InternalStorage": "storage",
    "RAM": "ram",
    "ScreenSize": "screen_size",
}


def _extract_specs(
    doc: Dict[str, Any],
    attr_map: Optional[Dict[str, Dict[str, str]]],
    attr_labels: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    raw_specs: Dict[str, Any] = {}
    labels = attr_labels or {}
    for code in SPEC_ATTRIBUTE_CODES:
        if code not in doc or doc[code] is None:
            continue
        decoded = decode_attribute_value(code, doc[code], attr_map)
        if decoded:
            key_label = labels.get(code, code).strip() or code
            raw_specs[key_label] = decoded
    return normalize_specs(raw_specs)


def _extract_variant_dimensions(
    doc: Dict[str, Any],
    attr_map: Optional[Dict[str, Dict[str, str]]],
) -> Dict[str, str]:
    dims: Dict[str, str] = {}
    for code, dim_key in VARIANT_DIMENSION_MAP.items():
        if code not in doc or doc[code] is None:
            continue
        decoded = decode_attribute_value(code, doc[code], attr_map)
        if decoded:
            dims[dim_key] = decoded
    return dims


def parse_jumbo_product(
    en_doc: Dict[str, Any],
    ar_doc: Optional[Dict[str, Any]] = None,
    en_cat_map: Optional[Dict[int, Dict[str, Any]]] = None,
    ar_cat_map: Optional[Dict[int, Dict[str, Any]]] = None,
    attr_map: Optional[Dict[str, Dict[str, str]]] = None,
    attr_labels: Optional[Dict[str, str]] = None,
    country: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    if not isinstance(en_doc, dict) or en_doc.get("id") is None:
        return None

    external_id = str(en_doc["id"]).strip()
    sku = str(en_doc.get("sku") or external_id).strip()
    raw_title = en_doc.get("name")
    title = clean_title(str(raw_title)) if raw_title is not None else ""
    if not sku or not title:
        return None

    current_price, original_price = extract_prices(en_doc)
    if current_price is None or current_price <= 0:
        return None

    country_cfg = country or {}
    c_code = str(country_cfg.get("code") or "ae").strip().lower()
    currency = str(country_cfg.get("currency") or "AED").strip().upper()
    store_id = country_cfg.get("store_id") or get_store_id("jumbo", c_code)

    stock_obj = en_doc.get("stock") if isinstance(en_doc.get("stock"), dict) else {}
    in_stock = bool(stock_obj.get("is_in_stock"))
    stock_qty = stock_obj.get("qty")

    url_path = str(en_doc.get("url_path") or "").strip().lstrip("/")
    if not url_path:
        url_key = str(en_doc.get("url_key") or en_doc.get("slug") or "").strip().strip("/")
        if url_key:
            url_path = url_key if url_key.endswith(".html") else f"{url_key}.html"
    pdp_url = canonicalize_url(f"{JUMBO_STOREFRONT_BASE}/{url_path}") if url_path else canonicalize_url(f"{JUMBO_STOREFRONT_BASE}/{sku}")

    brand = _extract_brand(en_doc, attr_map)
    gtin = extract_valid_gtin(en_doc.get("BarCodes"))
    item_number = str(en_doc.get("ItemNumber") or "").strip() or None
    parent_item_number = str(en_doc.get("ParentItemNumber") or "").strip() or None

    en_cat_ids = en_doc.get("category_ids") or []
    ar_cat_ids = (ar_doc or {}).get("category_ids") or en_cat_ids
    breadcrumbs_en = reconstruct_breadcrumbs(en_cat_ids, en_cat_map)
    breadcrumbs_ar = reconstruct_breadcrumbs(ar_cat_ids, ar_cat_map)
    category_path = " > ".join(breadcrumbs_en)
    category_path_ar = " > ".join(breadcrumbs_ar)

    raw_name_ar = (ar_doc or {}).get("name")
    name_ar = clean_title(str(raw_name_ar)) or None if raw_name_ar is not None else None
    images = extract_images(en_doc)
    feature_bullets = extract_features(en_doc)
    specs_dict = _extract_specs(en_doc, attr_map, attr_labels=attr_labels)
    variant_dimensions = _extract_variant_dimensions(en_doc, attr_map)
    discount_percent = calculate_discount_percent(current_price, original_price) or 0.0

    raw_attributes_envelope = {
        "external_id": external_id,
        "sku": sku,
        "item_number": item_number,
        "parent_item_number": parent_item_number,
        "category_path": category_path,
        "breadcrumbs": breadcrumbs_en,
        "category_path_ar": category_path_ar,
        "breadcrumbs_ar": breadcrumbs_ar,
        "name_ar": name_ar,
        "model_number": None,
        "mpn": None,
        "gtin": gtin,
        "ean_or_upc": gtin,
        "model_name": None,
        "condition": "New",
        "discount_percent": discount_percent,
        "price_source": "magento_es",
        "is_first_party": True,
        "is_marketplace": False,
        "stock_qty": stock_qty,
        "variant_dimensions": variant_dimensions,
        "images": images,
        "feature_bullets": feature_bullets,
        "family_id": parent_item_number,
        "specs": specs_dict,
    }

    return {
        "sku": sku,
        "url": pdp_url,
        "title": title,
        "brand": brand,
        "model_number": None,
        "current_price": current_price,
        "original_price": original_price,
        "currency": currency,
        "country_code": c_code,
        "in_stock": in_stock,
        "seller_name": "Jumbo Electronics",
        "express_delivery": False,
        "rating": None,
        "rating_count": None,
        "images": images,
        "specifications": specs_dict,
        "store_id": store_id,
        "category_id": "",
        "category_name": category_path,
        "raw_attributes_json": json.dumps(raw_attributes_envelope, ensure_ascii=False),
        "scraped_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def parse_category_page(
    html: str,
    country: Dict[str, Any],
    category: Dict[str, Any],
) -> List[Dict[str, Any]]:
    _ = (html, country, category)
    return []


def parse_pdp_page(
    html: str,
    sku: str,
    country: Dict[str, Any],
    category: Optional[Dict[str, Any]] = None,
    url: Optional[str] = None,
) -> Dict[str, Any]:
    _ = (sku, category, url)
    docs = parse_product_hits_by_id(html)
    if not docs:
        return {}
    first = next(iter(docs.values()))
    return parse_jumbo_product(first, country=country) or {}
