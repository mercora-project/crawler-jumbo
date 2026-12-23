import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock
from scrapy.crawler import Crawler
from scrapy.http import Request, TextResponse
from scrapy.spidermiddlewares.httperror import HttpError
from scrapy.utils.project import get_project_settings
from twisted.python.failure import Failure

from jumbo.items import DiscoveredUrlItem, ProductDetailItem
from jumbo.middlewares import (
    CurlCffiDownloaderMiddleware,
    LARGE_BODY_SKIP_BYTES,
    compute_retry_backoff,
    is_store_blocked,
)
from jumbo.pipelines import RedisIngestionPipeline
from jumbo.services.contracts import ProductDetail, ScrapedListingRecord, get_store_id
from jumbo.services.redis_service import RedisService
from jumbo.spiders.product_spider import ProductSpider


def test_settings_and_store_id(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "jumbo.settings")
    settings = get_project_settings()

    assert settings.get("STORE_NAME") == "jumbo"
    assert settings.get("BOT_NAME") == "jumbo"
    assert settings.get("TWISTED_REACTOR") == "twisted.internet.asyncioreactor.AsyncioSelectorReactor"
    assert settings.get("BACKEND_QUEUE_KEY") == "mercora:scraped_listings_queue"

    countries = settings.getdict("COUNTRIES")
    assert "ae" in countries
    assert countries["ae"]["store_id"] == get_store_id("jumbo", "ae")
    assert countries["ae"]["currency"] == "AED"


def test_contracts_and_pipeline_wiring(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "jumbo.settings")
    settings = get_project_settings()
    store_id = get_store_id("jumbo", "ae")

    detail = ProductDetail(
        sku="SKU123",
        url="https://jumbo.ae/product/SKU123/",
        title="Sample Product",
        brand="Jumbo Electronics",
        current_price=199.0,
        original_price=249.0,
        currency="AED",
        country_code="ae",
        in_stock=True,
        store_id=store_id,
    )
    record = ScrapedListingRecord.from_product_detail(detail).to_backend_dict()
    assert record["StoreId"] == store_id
    assert record["StoreSku"] == "SKU123"
    assert record["Currency"] == "AED"

    crawler = Crawler(ProductSpider, settings)
    crawler.spider = ProductSpider.from_crawler(crawler, sku="SKU123", save_to_redis="false")
    pipeline = RedisIngestionPipeline.from_crawler(crawler)
    pipeline.open_spider()
    assert pipeline.store_name == "jumbo"
    assert pipeline.save_to_redis is False

    mock_svc = MagicMock()
    pipeline.redis_service = mock_svc
    pipeline.push_to_backend_queue = True

    pipeline.process_item(
        DiscoveredUrlItem(
            sku="SKU123",
            url="https://jumbo.ae/product/SKU123/",
            country_code="ae",
            currency="AED",
            store_id=store_id,
        )
    )
    mock_svc.push_discovered_item.assert_called_once()

    pipeline.process_item(
        ProductDetailItem(
            sku="SKU123",
            url="https://jumbo.ae/product/SKU123/",
            title="Sample Product",
            current_price=199.0,
            original_price=249.0,
            currency="AED",
            country_code="ae",
            in_stock=True,
            specifications={"Color": "Black"},
            store_id=store_id,
        )
    )
    mock_svc.mark_crawled.assert_called_once_with("jumbo", "ae", "SKU123")
    mock_svc.push_to_ingestion_queue.assert_called_once()


def test_redis_service_keys_and_start_job():
    svc = RedisService(host="127.0.0.1", port=6399, key_prefix="mercora")
    mock_client = MagicMock()
    svc.client = mock_client

    assert svc.get_start_url_key("jumbo") == "mercora:jumbo:start_url"
    assert svc.get_discovery_queue_key("jumbo", "ae") == "mercora:jumbo:ae:urls_to_crawl"
    assert svc.get_discovered_set_key("jumbo", "ae") == "mercora:jumbo:ae:discovered_skus"
    assert svc.get_crawled_set_key("jumbo", "ae") == "mercora:jumbo:ae:crawled_skus"

    mock_client.lpop.return_value = '["ae"]'
    assert svc.pop_start_job("jumbo") == {"countries": ["ae"]}


def test_is_store_blocked_skips_json_and_large_bodies():
    json_payload = json.dumps({"title": "Access Denied: Just a moment"}).encode("utf-8")
    assert is_store_blocked(json_payload, status=200, headers={"Content-Type": "application/json; charset=utf-8"}) is False

    xml_payload = b"<url><loc>https://jumbo.ae/access-denied-123.html</loc></url><!-- Just a moment... -->"
    assert is_store_blocked(xml_payload, status=200, headers={"Content-Type": "application/xml"}) is False

    large_html = ("<html><body>Access Denied " + ("x" * LARGE_BODY_SKIP_BYTES) + "</body></html>").encode("utf-8")
    assert is_store_blocked(large_html, status=200, headers={"Content-Type": "text/html"}) is False

    small_cf_html = b"<html><title>Just a moment...</title></html>"
    assert is_store_blocked(small_cf_html, status=200, headers={"Content-Type": "text/html"}) is True
    assert is_store_blocked(b"{}", status=403, headers={"Content-Type": "application/json"}) is True
    assert is_store_blocked(json_payload, status=200, headers={"Content-Type": "application/json", "cf-mitigated": "challenge"}) is True


def test_compute_retry_backoff_and_clamping():
    d0 = compute_retry_backoff(0, base_delay=2.0, max_delay=30.0, jitter=0.5)
    d1 = compute_retry_backoff(1, base_delay=2.0, max_delay=30.0, jitter=0.5)
    d2 = compute_retry_backoff(2, base_delay=2.0, max_delay=30.0, jitter=0.5)
    d_max = compute_retry_backoff(5, base_delay=2.0, max_delay=30.0, jitter=0.5)
    assert d0 == 2.5
    assert d1 == 4.5
    assert d2 == 8.5
    assert d_max == 30.0

    assert compute_retry_backoff(0, retry_after="12", base_delay=2.0, max_delay=30.0) == 12.0
    assert compute_retry_backoff(0, retry_after="120", base_delay=2.0, max_delay=30.0) == 30.0


def test_product_spider_errback_logs_http_status(caplog):
    spider = ProductSpider(skus="SKU123", save_to_redis="false")
    resp = TextResponse(
        url="https://jumbo.ae/product/SKU123/",
        status=429,
        body="Too Many Requests",
        encoding="utf-8",
    )
    failure = Failure(HttpError(resp, "Ignoring non-200 response"))
    with caplog.at_level("ERROR"):
        spider.handle_request_error(failure)
    assert "status=429" in caplog.text
    assert "SKU123" in caplog.text


def test_middleware_retries_status_zero_and_empty_200(monkeypatch):
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    class FakeSession:
        def __init__(self, status_code, content):
            self._status_code = status_code
            self._content = content

        async def request(self, **kwargs):
            return SimpleNamespace(
                url=kwargs["url"],
                status_code=self._status_code,
                content=self._content,
                headers={"Content-Type": "application/json"},
            )

        async def close(self):
            pass

    mw = CurlCffiDownloaderMiddleware(warmup_enabled=False, retry_backoff_base=2.0, retry_backoff_max=30.0)
    mw.session = FakeSession(status_code=0, content=b"")
    req = Request(url="https://jumbo.ae/product/SKU123/")
    resp_zero = asyncio.run(mw.process_request(req))
    assert resp_zero.status == 503
    assert mw._force_rotate is True
    assert len(sleeps) == 1 and sleeps[0] >= 2.0

    mw._force_rotate = False
    mw.session = FakeSession(status_code=200, content=b"   ")
    resp_empty = asyncio.run(mw.process_request(req))
    assert resp_empty.status == 503
    assert mw._force_rotate is True
    assert len(sleeps) == 2 and sleeps[1] >= 2.0


def test_middleware_enforces_download_delay():
    mw = CurlCffiDownloaderMiddleware(
        warmup_enabled=False,
        download_delay=0.05,
        randomize_download_delay=False,
    )

    async def run_three():
        t0 = time.monotonic()
        await mw._wait_download_delay()
        await mw._wait_download_delay()
        await mw._wait_download_delay()
        return time.monotonic() - t0

    elapsed = asyncio.run(run_three())
    assert elapsed >= 0.09


def test_middleware_refcounted_rotation_never_closes_inflight_session(monkeypatch):
    events = []
    created_sessions = []

    class SlowFakeSession:
        def __init__(self, idx):
            self.idx = idx
            self.closed = False
            self.in_flight = 0

        async def request(self, **kwargs):
            if self.closed:
                raise RuntimeError("Session is closed, cannot send request.")
            self.in_flight += 1
            events.append(("start", self.idx))
            try:
                await asyncio.sleep(0.05 if self.idx == 1 else 0.01)
                if self.closed:
                    raise RuntimeError("Session is closed, cannot send request.")
                return SimpleNamespace(
                    url=kwargs["url"],
                    status_code=200,
                    content=b'{"ok": true}',
                    headers={"Content-Type": "application/json"},
                )
            finally:
                self.in_flight -= 1
                events.append(("end", self.idx))

        async def close(self):
            assert self.in_flight == 0, f"Session {self.idx} closed with {self.in_flight} in-flight request(s)!"
            self.closed = True
            events.append(("close", self.idx))

    async def fake_create_and_warmup(proxy):
        s = SlowFakeSession(len(created_sessions) + 1)
        created_sessions.append(s)
        return s

    mw = CurlCffiDownloaderMiddleware(warmup_enabled=False, rotate_every=1, download_delay=0.0)
    monkeypatch.setattr(mw, "_create_and_warmup_session", fake_create_and_warmup)

    async def run_concurrent():
        req1 = Request(url="https://jumbo.ae/product/1/")
        req2 = Request(url="https://jumbo.ae/product/2/")
        req3 = Request(url="https://jumbo.ae/product/3/")
        res1, res2, res3 = await asyncio.gather(
            mw.process_request(req1),
            mw.process_request(req2),
            mw.process_request(req3),
        )
        await mw.spider_closed()
        return res1, res2, res3

    res1, res2, res3 = asyncio.run(run_concurrent())
    assert [res1.status, res2.status, res3.status] == [200, 200, 200]
    assert len(created_sessions) == 3
    assert all(s.closed for s in created_sessions)
    # Session 1 must finish its request BEFORE being closed
    assert events.index(("end", 1)) < events.index(("close", 1))
    assert events.index(("start", 2)) < events.index(("end", 1))


def test_category_urls_daemon_stays_alive_and_consumes_start_url_trigger(monkeypatch):
    import pytest
    from scrapy.exceptions import DontCloseSpider
    from jumbo.spiders.category_url_spider import CategoryUrlSpider

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "jumbo.settings")
    settings = get_project_settings()
    crawler = Crawler(CategoryUrlSpider, settings)

    # Daemon mode stays alive on spider_idle and consumes a start_url trigger
    spider = CategoryUrlSpider.from_crawler(crawler, countries="ae", save_to_redis="true")
    mock_svc = MagicMock()
    mock_svc.get_start_url_key.return_value = "mercora:jumbo:start_url"
    mock_svc.pop_start_job.side_effect = [None, {"country": "ae"}]
    spider.redis_service = mock_svc
    spider.daemon_mode = True
    spider.daemon_poll_interval = 0.0
    spider.crawler.engine = MagicMock()
    spider.categories_map = {"cat1": {"id": "cat1", "name": "Cat 1", "url": "https://jumbo.ae/cat1/"}}
    spider.target_categories = list(spider.categories_map.values())

    with pytest.raises(DontCloseSpider):
        spider.spider_idle()
    assert spider.crawler.engine.crawl.call_count == 0

    with pytest.raises(DontCloseSpider):
        spider.spider_idle()
    assert spider.crawler.engine.crawl.call_count >= 1
    assert spider.active_job_countries == ["ae"]

    # Explicit one_shot mode exits cleanly without raising DontCloseSpider
    one_shot_spider = CategoryUrlSpider.from_crawler(crawler, countries="ae", one_shot="true")
    assert one_shot_spider.daemon_mode is False
    assert one_shot_spider.spider_idle() is None

    # save_to_redis=false also disables daemon mode cleanly
    dry_spider = CategoryUrlSpider.from_crawler(crawler, countries="ae", save_to_redis="false")
    assert dry_spider.daemon_mode is False
    assert dry_spider.spider_idle() is None
