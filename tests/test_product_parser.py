import json

from jumbo.parsers import (
    PRODUCT_SOURCE_EXCLUDES,
    build_attribute_labels,
    build_attribute_lookup,
    build_category_lookup,
    build_products_by_ids_query,
    build_products_by_skus_query,
    build_products_by_url_paths_query,
    decode_attribute_value,
    extract_features,
    extract_images,
    extract_prices,
    extract_url_path_from_jumbo_url,
    extract_valid_gtin,
    parse_jumbo_product,
    reconstruct_breadcrumbs,
)
from jumbo.services.contracts import ProductDetail, ScrapedListingRecord, get_store_id


AE_COUNTRY = {
    "code": "ae",
    "currency": "AED",
    "store_id": get_store_id("jumbo", "ae"),
}


def test_extract_valid_gtin_normalization_and_validation():
    # 13-digit valid EAN
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "6942138948646", "UOM": "EA"}])) == "6942138948646"
    # 11-digit UPC-A stripped leading zero -> left-padded to 12 digits
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "72067160003", "UOM": "EA"}])) == "072067160003"
    # Invalid check digit -> None
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "6942138948647", "UOM": "EA"}])) is None
    # Empty JSON array -> None
    assert extract_valid_gtin("[]") is None
    # Short ERP code -> None
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "12345", "UOM": "EA"}])) is None


def test_extract_prices_edge_cases():
    # cost > current_price -> original_price = cost
    assert extract_prices({"final_price_incl_tax": 3499.0, "cost": 3999.0}) == (3499.0, 3999.0)
    # cost < current_price -> original_price = None
    assert extract_prices({"final_price_incl_tax": 3499.0, "cost": 2999.0}) == (3499.0, None)
    # cost == 0 -> original_price = None
    assert extract_prices({"final_price_incl_tax": 3499.0, "cost": 0}) == (3499.0, None)
    # fallback to final_price when final_price_incl_tax missing
    assert extract_prices({"final_price": 199.0, "cost": 249.0}) == (199.0, 249.0)
    # zero/missing price -> (None, None)
    assert extract_prices({"final_price_incl_tax": 0, "final_price": 0}) == (None, None)


def test_reconstruct_breadcrumbs_en_and_ar():
    en_body = {
        "hits": {
            "hits": [
                {"_source": {"id": 1, "name": "Root", "parent_id": 0, "level": 0}},
                {"_source": {"id": 2, "name": "Default", "parent_id": 1, "level": 1}},
                {"_source": {"id": 10, "name": " Mobiles & Tablets ", "parent_id": 2, "level": 2}},
                {"_source": {"id": 20, "name": "Smartphones ", "parent_id": 10, "level": 3}},
            ]
        }
    }
    ar_body = {
        "hits": {
            "hits": [
                {"_source": {"id": 1, "name": "Root", "parent_id": 0, "level": 0}},
                {"_source": {"id": 2, "name": "Default", "parent_id": 1, "level": 1}},
                {"_source": {"id": 10, "name": " الهواتف والأجهزة اللوحية ", "parent_id": 2, "level": 2}},
                {"_source": {"id": 20, "name": " الهواتف الذكية ", "parent_id": 10, "level": 3}},
            ]
        }
    }
    en_map = build_category_lookup(en_body)
    ar_map = build_category_lookup(ar_body)

    assert reconstruct_breadcrumbs([2, 10, 20], en_map) == ["Mobiles & Tablets", "Smartphones"]
    assert reconstruct_breadcrumbs([2, 10, 20], ar_map) == ["الهواتف والأجهزة اللوحية", "الهواتف الذكية"]


def test_attribute_decoding_and_full_product_mapping():
    attr_body = {
        "hits": {
            "hits": [
                {
                    "_source": {
                        "attribute_code": "RAM",
                        "default_frontend_label": " RAM Size ",
                        "options": [{"value": "101", "label": " 8GB "}],
                    }
                },
                {
                    "_source": {
                        "attribute_code": "Brand",
                        "default_frontend_label": "Brand",
                        "options": [{"value": "55", "label": " Samsung "}],
                    }
                },
                {
                    "_source": {
                        "attribute_code": "color",
                        "default_frontend_label": " Color ",
                        "options": [{"value": "7", "label": " Titanium Black "}],
                    }
                },
                {
                    "_source": {
                        "attribute_code": "DisplayType",
                        "default_frontend_label": " Display Type ",
                        "options": [],
                    }
                },
            ]
        }
    }
    attr_map = build_attribute_lookup(attr_body)
    attr_labels = build_attribute_labels(attr_body)
    assert attr_labels["DisplayType"] == "Display Type"
    assert attr_labels["RAM"] == "RAM Size"
    assert decode_attribute_value("RAM", 101, attr_map) == "8GB"
    assert decode_attribute_value("color", [7], attr_map) == "Titanium Black"

    en_doc = {
        "id": 99001,
        "sku": "JMB-S25U-256",
        "name": "Samsung Galaxy S25 Ultra 256GB",
        "ItemNumber": "SM-S938B",
        "ParentItemNumber": "PAR-S25U",
        "BrandCode": "",
        "Brand": 55,
        "BarCodes": json.dumps([{"BarCodeValue": "72067160003", "UOM": "EA"}]),
        "final_price_incl_tax": 4499.0,
        "cost": 5099.0,
        "stock": {"is_in_stock": True, "qty": 12},
        "url_path": "/samsung-galaxy-s25-ultra-256gb.html",
        "media_gallery": [
            {"typ": "image", "pos": 2, "image": "/s/2/s25_side.jpg"},
            {"typ": "video", "pos": 1, "image": "/s/2/s25.mp4"},
            {"typ": "image", "pos": 1, "image": "/s/2/s25_front.jpg"},
        ],
        "KeyProductFeatures": "6.9 inch AMOLED; 200MP Camera; ; 5000mAh Battery",
        "RAM": 101,
        "color": [7],
        "category_ids": [2, 10, 20],
    }
    ar_doc = {"id": 99001, "name": "سامسونج جالاكسي إس 25 ألترا", "category_ids": [2, 10, 20]}

    en_map = build_category_lookup(
        {
            "hits": {
                "hits": [
                    {"_source": {"id": 2, "name": "Default", "parent_id": 1, "level": 1}},
                    {"_source": {"id": 10, "name": "Mobiles", "parent_id": 2, "level": 2}},
                    {"_source": {"id": 20, "name": "Smartphones", "parent_id": 10, "level": 3}},
                ]
            }
        }
    )
    ar_map = build_category_lookup(
        {
            "hits": {
                "hits": [
                    {"_source": {"id": 2, "name": "Default", "parent_id": 1, "level": 1}},
                    {"_source": {"id": 10, "name": "الهواتف", "parent_id": 2, "level": 2}},
                    {"_source": {"id": 20, "name": "الهواتف الذكية", "parent_id": 10, "level": 3}},
                ]
            }
        }
    )

    assert extract_images(en_doc) == [
        "https://mcprod.jumbo.ae/media/catalog/product/s/2/s25_front.jpg",
        "https://mcprod.jumbo.ae/media/catalog/product/s/2/s25_side.jpg",
    ]
    assert extract_features(en_doc) == ["6.9 inch AMOLED", "200MP Camera", "5000mAh Battery"]

    parsed = parse_jumbo_product(
        en_doc,
        ar_doc=ar_doc,
        en_cat_map=en_map,
        ar_cat_map=ar_map,
        attr_map=attr_map,
        attr_labels=attr_labels,
        country=AE_COUNTRY,
    )
    assert parsed is not None
    assert parsed["sku"] == "JMB-S25U-256"
    assert parsed["brand"] == "Samsung"
    assert parsed["model_number"] is None
    assert parsed["current_price"] == 4499.0
    assert parsed["original_price"] == 5099.0
    assert parsed["in_stock"] is True
    assert parsed["seller_name"] == "Jumbo Electronics"
    assert parsed["url"] == "https://www.jumbo.ae/samsung-galaxy-s25-ultra-256gb.html"

    attrs = json.loads(parsed["raw_attributes_json"])
    assert attrs["external_id"] == "99001"
    assert attrs["item_number"] == "SM-S938B"
    assert attrs["parent_item_number"] == "PAR-S25U"
    assert attrs["family_id"] == "PAR-S25U"
    assert attrs["model_number"] is None
    assert attrs["mpn"] is None
    assert attrs["gtin"] == "072067160003"
    assert attrs["ean_or_upc"] == "072067160003"
    assert attrs["name_ar"] == "سامسونج جالاكسي إس 25 ألترا"
    assert attrs["category_path"] == "Mobiles > Smartphones"
    assert attrs["category_path_ar"] == "الهواتف > الهواتف الذكية"
    assert attrs["stock_qty"] == 12
    assert attrs["variant_dimensions"] == {"color": "Titanium Black", "ram": "8GB"}
    assert attrs["specs"]["Ram Size"] == "8 GB"
    assert attrs["specs"]["Color"] == "Titanium Black"

    assert extract_url_path_from_jumbo_url("https://www.jumbo.ae/nikon-z5.html") == "nikon-z5.html"
    assert extract_url_path_from_jumbo_url("https://www.jumbo.ae/api/catalog/magento_en/product/_search?ids=1") is None
    assert build_products_by_url_paths_query(["nikon-z5.html"]) == {
        "size": 1,
        "_source": {"excludes": PRODUCT_SOURCE_EXCLUDES},
        "query": {"terms": {"url_path": ["nikon-z5.html"]}},
    }
    assert build_products_by_ids_query([123])["_source"] == {"excludes": PRODUCT_SOURCE_EXCLUDES}
    assert build_products_by_skus_query(["ABC"])["_source"] == {"excludes": PRODUCT_SOURCE_EXCLUDES}

    record = ScrapedListingRecord.from_product_detail(ProductDetail(**parsed)).to_backend_dict()
    assert record["StoreId"] == AE_COUNTRY["store_id"]
    assert record["StoreSku"] == "JMB-S25U-256"
    assert record["Currency"] == "AED"
    assert record["CurrentPrice"] == 4499.0
    assert record["OriginalPrice"] == 5099.0


def test_brand_attribute_label_preferred_over_brand_code():
    attr_map = {"Brand": {"42": "Honeywell"}}

    doc_both = {
        "id": 2105,
        "sku": "HNW-1",
        "name": "Honeywell Purifier",
        "Brand": 42,
        "BrandCode": "Hnw",
        "final_price_incl_tax": 499.0,
    }
    parsed_both = parse_jumbo_product(doc_both, attr_map=attr_map, country=AE_COUNTRY)
    assert parsed_both is not None
    assert parsed_both["brand"] == "Honeywell"

    doc_fallback = {
        "id": 2106,
        "sku": "HNW-2",
        "name": "Fallback Brand Item",
        "Brand": None,
        "BrandCode": "Sony",
        "final_price_incl_tax": 199.0,
    }
    parsed_fallback = parse_jumbo_product(doc_fallback, attr_map=attr_map, country=AE_COUNTRY)
    assert parsed_fallback is not None
    assert parsed_fallback["brand"] == "Sony"


def test_extract_valid_gtin_rejects_restricted_gs1_prefixes():
    # Restricted EAN-13 (02, 04, 20-29) even when mod-10 valid
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "2002820120010"}])) is None
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "0200000000004"}])) is None
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "0400000000008"}])) is None
    # Restricted UPC-A (leading 2 or 4)
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "200000000004"}])) is None
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "400000000008"}])) is None
    # Restricted EAN-8 (leading 0 or 2)
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "20000004"}])) is None
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "00000000"}])) is None
    # Valid EAN-13 still passes
    assert extract_valid_gtin(json.dumps([{"BarCodeValue": "6942138948646"}])) == "6942138948646"


def test_decode_attribute_value_drops_unknown_numeric_option_id():
    attr_map = {"RAM": {"101": "8GB", "102": "16GB"}}
    assert decode_attribute_value("RAM", "101", attr_map) == "8GB"
    assert decode_attribute_value("RAM", 9999, attr_map) is None
    assert decode_attribute_value("RAM", [9999, 102], attr_map) == "16GB"
    # Non-select attribute not in attr_map still keeps string value
    assert decode_attribute_value("Weight", "250g", attr_map) == "250g"


def test_extract_images_fallback_and_ignores_no_selection():
    doc = {
        "media_gallery": [],
        "image": "no_selection",
        "small_image": "/p/r/prod_small.jpg",
        "thumbnail": "/p/r/prod_thumb.jpg",
    }
    assert extract_images(doc) == [
        "https://mcprod.jumbo.ae/media/catalog/product/p/r/prod_small.jpg",
        "https://mcprod.jumbo.ae/media/catalog/product/p/r/prod_thumb.jpg",
    ]


def test_product_parser_html_unescape_categories_and_url_key_fallback():
    cat_map = build_category_lookup(
        {
            "hits": {
                "hits": [
                    {"_source": {"id": 10, "name": "TV &amp; Audio", "parent_id": 2, "level": 2}},
                ]
            }
        }
    )
    assert cat_map[10]["name"] == "TV & Audio"

    doc = {
        "id": 555,
        "sku": "SKU-555",
        "name": "Sample TV",
        "final_price_incl_tax": 999.0,
        "url_path": "",
        "url_key": "sample-tv-slug",
        "category_ids": [10],
    }
    ar_doc = {"id": 555, "name": "تلفزيون  &amp; شاشة"}
    parsed = parse_jumbo_product(doc, ar_doc=ar_doc, en_cat_map=cat_map, country=AE_COUNTRY)
    assert parsed is not None
    assert parsed["url"] == "https://www.jumbo.ae/sample-tv-slug.html"
    attrs = json.loads(parsed["raw_attributes_json"])
    assert attrs["name_ar"] == "تلفزيون & شاشة"
    assert attrs["breadcrumbs"] == ["TV & Audio"]


def test_loop_b_sku_precedence_and_metadata_failure_shutdown(monkeypatch):
    from unittest.mock import MagicMock
    from scrapy.crawler import Crawler
    from scrapy.utils.project import get_project_settings
    from twisted.python.failure import Failure
    from jumbo.spiders.product_spider import ProductSpider

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "jumbo.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)
    spider = ProductSpider.from_crawler(crawler, save_to_redis="false")
    spider.crawler.engine = MagicMock()

    # Non-batch sku takes precedence over url_path
    req = spider._make_en_batch_request(
        {
            "sku": "REAL-SKU-123",
            "url": "https://www.jumbo.ae/old-seo-slug.html",
            "country_code": "ae",
        }
    )
    assert req is not None
    body = json.loads(req.body)
    assert body["query"] == {"terms": {"sku": ["REAL-SKU-123"]}}

    # Batch sku falls through to url_path
    req_batch = spider._make_en_batch_request(
        {
            "sku": "batch:ae:deadbeef",
            "url": "https://www.jumbo.ae/current-seo-slug.html",
            "country_code": "ae",
        }
    )
    assert req_batch is not None
    assert json.loads(req_batch.body)["query"] == {"terms": {"url_path": ["current-seo-slug.html"]}}

    # Metadata failure triggers clean spider close
    meta_reqs = spider._build_metadata_requests()
    assert json.loads(meta_reqs[2].body)["size"] == 1000
    spider._pending_metadata = 1
    fail = Failure(RuntimeError("ES 500"))
    fail.request = meta_reqs[0]
    list(spider.handle_metadata_error(fail))
    spider.crawler.engine.close_spider.assert_called_once_with(spider, reason="metadata_load_failed")
