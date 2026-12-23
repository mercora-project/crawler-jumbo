import json
import logging
from typing import Any, Dict, List, Optional, Union

try:
    import redis
except ImportError:
    redis = None

logger = logging.getLogger("RedisService")


class RedisService:
    def __init__(
        self,
        host: str = "localhost",
        port: int = 6379,
        db: int = 0,
        password: Optional[str] = None,
        key_prefix: str = "mercora",
    ):
        self.host = host
        self.port = port
        self.db = db
        self.password = password
        self.key_prefix = key_prefix
        self.client: Optional["redis.Redis"] = None

        if redis:
            try:
                self.pool = redis.ConnectionPool(
                    host=self.host,
                    port=self.port,
                    db=self.db,
                    password=self.password,
                    decode_responses=True,
                    socket_connect_timeout=2.0,
                    socket_timeout=5.0,
                )
                self.client = redis.Redis(connection_pool=self.pool)
                self.client.ping()
                logger.info("Connected to Redis at %s:%d/%d", host, port, db)
            except Exception as e:
                logger.warning("Failed to connect to Redis at %s:%d: %s", host, port, e)
                self.client = None

    def is_connected(self) -> bool:
        if not self.client:
            return False
        try:
            return bool(self.client.ping())
        except Exception:
            return False

    # --- Phase 1: Discovery Queue & Deduplication ---

    def get_discovery_queue_key(self, store: str, country_code: str) -> str:
        return f"{self.key_prefix}:{store.lower()}:{country_code.lower()}:urls_to_crawl"

    def get_discovered_set_key(self, store: str, country_code: str) -> str:
        return f"{self.key_prefix}:{store.lower()}:{country_code.lower()}:discovered_skus"

    def get_crawled_set_key(self, store: str, country_code: str) -> str:
        return f"{self.key_prefix}:{store.lower()}:{country_code.lower()}:crawled_skus"

    def is_discovered(self, store: str, country_code: str, sku: str) -> bool:
        if not self.client:
            return False
        try:
            return bool(self.client.sismember(self.get_discovered_set_key(store, country_code), sku))
        except Exception as e:
            logger.warning("Redis sismember error: %s", e)
            return False

    def push_discovered_item(self, store: str, country_code: str, item_dict: Dict[str, Any]) -> bool:
        if not self.client:
            return False
        try:
            sku = item_dict.get("sku")
            if not sku:
                return False

            set_key = self.get_discovered_set_key(store, country_code)
            queue_key = self.get_discovery_queue_key(store, country_code)

            is_new = self.client.sadd(set_key, sku)
            if is_new:
                payload = json.dumps(item_dict, ensure_ascii=False)
                self.client.rpush(queue_key, payload)
                return True
            return False
        except Exception as e:
            logger.warning("Redis push_discovered_item error: %s", e)
            return False

    def pop_crawl_targets(self, store: str, country_code: str, batch_size: int = 1) -> List[Dict[str, Any]]:
        if not self.client or batch_size <= 0:
            return []
        try:
            queue_key = self.get_discovery_queue_key(store, country_code)
            items = []
            for _ in range(batch_size):
                raw = self.client.lpop(queue_key)
                if not raw:
                    break
                try:
                    items.append(json.loads(raw))
                except Exception:
                    pass
            return items
        except Exception as e:
            logger.warning("Redis pop_crawl_targets error: %s", e)
            return []

    def get_queue_length(self, store: str, country_code: str) -> int:
        if not self.client:
            return 0
        try:
            return int(self.client.llen(self.get_discovery_queue_key(store, country_code)))
        except Exception:
            return 0

    def mark_crawled(self, store: str, country_code: str, sku: str) -> bool:
        if not self.client or not sku:
            return False
        try:
            return bool(self.client.sadd(self.get_crawled_set_key(store, country_code), sku))
        except Exception:
            return False

    def is_crawled(self, store: str, country_code: str, sku: str) -> bool:
        if not self.client or not sku:
            return False
        try:
            return bool(self.client.sismember(self.get_crawled_set_key(store, country_code), sku))
        except Exception as e:
            logger.warning("Redis is_crawled error: %s", e)
            return False

    def reset_discovered_set(self, store: str, country_code: str) -> bool:
        if not self.client:
            return False
        try:
            self.client.delete(self.get_discovered_set_key(store, country_code))
            return True
        except Exception as e:
            logger.warning("Redis reset_discovered_set error: %s", e)
            return False

    def reset_crawled_set(self, store: str, country_code: str) -> bool:
        if not self.client:
            return False
        try:
            self.client.delete(self.get_crawled_set_key(store, country_code))
            return True
        except Exception as e:
            logger.warning("Redis reset_crawled_set error: %s", e)
            return False

    # --- Daemon Control Plane ---

    def get_start_url_key(self, store: str) -> str:
        return f"{self.key_prefix}:{store.lower()}:start_url"

    def pop_start_job(self, store: str) -> Optional[Dict[str, Any]]:
        if not self.client:
            return None
        try:
            raw = self.client.lpop(self.get_start_url_key(store))
        except Exception as e:
            logger.warning("Redis pop_start_job error: %s", e)
            return None
        if raw is None:
            return None
        text = str(raw).strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except Exception:
            countries = [c.strip().lower() for c in text.split(",") if c.strip()]
            if countries:
                return {"countries": countries}
            logger.warning("Invalid start_url job payload: %r", raw)
            return None

        if isinstance(parsed, list):
            countries = [str(c).strip().lower() for c in parsed if str(c).strip()]
            return {"countries": countries} if countries else None
        if isinstance(parsed, dict):
            job = dict(parsed)
            if "countries" in job and isinstance(job["countries"], str):
                job["countries"] = [c.strip().lower() for c in job["countries"].split(",") if c.strip()]
            elif "countries" in job and isinstance(job["countries"], list):
                job["countries"] = [str(c).strip().lower() for c in job["countries"] if str(c).strip()]
            return job
        if isinstance(parsed, str):
            countries = [c.strip().lower() for c in parsed.split(",") if c.strip()]
            return {"countries": countries} if countries else None

        logger.warning("Unsupported start_url job payload type %s: %r", type(parsed).__name__, raw)
        return None

    # --- Phase 2: Ingestion Queue to .NET Backend ---

    def push_to_ingestion_queue(
        self,
        record: Union[Dict[str, Any], str],
        queue_key: str = "mercora:scraped_listings_queue",
    ) -> bool:
        if not self.client:
            return False
        try:
            payload = record if isinstance(record, str) else json.dumps(record, ensure_ascii=False)
            self.client.rpush(queue_key, payload)
            return True
        except Exception as e:
            logger.warning("Failed to push record to ingestion queue '%s': %s", queue_key, e)
            return False

    def push_batch_to_ingestion_queue(
        self,
        records: List[Union[Dict[str, Any], str]],
        queue_key: str = "mercora:scraped_listings_queue",
    ) -> int:
        if not self.client or not records:
            return 0
        try:
            payloads = [r if isinstance(r, str) else json.dumps(r, ensure_ascii=False) for r in records]
            self.client.rpush(queue_key, *payloads)
            return len(payloads)
        except Exception as e:
            logger.warning("Failed to push batch to ingestion queue '%s': %s", queue_key, e)
            return 0
