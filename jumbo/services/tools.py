from datetime import datetime, timezone
import html
import json
import re
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

ARABIC_TO_ENGLISH_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

TRACKING_PARAM_PATTERNS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "ref",
    "ref_",
    "tag",
    "qid",
    "sr",
    "spm",
    "c",
    "fbclid",
    "gclid",
    "igshid",
    "psc",
    "th",
    "pf_rd_r",
    "pf_rd_p",
    "pf_rd_m",
    "pf_rd_s",
    "pf_rd_t",
    "pf_rd_i",
    "smid",
    "is_preorder",
}

KNOWN_BRAND_STANDARDIZATION = {
    "apple": "Apple",
    "samsung": "Samsung",
    "sony": "Sony",
    "xiaomi": "Xiaomi",
    "huawei": "Huawei",
    "lenovo": "Lenovo",
    "asus": "ASUS",
    "dell": "Dell",
    "hp": "HP",
    "lg": "LG",
    "dyson": "Dyson",
    "philips": "Philips",
    "panasonic": "Panasonic",
    "canon": "Canon",
    "nikon": "Nikon",
    "bose": "Bose",
    "jbl": "JBL",
    "anker": "Anker",
    "microsoft": "Microsoft",
    "nintendo": "Nintendo",
    "playstation": "PlayStation",
    "logitech": "Logitech",
    "oneplus": "OnePlus",
    "google": "Google",
    "oppo": "OPPO",
    "vivo": "vivo",
    "honor": "HONOR",
    "realme": "realme",
    "tcl": "TCL",
    "hisense": "Hisense",
    "braun": "Braun",
    "tefal": "Tefal",
    "kenwood": "Kenwood",
    "black+decker": "Black+Decker",
    "black and decker": "Black+Decker",
}


def parse_price(raw_val: Any, currency: Optional[str] = None) -> Optional[float]:
    if raw_val is None:
        return None

    if isinstance(raw_val, (int, float)):
        return float(raw_val) if raw_val >= 0 else None

    text = str(raw_val).strip()
    if not text:
        return None

    # Replace Eastern Arabic numerals with Western digits
    text = text.translate(ARABIC_TO_ENGLISH_DIGITS)

    # Check for range: take first number (e.g. "300 - 400 AED" -> "300")
    if "-" in text:
        parts = text.split("-")
        if parts[0].strip():
            text = parts[0].strip()

    # Strip currency labels and non-numeric chars except commas and dots
    cleaned = re.sub(r"[^\d,\.]", "", text)
    if not cleaned:
        return None

    # Determine if comma or dot is decimal separator
    if "," in cleaned and "." in cleaned:
        # e.g. "1,250.50" -> standard format
        if cleaned.rfind(".") > cleaned.rfind(","):
            cleaned = cleaned.replace(",", "")
        # e.g. "1.250,50" -> European format
        else:
            cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        # e.g. "3,499" or "3,50"
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            cleaned = parts[0] + "." + parts[1]
        else:
            cleaned = cleaned.replace(",", "")

    try:
        val = float(cleaned)
        return val if val >= 0 else None
    except ValueError:
        return None


def clean_title(title: Optional[str]) -> str:
    if not title:
        return ""

    # Unescape HTML entities
    text = html.unescape(title)

    # Remove promotional prefixes/suffixes
    promo_patterns = [
        r"\[\s*deal of the day\s*\]",
        r"\[\s*limited time deal\s*\]",
        r"\[\s*best seller\s*\]",
        r"\(\s*deal of the day\s*\)",
        r"\(\s*sponsored\s*\)",
        r"\bhot deal\b",
        r"\blimited edition\b",
        r"\bfree delivery\b",
    ]
    for pat in promo_patterns:
        text = re.sub(pat, "", text, flags=re.IGNORECASE)

    # Collapse excess spaces
    text = re.sub(r"\s+", " ", text).strip()
    return text


def canonicalize_url(url: Optional[str], domain: Optional[str] = None) -> str:
    if not url:
        return ""

    parsed = urlparse(url.strip())
    # Keep only non-tracking query parameters
    query_params = []
    if parsed.query:
        for k, v in parse_qsl(parsed.query, keep_blank_values=False):
            k_lower = k.lower()
            if k_lower not in TRACKING_PARAM_PATTERNS and not any(k_lower.startswith(p) for p in ("utm_", "pf_rd_")):
                query_params.append((k, v))

    clean_query = urlencode(query_params)
    clean_path = parsed.path
    # Standardize trailing slash on product paths
    if clean_path and not clean_path.endswith("/") and not clean_path.endswith((".html", ".htm", ".json")):
        clean_path += "/"

    clean_url = urlunparse((
        parsed.scheme or "https",
        domain or parsed.netloc,
        clean_path,
        "",
        clean_query,
        "",
    ))
    return clean_url


def normalize_specs(specs: Optional[Dict[str, Any]]) -> Dict[str, str]:
    if not specs:
        return {}

    normalized = {}
    for k, v in specs.items():
        if v is None:
            continue
        key_str = str(k).strip()
        val_str = str(v).strip()
        if not key_str or not val_str:
            continue

        # Standardize units spacing
        val_str = re.sub(r"(?i)\b(\d+)\s*(gb|tb|mb)\b", lambda m: f"{m.group(1)} {m.group(2).upper()}", val_str)
        val_str = re.sub(r"(?i)\b(\d+)\s*(?:mah|milliamp\s*hours?)\b", r"\1 mAh", val_str)
        val_str = re.sub(r"(?i)\b(\d+)\s*(mp|megapixels?)\b", r"\1 MP", val_str)
        val_str = re.sub(r'(?i)\b(\d+(?:\.\d+)?)\s*(?:in|inch|inches|")(?!\w)', r"\1 in", val_str)
        val_str = re.sub(r"(?i)\b(\d+(?:\.\d+)?)\s*(?:cm|centimeters?|centimetres?)\b", r"\1 cm", val_str)
        val_str = re.sub(r"(?i)\b(\d+(?:\.\d+)?)\s*(kg|kilograms?)\b", r"\1 kg", val_str)
        key_lower = key_str.lower()
        if "cellular" not in key_lower and "network" not in key_lower:
            val_str = re.sub(r"(?i)\b(\d+(?:\.\d+)?)\s*grams?\b", r"\1 g", val_str)
            val_str = re.sub(r"\b(\d+(?:\.\d+)?)\s*g\b", r"\1 g", val_str)
        val_str = re.sub(r"(?i)\b(\d+)\s*(hz)\b", r"\1Hz", val_str)

        # Standardize casing for key
        key_clean = " ".join(word.capitalize() for word in key_str.replace("_", " ").split())
        normalized[key_clean] = val_str

    return normalized


_INVALID_MODEL_VALUES = {"generic", "unbranded", "no brand", "oem", "unknown", "other", "n/a", "none"}


def extract_model_and_mpn(
    title: Optional[str],
    specs: Optional[Dict[str, Any]],
    brand: Optional[str] = None,
) -> Optional[str]:
    brand_lower = brand.strip().lower() if brand else None
    # 1. Search specs dictionary for direct model fields
    if specs:
        for k, v in specs.items():
            k_lower = k.lower().replace("_", " ")
            if k_lower in ("item model number", "model number", "model name", "mpn", "part number", "manufacturer part number", "model code"):
                val = str(v).strip()
                if not val or len(val) < 3:
                    continue
                val_lower = val.lower()
                if brand_lower and val_lower == brand_lower:
                    continue
                if val_lower in _INVALID_MODEL_VALUES:
                    continue
                if not any(ch.isdigit() for ch in val):
                    continue
                return val

    # 2. Check title for Apple MPN pattern (e.g. MYWJ3AE/A or MT223LL/A)
    if title:
        apple_mpn = re.search(r"\b([A-Z]{1,4}\d{1,4}[A-Z]{1,3}/[A-Z])\b", title)
        if apple_mpn:
            return apple_mpn.group(1)

        # Check for Apple A-number (e.g. A3106)
        apple_a_num = re.search(r"\b(A\d{4})\b", title)
        if apple_a_num:
            return apple_a_num.group(1)

        # Check for Samsung model code (e.g. SM-S928B or SM-G998B)
        samsung_model = re.search(r"\b(SM-[A-Z0-9]{4,6})\b", title)
        if samsung_model:
            return samsung_model.group(1)

        # General alphanumeric MPN pattern (e.g. WH-1000XM5, WF-1000XM4)
        sony_model = re.search(r"\b([A-Z]{2,3}-\d{4}[A-Z0-9]{1,3})\b", title)
        if sony_model:
            return sony_model.group(1)

    return None


def validate_gtin(barcode: Optional[str]) -> bool:
    if not barcode:
        return False

    code = re.sub(r"[^\d]", "", str(barcode))
    # GTIN standard lengths: 8, 12, 13, 14
    if len(code) not in (8, 12, 13, 14):
        return False

    # Filter bogus repetition
    if len(set(code)) <= 1 or code in ("12345678", "123456789012", "1234567890123"):
        return False

    # Reject GS1 restricted-circulation / retailer-internal prefixes
    if len(code) == 13 and (code[:2] in ("02", "04") or "20" <= code[:2] <= "29"):
        return False
    if len(code) == 12 and code[0] in ("2", "4"):
        return False
    if len(code) == 8 and code[0] in ("0", "2"):
        return False
    if len(code) == 14 and (code[1:3] in ("02", "04") or "20" <= code[1:3] <= "29"):
        return False

    # Verify check digit algorithm
    check_digit = int(code[-1])
    digits = [int(d) for d in code[:-1]]
    digits.reverse()

    # Alternating multiplier 3 and 1 from right to left
    total = sum(d * 3 if i % 2 == 0 else d * 1 for i, d in enumerate(digits))
    calculated_check = (10 - (total % 10)) % 10

    return check_digit == calculated_check


def normalize_brand(brand: Optional[str]) -> Optional[str]:
    if not brand:
        return None

    cleaned = brand.strip()
    lower = cleaned.lower()
    if lower in KNOWN_BRAND_STANDARDIZATION:
        return KNOWN_BRAND_STANDARDIZATION[lower]

    return cleaned.title()


def extract_storage_and_ram(specs: Optional[Dict[str, Any]], title: str = "") -> Tuple[Optional[str], Optional[str]]:
    storage = None
    ram = None

    if specs:
        for k, v in specs.items():
            k_lower = k.lower()
            if "internal memory" in k_lower or "storage" in k_lower or "capacity" in k_lower:
                m = re.search(r"(\d+)\s*(GB|TB)", str(v), re.IGNORECASE)
                if m:
                    storage = f"{m.group(1)} {m.group(2).upper()}"
            if "ram" in k_lower:
                m = re.search(r"(\d+)\s*(GB|MB)", str(v), re.IGNORECASE)
                if m:
                    ram = f"{m.group(1)} {m.group(2).upper()}"

    if not storage and title:
        m = re.search(r"\b(\d+)\s*(GB|TB)\b", title, re.IGNORECASE)
        if m:
            storage = f"{m.group(1)} {m.group(2).upper()}"

    if not ram and title:
        m = re.search(r"\b(\d+)\s*(GB|MB)\s*RAM\b", title, re.IGNORECASE)
        if m:
            ram = f"{m.group(1)} {m.group(2).upper()}"

    return storage, ram


def calculate_discount_percent(current_price: Optional[float], original_price: Optional[float]) -> Optional[float]:
    if current_price is not None and original_price is not None and original_price > 0:
        if original_price > current_price:
            return round(((original_price - current_price) / original_price) * 100.0, 2)
    return None


def calculate_price_change_percent(current_price: Optional[float], previous_price: Optional[float]) -> Optional[float]:
    if current_price is not None and previous_price is not None and previous_price > 0:
        return round(((current_price - previous_price) / previous_price) * 100.0, 2)
    return None


def detect_price_change(
    new_price: Optional[float],
    old_price: Optional[float],
    new_currency: str = "AED",
    old_currency: str = "AED",
) -> Tuple[bool, Optional[float], Optional[float]]:
    if new_price is None and old_price is None:
        return False, None, None

    if new_price == old_price and new_currency.upper() == old_currency.upper():
        return False, 0.0, 0.0

    diff = round(new_price - old_price, 2) if (new_price is not None and old_price is not None) else None
    pct = calculate_price_change_percent(new_price, old_price)
    return True, diff, pct


def validate_price_sanity(
    new_price: Optional[float],
    previous_price: Optional[float],
    max_drop_percent: float = 85.0,
    max_jump_multiplier: float = 8.0,
) -> Tuple[bool, Optional[str]]:
    if new_price is None or previous_price is None:
        return True, None

    if previous_price <= 0:
        return True, None

    drop_pct = ((previous_price - new_price) / previous_price) * 100.0
    if drop_pct >= max_drop_percent:
        return False, f"Extreme price drop detected: {drop_pct:.1f}% drop from {previous_price} to {new_price}"

    if new_price >= (previous_price * max_jump_multiplier):
        return False, f"Extreme price jump detected: {new_price / previous_price:.1f}x jump from {previous_price} to {new_price}"

    return True, None


def build_price_update_payload(
    store_id: str,
    store_sku: str,
    raw_current_price: Any,
    raw_original_price: Any = None,
    in_stock: bool = True,
    seller_name: Optional[str] = None,
    is_prime_or_express: bool = False,
    currency: str = "AED",
    url: str = "",
    raw_title: str = "",
    raw_brand: Optional[str] = None,
    raw_attributes: Optional[Dict[str, Any]] = None,
    previous_price: Optional[float] = None,
    crawled_at: Optional[str] = None,
    raise_on_anomaly: bool = True,
) -> Dict[str, Any]:
    curr_price = parse_price(raw_current_price)
    orig_price = parse_price(raw_original_price)

    is_sane, err_msg = validate_price_sanity(curr_price, previous_price)
    if not is_sane and raise_on_anomaly:
        raise ValueError(err_msg)

    if orig_price is not None and curr_price is not None and orig_price < curr_price:
        orig_price = curr_price

    attrs_json = "{}"
    if raw_attributes:
        attrs_json = json.dumps(normalize_specs(raw_attributes), ensure_ascii=False)

    utc_now = crawled_at or datetime.now(timezone.utc).isoformat()

    return {
        "StoreId": store_id,
        "StoreSku": store_sku,
        "Url": canonicalize_url(url) if url else "",
        "RawTitle": clean_title(raw_title) if raw_title else "",
        "RawBrand": normalize_brand(raw_brand),
        "CurrentPrice": curr_price,
        "OriginalPrice": orig_price,
        "InStock": bool(in_stock) if curr_price is not None else False,
        "SellerName": seller_name.strip() if seller_name else None,
        "IsPrimeOrExpress": bool(is_prime_or_express),
        "RawAttributesJson": attrs_json,
        "CrawledAt": utc_now,
        "Currency": currency.strip().upper() if currency else "AED",
    }


def build_full_listing_payload(
    store_id: str,
    store_sku: str,
    url: str,
    raw_title: str,
    raw_brand: Optional[str] = None,
    raw_current_price: Any = None,
    raw_original_price: Any = None,
    in_stock: bool = True,
    seller_name: Optional[str] = None,
    is_prime_or_express: bool = False,
    raw_specs: Optional[Dict[str, Any]] = None,
    currency: str = "AED",
    crawled_at: Optional[str] = None,
) -> Dict[str, Any]:
    clean_t = clean_title(raw_title)
    norm_brand = normalize_brand(raw_brand)
    norm_specs = normalize_specs(raw_specs)
    curr_price = parse_price(raw_current_price)
    orig_price = parse_price(raw_original_price)
    if orig_price is not None and curr_price is not None and orig_price < curr_price:
        orig_price = curr_price

    clean_u = canonicalize_url(url)
    utc_now = crawled_at or datetime.now(timezone.utc).isoformat()

    return {
        "StoreId": store_id,
        "StoreSku": store_sku,
        "Url": clean_u,
        "RawTitle": clean_t,
        "RawBrand": norm_brand,
        "CurrentPrice": curr_price,
        "OriginalPrice": orig_price,
        "InStock": bool(in_stock) if curr_price is not None else False,
        "SellerName": seller_name.strip() if seller_name else None,
        "IsPrimeOrExpress": bool(is_prime_or_express),
        "RawAttributesJson": json.dumps(norm_specs, ensure_ascii=False),
        "CrawledAt": utc_now,
        "Currency": currency.strip().upper() if currency else "AED",
    }
