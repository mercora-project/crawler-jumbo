import json
import logging
import time
from typing import Any, Dict, List, Optional
import scrapy
from scrapy import signals
from scrapy.exceptions import DontCloseSpider
from scrapy.spidermiddlewares.httperror import HttpError

from jumbo.items import ProductDetailItem
from jumbo.parsers import (
    JUMBO_AR_CATEGORIES_URL,
    JUMBO_AR_PRODUCTS_URL,
    JUMBO_EN_ATTRIBUTES_URL,
    JUMBO_EN_CATEGORIES_URL,
    JUMBO_EN_PRODUCTS_URL,
    JUMBO_PRODUCT_BATCH_SIZE,
    build_attribute_labels,
    build_attribute_lookup,
    build_batch_target_url,
    build_category_lookup,
    build_products_by_ids_query,
    build_products_by_skus_query,
    build_products_by_url_paths_query,
    chunk_values,
    extract_ids_from_batch_url,
    extract_url_path_from_jumbo_url,
    make_batch_sku,
    parse_jumbo_product,
    parse_product_hits_by_id,
)
from jumbo.services.contracts import get_store_id
from jumbo.services.redis_service import RedisService

logger = logging.getLogger("JumboElectronicsProductSpider")

REDIS_BATCH_SIZE = 2


def _parse_bool(val: Optional[str]) -> Optional[bool]:
    if val is None:
        return None
    return str(val).lower() in ("true", "1", "yes")


class ProductSpider(scrapy.Spider):
    name = "products"
    allowed_domains = ["jumbo.ae"]

    def __init__(
        self,
        countries: Optional[str] = None,
        ids: Optional[str] = None,
        sku: Optional[str] = None,
        skus: Optional[str] = None,
        url: Optional[str] = None,
        urls: Optional[str] = None,
        limit: Optional[str] = None,
        max_items: Optional[str] = None,
        idle_timeout: Optional[str] = None,
        save_to_redis: Optional[str] = None,
        push_to_backend_queue: Optional[str] = None,
        daemon: Optional[str] = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._countries_arg = countries

        raw_ids: List[str] = []
        if ids:
            for token in str(ids).split(","):
                cleaned = token.strip()
                if cleaned and cleaned not in raw_ids:
                    raw_ids.append(cleaned)
        self.ids_list = raw_ids

        raw_skus: List[str] = []
        for raw_group in (sku, skus):
            if raw_group:
                for token in str(raw_group).split(","):
                    cleaned = token.strip()
                    if cleaned and cleaned not in raw_skus:
                        raw_skus.append(cleaned)
        self.skus_list = raw_skus

        raw_urls: List[str] = []
        for raw_group in (url, urls):
            if raw_group:
                for token in str(raw_group).split(","):
                    cleaned = token.strip()
                    if cleaned and cleaned not in raw_urls:
                        raw_urls.append(cleaned)
        self.urls_list = raw_urls

        effective_limit = limit if limit is not None else max_items
        self.max_items = int(effective_limit) if effective_limit is not None else None
        self._idle_timeout_arg = float(idle_timeout) if idle_timeout is not None else None
        self.save_to_redis = _parse_bool(save_to_redis)
        self.push_to_backend_queue = _parse_bool(push_to_backend_queue)
        self._daemon_arg = _parse_bool(daemon)

        self.store_name = "jumbo"
        self.batch_size = JUMBO_PRODUCT_BATCH_SIZE
        self.direct_mode = bool(self.ids_list or self.skus_list or self.urls_list)
        self.idle_timeout = 0.0
        self.daemon_mode = False
        self.daemon_max_runtime = 172800.0
        self.daemon_poll_interval = 2.0
        self.seen_reset_idle_seconds = 180.0
        self.started_at = time.monotonic()
        self.seen_reset_done = False

        self.redis_host = "localhost"
        self.redis_port = 6379
        self.redis_db = 0
        self.redis_key_prefix = "mercora"
        self.effective_save_to_redis = True

        self.target_countries: Dict[str, Dict[str, Any]] = {}
        self.default_country: Dict[str, Any] = {
            "code": "ae",
            "name": "Jumbo Electronics (AE)",
            "prefix": "ae-en",
            "domain": "jumbo.ae",
            "currency": "AED",
            "accept_language": "en-AE,en;q=0.9",
            "store_id": get_store_id("jumbo", "ae"),
        }

        self.en_cat_map: Dict[int, Dict[str, Any]] = {}
        self.ar_cat_map: Dict[int, Dict[str, Any]] = {}
        self.attr_map: Dict[str, Dict[str, str]] = {}
        self.attr_labels: Dict[str, str] = {}
        self._pending_metadata = 0
        self._metadata_ready = False
        self._metadata_failed = False

        self.redis_service: Optional[RedisService] = None
        self.streaming_redis = False
        self.scheduled_count = 0
        self.seen_skus: set[str] = set()
        self.seen_keys: set[tuple[str, str]] = set()
        self.idle_since: Optional[float] = None

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        spider._init_from_settings(crawler.settings)
        crawler.signals.connect(spider.spider_idle, signal=signals.spider_idle)
        return spider

    def _init_from_settings(self, settings) -> None:
        self.store_name = settings.get("STORE_NAME", "jumbo")
        self.batch_size = settings.getint("JUMBO_PRODUCT_BATCH_SIZE", JUMBO_PRODUCT_BATCH_SIZE)
        self.idle_timeout = (
            self._idle_timeout_arg
            if self._idle_timeout_arg is not None
            else settings.getfloat("QUEUE_IDLE_TIMEOUT", 0.0)
        )
        self.daemon_max_runtime = settings.getfloat("DAEMON_MAX_RUNTIME_SECONDS", 172800.0)
        self.daemon_poll_interval = settings.getfloat("DAEMON_POLL_INTERVAL_SECONDS", 2.0)
        self.seen_reset_idle_seconds = settings.getfloat("SEEN_RESET_IDLE_SECONDS", 180.0)

        if self._daemon_arg is not None:
            self.daemon_mode = bool(self._daemon_arg) and (not self.direct_mode)
        else:
            self.daemon_mode = (not self.direct_mode) and (self.max_items is None)

        self.redis_host = settings.get("REDIS_HOST", "localhost")
        self.redis_port = settings.getint("REDIS_PORT", 6379)
        self.redis_db = settings.getint("REDIS_DB", 0)
        self.redis_key_prefix = settings.get("REDIS_KEY_PREFIX", "mercora")
        self.effective_save_to_redis = (
            self.save_to_redis
            if self.save_to_redis is not None
            else settings.getbool("SAVE_TO_REDIS", True)
        )

        countries_map = settings.getdict("COUNTRIES")
        default_codes = settings.getlist("DEFAULT_COUNTRIES") or ["ae"]
        selected_codes = (
            [c.strip().lower() for c in self._countries_arg.split(",") if c.strip()]
            if self._countries_arg
            else default_codes
        )
        self.target_countries = {
            code: countries_map[code] for code in selected_codes if code in countries_map
        }
        if self.target_countries:
            self.default_country = next(iter(self.target_countries.values()))

    def _get_redis_service(self) -> Optional[RedisService]:
        if self.redis_service is None:
            key_root = self.redis_key_prefix.split(":")[0] if ":" in self.redis_key_prefix else self.redis_key_prefix
            svc = RedisService(
                host=self.redis_host,
                port=self.redis_port,
                db=self.redis_db,
                key_prefix=key_root,
            )
            if svc.is_connected():
                self.redis_service = svc
        return self.redis_service

    @staticmethod
    def _json_headers(country: Dict[str, Any]) -> Dict[str, str]:
        return {
            "Accept": "application/json, */*;q=0.8",
            "Content-Type": "application/json",
            "Accept-Language": country.get("accept_language", "en-AE,en;q=0.9"),
        }

    def _build_metadata_requests(self) -> List[scrapy.Request]:
        headers = self._json_headers(self.default_country)
        return [
            scrapy.Request(
                url=JUMBO_EN_CATEGORIES_URL,
                method="POST",
                body=json.dumps({"size": 1000}),
                callback=self.parse_en_categories,
                errback=self.handle_metadata_error,
                dont_filter=True,
                meta={"meta_kind": "en_categories", "extra_headers": headers},
            ),
            scrapy.Request(
                url=JUMBO_AR_CATEGORIES_URL,
                method="POST",
                body=json.dumps({"size": 1000}),
                callback=self.parse_ar_categories,
                errback=self.handle_metadata_error,
                dont_filter=True,
                meta={"meta_kind": "ar_categories", "extra_headers": headers},
            ),
            scrapy.Request(
                url=JUMBO_EN_ATTRIBUTES_URL,
                method="POST",
                body=json.dumps({"size": 1000}),
                callback=self.parse_en_attributes,
                errback=self.handle_metadata_error,
                dont_filter=True,
                meta={"meta_kind": "en_attributes", "extra_headers": headers},
            ),
        ]

    def _make_en_batch_request(self, target: Dict[str, Any]) -> Optional[scrapy.Request]:
        c_code = str(target.get("country_code") or self.default_country.get("code", "ae")).strip().lower()
        country = self.target_countries.get(c_code, self.default_country)

        batch_ids = target.get("ids") or extract_ids_from_batch_url(target.get("url") or "")
        batch_skus = target.get("skus") or []
        batch_url_paths = target.get("url_paths") or []
        raw_sku = str(target.get("sku") or "").strip()

        if batch_ids:
            query_body = build_products_by_ids_query(batch_ids)
        elif batch_skus:
            query_body = build_products_by_skus_query(batch_skus)
        elif batch_url_paths:
            query_body = build_products_by_url_paths_query(batch_url_paths)
        elif raw_sku and not raw_sku.startswith("batch:"):
            tokens = [t.strip() for t in raw_sku.split(",") if t.strip()]
            if not tokens:
                return None
            query_body = build_products_by_skus_query(tokens)
        else:
            url_path = extract_url_path_from_jumbo_url(target.get("url") or "")
            if url_path:
                query_body = build_products_by_url_paths_query([url_path])
            else:
                if not raw_sku:
                    return None
                tokens = [t.strip() for t in raw_sku.split(",") if t.strip()]
                if not tokens:
                    return None
                query_body = build_products_by_skus_query(tokens)

        return scrapy.Request(
            url=JUMBO_EN_PRODUCTS_URL,
            method="POST",
            body=json.dumps(query_body),
            callback=self.parse_en_batch,
            errback=self.handle_request_error,
            dont_filter=True,
            meta={
                "sku": target.get("sku") or "",
                "country": country,
                "extra_headers": self._json_headers(country),
            },
        )

    def _load_direct_targets(self) -> List[Dict[str, Any]]:
        targets: List[Dict[str, Any]] = []
        c_code = str(self.default_country.get("code", "ae")).strip().lower()

        if self.ids_list:
            for chunk in chunk_values(self.ids_list, batch_size=self.batch_size):
                batch_sku = make_batch_sku(c_code, chunk)
                targets.append({"sku": batch_sku, "ids": chunk, "url": build_batch_target_url(chunk), "country_code": c_code})

        if self.skus_list:
            for chunk in chunk_values(self.skus_list, batch_size=self.batch_size):
                batch_sku = make_batch_sku(c_code, chunk)
                targets.append({"sku": batch_sku, "skus": chunk, "country_code": c_code})

        url_paths: List[str] = []
        for raw_url in self.urls_list:
            extracted_ids = extract_ids_from_batch_url(raw_url)
            if extracted_ids:
                targets.append({"sku": make_batch_sku(c_code, extracted_ids), "ids": extracted_ids, "url": raw_url, "country_code": c_code})
                continue
            url_path = extract_url_path_from_jumbo_url(raw_url)
            if url_path:
                url_paths.append(url_path)

        if url_paths:
            for chunk in chunk_values(url_paths, batch_size=self.batch_size):
                targets.append({"sku": make_batch_sku(c_code, chunk), "url_paths": chunk, "country_code": c_code})
        return targets

    def _pop_redis_batch(self) -> List[Dict[str, Any]]:
        svc = self._get_redis_service()
        if not svc:
            return []

        remaining = (self.max_items - self.scheduled_count) if self.max_items is not None else REDIS_BATCH_SIZE
        if remaining <= 0:
            return []

        batch_limit = min(REDIS_BATCH_SIZE, remaining)
        targets: List[Dict[str, Any]] = []
        for c_code in self.target_countries:
            while len(targets) < batch_limit:
                popped = svc.pop_crawl_targets(self.store_name, c_code, batch_size=batch_limit - len(targets))
                if not popped:
                    break
                for item in popped:
                    sku = (item.get("sku") or "").strip()
                    item_country = (item.get("country_code") or c_code).strip().lower()
                    if sku and (
                        (item_country, sku) in self.seen_keys
                        or svc.is_crawled(self.store_name, item_country, sku)
                    ):
                        continue
                    if sku:
                        self.seen_skus.add(sku)
                        self.seen_keys.add((item_country, sku))
                    targets.append(item)
        return targets

    def _dispatch_after_metadata(self):
        self._metadata_ready = True
        self.logger.info(
            "Jumbo metadata ready | en_cats=%d | ar_cats=%d | attrs=%d",
            len(self.en_cat_map),
            len(self.ar_cat_map),
            len(self.attr_map),
        )

        if self.direct_mode:
            for target in self._load_direct_targets():
                if self.max_items is not None and self.scheduled_count >= self.max_items:
                    break
                req = self._make_en_batch_request(target)
                if req:
                    self.scheduled_count += 1
                    yield req
            return

        svc = self._get_redis_service()
        if not svc:
            self.logger.warning("No direct IDs/SKUs provided and Redis is unavailable. Exiting.")
            return

        self.streaming_redis = True
        for target in self._pop_redis_batch():
            req = self._make_en_batch_request(target)
            if req:
                self.scheduled_count += 1
                yield req

    async def start(self):
        key_root = self.redis_key_prefix.split(":")[0] if ":" in self.redis_key_prefix else self.redis_key_prefix
        queue_keys = [
            f"{key_root}:{self.store_name}:{c_code}:urls_to_crawl"
            for c_code in self.target_countries
        ]
        self.logger.info(
            "ProductSpider started | countries=%s | daemon=%s | Polling urls_to_crawl key(s): %s",
            list(self.target_countries.keys()),
            self.daemon_mode,
            queue_keys,
        )

        meta_reqs = self._build_metadata_requests()
        self._pending_metadata = len(meta_reqs)
        for req in meta_reqs:
            yield req

    def parse_en_categories(self, response):
        self.en_cat_map = build_category_lookup(response.text)
        if not self.en_cat_map:
            self._metadata_failed = True
            self.logger.error("Loaded 0 entries for Jumbo metadata (en_categories)")
        yield from self._on_metadata_done()

    def parse_ar_categories(self, response):
        self.ar_cat_map = build_category_lookup(response.text)
        if not self.ar_cat_map:
            self._metadata_failed = True
            self.logger.error("Loaded 0 entries for Jumbo metadata (ar_categories)")
        yield from self._on_metadata_done()

    def parse_en_attributes(self, response):
        self.attr_map = build_attribute_lookup(response.text)
        self.attr_labels = build_attribute_labels(response.text)
        if not self.attr_map:
            self._metadata_failed = True
            self.logger.error("Loaded 0 entries for Jumbo metadata (en_attributes)")
        yield from self._on_metadata_done()

    def handle_metadata_error(self, failure):
        kind = failure.request.meta.get("meta_kind", "unknown")
        self._metadata_failed = True
        self.logger.error("Failed to load Jumbo metadata (%s): %s", kind, failure.value)
        yield from self._on_metadata_done()

    def _on_metadata_done(self):
        self._pending_metadata = max(0, self._pending_metadata - 1)
        if self._pending_metadata == 0 and not self._metadata_ready:
            if self._metadata_failed or not self.en_cat_map or not self.ar_cat_map or not self.attr_map:
                self.logger.error("Jumbo startup metadata incomplete; closing spider cleanly.")
                if self.crawler and getattr(self.crawler, "engine", None):
                    self.crawler.engine.close_spider(self, reason="metadata_load_failed")
                return
            yield from self._dispatch_after_metadata()

    def spider_idle(self, spider=None):
        if not self.streaming_redis:
            return
        if self.max_items is not None and self.scheduled_count >= self.max_items:
            return

        batch = self._pop_redis_batch()
        if batch:
            self.idle_since = None
            self.seen_reset_done = False
            for target in batch:
                req = self._make_en_batch_request(target)
                if req:
                    self.scheduled_count += 1
                    self.crawler.engine.crawl(req)
            raise DontCloseSpider

        if self.idle_since is None:
            self.idle_since = time.monotonic()

        if not self.daemon_mode:
            if self.idle_timeout > 0:
                if (time.monotonic() - self.idle_since) < self.idle_timeout:
                    if self.daemon_poll_interval > 0:
                        time.sleep(min(self.daemon_poll_interval, self.idle_timeout))
                    raise DontCloseSpider
            self.logger.info("Queue empty; closing ProductSpider.")
            return

        if not self.seen_reset_done and (time.monotonic() - self.idle_since) >= self.seen_reset_idle_seconds:
            self.seen_skus.clear()
            self.seen_keys.clear()
            svc = self._get_redis_service()
            if svc:
                for c_code in self.target_countries:
                    svc.reset_crawled_set(self.store_name, c_code)
            self.seen_reset_done = True
            self.logger.info(
                "Idle for %ds; reset seen/crawled memory in Redis and RAM.",
                int(self.seen_reset_idle_seconds),
            )

        if (time.monotonic() - self.started_at) >= self.daemon_max_runtime:
            self.logger.info("Daemon max runtime (48h) reached. Exiting cleanly.")
            return

        if self.daemon_poll_interval > 0:
            time.sleep(self.daemon_poll_interval)
        raise DontCloseSpider

    def parse_en_batch(self, response):
        country = response.meta["country"]
        en_docs_by_id = parse_product_hits_by_id(response.text)
        if not en_docs_by_id:
            return

        ids = list(en_docs_by_id.keys())
        yield scrapy.Request(
            url=JUMBO_AR_PRODUCTS_URL,
            method="POST",
            body=json.dumps(build_products_by_ids_query(ids, size=len(ids))),
            callback=self.parse_ar_batch,
            errback=self.handle_ar_error,
            dont_filter=True,
            meta={
                "country": country,
                "en_docs_by_id": en_docs_by_id,
                "extra_headers": self._json_headers(country),
            },
        )

    def _yield_paired_items(self, en_docs_by_id: Dict[str, Dict[str, Any]], ar_docs_by_id: Dict[str, Dict[str, Any]], country: Dict[str, Any]):
        for doc_id, en_doc in en_docs_by_id.items():
            ar_doc = ar_docs_by_id.get(doc_id)
            parsed = parse_jumbo_product(
                en_doc=en_doc,
                ar_doc=ar_doc,
                en_cat_map=self.en_cat_map,
                ar_cat_map=self.ar_cat_map,
                attr_map=self.attr_map,
                attr_labels=self.attr_labels,
                country=country,
            )
            if parsed is not None:
                yield ProductDetailItem(**parsed)

    def parse_ar_batch(self, response):
        country = response.meta["country"]
        en_docs_by_id = response.meta["en_docs_by_id"]
        ar_docs_by_id = parse_product_hits_by_id(response.text)
        yield from self._yield_paired_items(en_docs_by_id, ar_docs_by_id, country)

    def handle_ar_error(self, failure):
        meta = failure.request.meta
        country = meta["country"]
        en_docs_by_id = meta["en_docs_by_id"]
        self.logger.warning("Jumbo AR batch failed (%s); emitting EN-only items", failure.value)
        yield from self._yield_paired_items(en_docs_by_id, {}, country)

    def handle_request_error(self, failure):
        if failure.check(HttpError):
            response = failure.value.response
            self.logger.error(
                "Request failed (status=%s, url=%s): %s",
                response.status,
                response.url,
                failure.value,
            )
            return
        self.logger.error("Request failed (%s): %s", failure.request.url, failure.value)
