import json
import logging
import time
from typing import Any, Dict, List, Optional, Tuple
import scrapy
from scrapy import signals
from scrapy.exceptions import DontCloseSpider
from scrapy.spidermiddlewares.httperror import HttpError

from jumbo.items import DiscoveredUrlItem
from jumbo.parsers import (
    JUMBO_DISCOVERY_PAGE_SIZE,
    JUMBO_EN_PRODUCTS_URL,
    JUMBO_PRODUCT_BATCH_SIZE,
    build_batch_target_url,
    build_discovery_query,
    chunk_values,
    make_batch_sku,
    parse_discovery_page,
)
from jumbo.services.redis_service import RedisService

logger = logging.getLogger("JumboElectronicsCategoryUrlSpider")


def _parse_bool(val: Optional[str]) -> Optional[bool]:
    if val is None:
        return None
    return str(val).lower() in ("true", "1", "yes")


class CategoryUrlSpider(scrapy.Spider):
    name = "category_urls"
    allowed_domains = ["jumbo.ae"]

    def __init__(
        self,
        countries: Optional[str] = None,
        categories: Optional[str] = None,
        urls: Optional[str] = None,
        max_pages: Optional[str] = None,
        in_stock_only: Optional[str] = None,
        save_to_redis: Optional[str] = None,
        daemon: Optional[str] = None,
        one_shot: Optional[str] = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._countries_arg = countries
        self._categories_arg = categories
        self._urls_arg = [u.strip() for u in urls.split(",") if u.strip()] if urls else []
        self._max_pages_arg = int(max_pages) if max_pages is not None else None
        self._in_stock_only_arg = bool(_parse_bool(in_stock_only)) if in_stock_only is not None else False
        self.save_to_redis = _parse_bool(save_to_redis)
        self._daemon_arg = _parse_bool(daemon)
        self._one_shot_arg = bool(_parse_bool(one_shot)) if one_shot is not None else False
        self.has_initial_seed = bool(
            self._countries_arg or self._categories_arg or self._urls_arg or in_stock_only is not None
        )

        self.store_name = "jumbo"
        self.page_size = JUMBO_DISCOVERY_PAGE_SIZE
        self.batch_size = JUMBO_PRODUCT_BATCH_SIZE
        self.max_pages: Optional[int] = None
        self._default_max_pages: Optional[int] = None
        self.active_in_stock_only = self._in_stock_only_arg
        self.daemon_mode = False
        self.daemon_max_runtime = 172800.0
        self.daemon_poll_interval = 2.0
        self.started_at = time.monotonic()
        self.active_job_countries: List[str] = []

        self.redis_host = "localhost"
        self.redis_port = 6379
        self.redis_db = 0
        self.redis_key_prefix = "mercora"
        self.redis_service: Optional[RedisService] = None

        self.countries_map: Dict[str, Dict[str, Any]] = {}
        self.target_countries: List[Dict[str, Any]] = []
        self.discovered_keys: set[str] = set()
        self.total_discovered = 0
        self.total_batches = 0

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        spider._init_from_settings(crawler.settings)
        crawler.signals.connect(spider.spider_idle, signal=signals.spider_idle)
        return spider

    def _init_from_settings(self, settings) -> None:
        self.store_name = settings.get("STORE_NAME", "jumbo")
        self.page_size = settings.getint("JUMBO_DISCOVERY_PAGE_SIZE", JUMBO_DISCOVERY_PAGE_SIZE)
        self.batch_size = settings.getint("JUMBO_PRODUCT_BATCH_SIZE", JUMBO_PRODUCT_BATCH_SIZE)
        configured_max = settings.getint("MAX_PAGES_PER_CATEGORY", 0)
        self._default_max_pages = configured_max if configured_max > 0 else None
        self.max_pages = self._max_pages_arg if self._max_pages_arg is not None else self._default_max_pages
        self.daemon_max_runtime = settings.getfloat("DAEMON_MAX_RUNTIME_SECONDS", 172800.0)
        self.daemon_poll_interval = settings.getfloat("DAEMON_POLL_INTERVAL_SECONDS", 2.0)

        self.redis_host = settings.get("REDIS_HOST", "localhost")
        self.redis_port = settings.getint("REDIS_PORT", 6379)
        self.redis_db = settings.getint("REDIS_DB", 0)
        prefix = settings.get("REDIS_KEY_PREFIX", "mercora")
        self.redis_key_prefix = prefix.split(":")[0] if ":" in prefix else prefix

        self.countries_map = settings.getdict("COUNTRIES")
        default_codes = settings.getlist("DEFAULT_COUNTRIES") or ["ae"]
        selected_codes = (
            [c.strip().lower() for c in self._countries_arg.split(",") if c.strip()]
            if self._countries_arg
            else default_codes
        )
        self.target_countries = [
            self.countries_map[code] for code in selected_codes if code in self.countries_map
        ]

        if self.save_to_redis is not False:
            svc = RedisService(
                host=self.redis_host,
                port=self.redis_port,
                db=self.redis_db,
                key_prefix=self.redis_key_prefix,
            )
            if svc.is_connected():
                self.redis_service = svc

        if self.save_to_redis is False or self._one_shot_arg:
            self.daemon_mode = False
        elif self._daemon_arg is not None:
            self.daemon_mode = bool(self._daemon_arg)
        else:
            self.daemon_mode = self.redis_service is not None

    def _resolve_job(self, job: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Optional[int], bool]:
        raw_countries = job.get("countries") or ([job["country"]] if job.get("country") else None)
        if raw_countries:
            expanded: List[str] = []
            for raw in raw_countries:
                code = str(raw).strip().lower()
                if code == "all":
                    for k in self.countries_map:
                        if k not in expanded:
                            expanded.append(k)
                elif code in self.countries_map and code not in expanded:
                    expanded.append(code)
            countries = [self.countries_map[c] for c in expanded]
        else:
            countries = list(self.target_countries)

        job_max_pages = int(job["max_pages"]) if job.get("max_pages") is not None else None
        mode = str(job.get("mode") or "").strip().lower()
        in_stock_only = bool(job.get("in_stock_only")) or mode in ("in_stock", "in_stock_only")
        return countries, job_max_pages, in_stock_only

    def _build_discovery_request(
        self,
        country: Dict[str, Any],
        page: int = 1,
        search_after: Optional[List[Any]] = None,
        in_stock_only: bool = False,
    ) -> scrapy.Request:
        body = json.dumps(
            build_discovery_query(
                search_after=search_after,
                size=self.page_size,
                in_stock_only=in_stock_only,
            )
        )
        return scrapy.Request(
            url=JUMBO_EN_PRODUCTS_URL,
            method="POST",
            body=body,
            callback=self.parse_discovery_page,
            errback=self.handle_request_error,
            dont_filter=True,
            meta={
                "country": country,
                "page": page,
                "in_stock_only": in_stock_only,
                "extra_headers": {
                    "Accept": "application/json, */*;q=0.8",
                    "Content-Type": "application/json",
                    "Accept-Language": country.get("accept_language", "en-AE,en;q=0.9"),
                },
            },
        )

    async def start(self):
        start_key = (
            self.redis_service.get_start_url_key(self.store_name)
            if self.redis_service
            else f"mercora:{self.store_name}:start_url"
        )
        self.logger.info(
            "CategoryUrlSpider started | countries=%s | daemon=%s | Polling start_url key(s): [%s]",
            [c["code"] for c in self.target_countries],
            self.daemon_mode,
            start_key,
        )

        if self.has_initial_seed or not self.daemon_mode:
            if self.daemon_mode:
                self.active_job_countries = [c["code"] for c in self.target_countries]
            for country in self.target_countries:
                yield self._build_discovery_request(
                    country,
                    page=1,
                    search_after=None,
                    in_stock_only=self.active_in_stock_only,
                )
            return

        job = self.redis_service.pop_start_job(self.store_name) if self.redis_service else None
        if job:
            countries, job_max_pages, in_stock_only = self._resolve_job(job)
            if countries:
                if job_max_pages is not None:
                    self.max_pages = job_max_pages
                self.active_in_stock_only = in_stock_only
                self.active_job_countries = [c["code"] for c in countries]
                for country in countries:
                    yield self._build_discovery_request(
                        country,
                        page=1,
                        search_after=None,
                        in_stock_only=in_stock_only,
                    )
                return

        self.logger.info("Daemon waiting on %s...", start_key)

    def spider_idle(self, spider=None):
        if not self.daemon_mode:
            return

        if self.active_job_countries:
            self.logger.info(
                "Daemon job finished | Countries: %s | Products: %d | Batches: %d",
                self.active_job_countries,
                self.total_discovered,
                self.total_batches,
            )
            self.discovered_keys.clear()
            self.total_discovered = 0
            self.total_batches = 0
            self.max_pages = self._max_pages_arg if self._max_pages_arg is not None else self._default_max_pages
            self.active_in_stock_only = self._in_stock_only_arg
            if self.redis_service:
                for c_code in self.active_job_countries:
                    self.redis_service.reset_discovered_set(self.store_name, c_code)
            self.active_job_countries = []

        if (time.monotonic() - self.started_at) >= self.daemon_max_runtime:
            self.logger.info("Daemon max runtime (48h) reached. Exiting cleanly.")
            return

        job = self.redis_service.pop_start_job(self.store_name) if self.redis_service else None
        if job:
            countries, job_max_pages, in_stock_only = self._resolve_job(job)
            if countries:
                if job_max_pages is not None:
                    self.max_pages = job_max_pages
                self.active_in_stock_only = in_stock_only
                self.active_job_countries = [c["code"] for c in countries]
                for country in countries:
                    req = self._build_discovery_request(
                        country,
                        page=1,
                        search_after=None,
                        in_stock_only=in_stock_only,
                    )
                    self.crawler.engine.crawl(req)
                raise DontCloseSpider

        if self.daemon_poll_interval > 0:
            time.sleep(self.daemon_poll_interval)
        raise DontCloseSpider

    def parse_discovery_page(self, response):
        country = response.meta["country"]
        page = int(response.meta.get("page", 1))
        in_stock_only = bool(response.meta.get("in_stock_only", False))
        c_code = country["code"]

        docs, last_sort = parse_discovery_page(response.text)
        ids = [doc["id"] for doc in docs if doc.get("id") is not None]
        chunks = chunk_values(ids, batch_size=self.batch_size)

        self.logger.info(
            "Jumbo discovery page %d (in_stock_only=%s): %d product(s) -> %d batch(es)",
            page,
            in_stock_only,
            len(ids),
            len(chunks),
        )

        for chunk in chunks:
            batch_sku = make_batch_sku(c_code, chunk)
            dedup_key = f"{c_code}:{batch_sku}"
            if dedup_key in self.discovered_keys:
                continue
            self.discovered_keys.add(dedup_key)
            self.total_discovered += len(chunk)
            self.total_batches += 1

            yield DiscoveredUrlItem(
                sku=batch_sku,
                url=build_batch_target_url(chunk),
                title=f"Jumbo batch ({len(chunk)} IDs)",
                category_id="in_stock" if in_stock_only else "catalog",
                category_name="Jumbo In-Stock Catalog" if in_stock_only else "Jumbo Full Catalog",
                country_code=c_code,
                country_prefix=country.get("prefix", "ae-en"),
                currency=country.get("currency", "AED"),
                store_id=country.get("store_id"),
            )

        if not docs or not last_sort or len(docs) < self.page_size:
            return
        if self.max_pages is not None and page >= self.max_pages:
            return

        yield self._build_discovery_request(
            country=country,
            page=page + 1,
            search_after=last_sort,
            in_stock_only=in_stock_only,
        )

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
