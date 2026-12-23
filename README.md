# Mercora Jumbo Electronics Crawler

Standalone Scrapy crawler (`mercora-crawler-jumbo`) for **Jumbo Electronics (`ae`, `AED`)**, built with `uv`, `Scrapy`, `curl_cffi` (`AsyncSession`), and `Redis`.

- **Phase 1 (`category_urls`)**: Discovers SKUs and canonical URLs, pushing deduplicated targets to `mercora:jumbo:ae:urls_to_crawl`.
- **Phase 2 (`products`)**: Consumes targets from Redis (or CLI arguments), scrapes product details, and pushes `ScrapedListingRecord` payloads to `mercora:scraped_listings_queue`.

---

## Setup

```bash
uv sync
cp .env.example .env
```

---

## Running Spiders

```bash
# List spiders
uv run scrapy list

# Phase 1: Dry run (skip Redis, export JSONL)
uv run scrapy crawl category_urls -a countries=ae -a max_pages=2 -a save_to_redis=false -O data/smoke_cat.jsonl

# Phase 2: Direct smoke test (skip Redis, export JSONL)
uv run scrapy crawl products -a countries=ae -a skus=SAMPLE123 -a save_to_redis=false -O data/smoke_pdp.jsonl

# Always-On Daemon Mode (48h max lifecycle, polls every 2s, 180s idle seen-memory reset)
uv run scrapy crawl category_urls
uv run scrapy crawl products

# Trigger a daemon sweep via Redis control plane:
redis-cli RPUSH mercora:jumbo:start_url '["ae"]'
```

---

## Testing

```bash
uv run pytest -v
```
