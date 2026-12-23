import json
from unittest.mock import MagicMock

import pytest
from scrapy.crawler import Crawler
from scrapy.exceptions import DontCloseSpider
from scrapy.http import Request, TextResponse
from scrapy.utils.project import get_project_settings

from jumbo.parsers import (
    JUMBO_DISCOVERY_PAGE_SIZE,
    JUMBO_EN_PRODUCTS_URL,
    build_discovery_query,
    chunk_values,
    extract_ids_from_batch_url,
    parse_discovery_page,
)
from jumbo.spiders.category_url_spider import CategoryUrlSpider


def test_build_discovery_query_filters_and_search_after():
    q = build_discovery_query(search_after=[1234], size=JUMBO_DISCOVERY_PAGE_SIZE, in_stock_only=True)
    assert "aggs" not in q
    assert q["size"] == 500
    assert q["_source"] == ["id", "sku"]
    assert q["sort"] == [{"id": "asc"}]
    assert q["search_after"] == [1234]

    must = q["query"]["bool"]["must"]
    assert {"term": {"status": 1}} in must
    assert {"terms": {"visibility": [2, 3, 4]}} in must
    assert {"term": {"type_id": "simple"}} in must
    assert {"term": {"stock.is_in_stock": True}} in must
    assert q["query"]["bool"]["must_not"] == [{"term": {"isVAS": "1"}}]


def test_parse_discovery_page_and_chunking():
    hits = [
        {"_source": {"id": i, "sku": f"SKU{i}"}, "sort": [i]}
        for i in range(1, 206)
    ]
    body = json.dumps({"hits": {"hits": hits}})
    docs, last_sort = parse_discovery_page(body)
    assert len(docs) == 205
    assert last_sort == [205]

    chunks = chunk_values([d["id"] for d in docs], batch_size=100)
    assert [len(c) for c in chunks] == [100, 100, 5]


def test_category_spider_discovery_emits_batches_and_paginates(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "jumbo.settings")
    settings = get_project_settings()
    crawler = Crawler(CategoryUrlSpider, settings)
    spider = CategoryUrlSpider.from_crawler(crawler, countries="ae", max_pages="2", save_to_redis="false")
    spider.page_size = 2
    spider.batch_size = 2

    hits = [
        {"_source": {"id": 10, "sku": "S10"}, "sort": [10]},
        {"_source": {"id": 20, "sku": "S20"}, "sort": [20]},
    ]
    req = Request(url=JUMBO_EN_PRODUCTS_URL, meta={"country": spider.target_countries[0], "page": 1, "in_stock_only": False})
    resp = TextResponse(url=JUMBO_EN_PRODUCTS_URL, body=json.dumps({"hits": {"hits": hits}}), encoding="utf-8", request=req)

    outputs = list(spider.parse_discovery_page(resp))
    assert len(outputs) == 2
    batch_item = outputs[0]
    next_req = outputs[1]
    assert extract_ids_from_batch_url(batch_item.url) == ["10", "20"]
    assert not hasattr(batch_item, "specifications")
    assert not hasattr(batch_item, "seller_name")
    assert json.loads(next_req.body)["search_after"] == [20]


def test_category_urls_daemon_and_in_stock_trigger(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "jumbo.settings")
    settings = get_project_settings()
    crawler = Crawler(CategoryUrlSpider, settings)

    spider = CategoryUrlSpider.from_crawler(crawler, countries="ae", save_to_redis="true")
    mock_svc = MagicMock()
    mock_svc.get_start_url_key.return_value = "mercora:jumbo:start_url"
    mock_svc.pop_start_job.side_effect = [None, {"country": "ae", "mode": "in_stock"}]
    spider.redis_service = mock_svc
    spider.daemon_mode = True
    spider.daemon_poll_interval = 0.0
    spider.crawler.engine = MagicMock()

    with pytest.raises(DontCloseSpider):
        spider.spider_idle()
    assert spider.crawler.engine.crawl.call_count == 0

    with pytest.raises(DontCloseSpider):
        spider.spider_idle()
    assert spider.crawler.engine.crawl.call_count == 1
    assert spider.active_in_stock_only is True
    queued_req = spider.crawler.engine.crawl.call_args[0][0]
    assert {"term": {"stock.is_in_stock": True}} in json.loads(queued_req.body)["query"]["bool"]["must"]
