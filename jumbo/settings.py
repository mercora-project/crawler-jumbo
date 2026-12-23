import os
from dotenv import load_dotenv
from jumbo.services.contracts import get_store_id

load_dotenv()

STORE_NAME = "jumbo"
BOT_NAME = "jumbo"

SPIDER_MODULES = ["jumbo.spiders"]
NEWSPIDER_MODULE = "jumbo.spiders"

ROBOTSTXT_OBEY = False
USER_AGENT = None
DEFAULT_REQUEST_HEADERS = {
    "Accept": "application/json, */*;q=0.8",
    "Accept-Language": "en-AE,en;q=0.9",
    "Content-Type": "application/json",
}

TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"

CURL_CFFI_IMPERSONATE = "chrome"
PROXY_ENV_VAR = "MERCORA_PROXY_AE"
PROXY_ROTATE_EVERY = 50
SESSION_WARMUP_ENABLED = False
SESSION_WARMUP_URL = None
DOWNLOAD_TIMEOUT = 25

CONCURRENT_REQUESTS = 2
CONCURRENT_REQUESTS_PER_DOMAIN = 2
DOWNLOAD_DELAY = 0.5
DOWNLOAD_DELAY_JITTER = 0.5

AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 0.5
AUTOTHROTTLE_MAX_DELAY = 30.0
AUTOTHROTTLE_TARGET_CONCURRENCY = 2.0

RETRY_ENABLED = True
RETRY_TIMES = 4
RETRY_HTTP_CODES = [403, 429, 500, 502, 503, 504]
RETRY_BACKOFF_BASE = 2.0
RETRY_BACKOFF_MAX = 30.0

DOWNLOADER_MIDDLEWARES = {
    "scrapy.downloadermiddlewares.httpcompression.HttpCompressionMiddleware": None,
    "jumbo.middlewares.CurlCffiDownloaderMiddleware": 543,
}

ITEM_PIPELINES = {
    "jumbo.pipelines.RedisIngestionPipeline": 400,
}

SAVE_TO_REDIS = True
PUSH_TO_BACKEND_QUEUE = True
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
REDIS_DB = int(os.getenv("REDIS_DB", "0"))
REDIS_KEY_PREFIX = "mercora"
BACKEND_QUEUE_KEY = "mercora:scraped_listings_queue"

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

DEFAULT_COUNTRIES = ["ae"]
MAX_PAGES_PER_CATEGORY = int(os.getenv("MAX_PAGES_PER_CATEGORY", "0"))
MAX_CONSECUTIVE_EMPTY_PAGES = 2
CRAWL_SUBCATEGORIES = False
MAX_SUBCATEGORY_DEPTH = 0
QUEUE_IDLE_TIMEOUT = 0.0
DAEMON_MAX_RUNTIME_SECONDS = int(os.getenv("DAEMON_MAX_RUNTIME_SECONDS", "172800"))
DAEMON_POLL_INTERVAL_SECONDS = float(os.getenv("DAEMON_POLL_INTERVAL_SECONDS", "2.0"))
SEEN_RESET_IDLE_SECONDS = int(os.getenv("SEEN_RESET_IDLE_SECONDS", "180"))

COUNTRIES = {
    "ae": {
        "code": "ae",
        "name": "Jumbo Electronics (AE)",
        "prefix": "ae-en",
        "domain": "jumbo.ae",
        "currency": "AED",
        "accept_language": "en-AE,en;q=0.9",
        "store_id": get_store_id("jumbo", "ae"),
    },
}

IGNORED_BRANDS = {"generic", "unbranded", "no brand", "oem", "unknown", "other"}
CATEGORIES = {}

LOG_LEVEL = "INFO"
FEED_EXPORT_ENCODING = "utf-8"
