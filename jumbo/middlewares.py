import asyncio
import logging
import os
import random
import time
import uuid
from typing import Dict, Optional, Union

from curl_cffi.requests import AsyncSession
from scrapy import signals
from scrapy.http import HtmlResponse

logger = logging.getLogger("CurlCffiDownloaderMiddleware")

STRIP_RESPONSE_HEADERS = {b"content-encoding", b"content-length", b"transfer-encoding"}
ROTATE_STATUS_CODES = {403, 429, 503}
FORBIDDEN_OVERRIDE_HEADERS = {"user-agent", "accept-encoding"}

BLOCK_BODY_MARKERS = (
    "Access Denied",
    "Verify you are human",
    "cf-browser-verification",
    "Just a moment...",
)


def build_document_headers(referer: Optional[str] = None) -> Dict[str, str]:
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
        "Accept-Language": "en-AE,en-US;q=0.9,en;q=0.8",
        "Cache-Control": "max-age=0",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin" if referer else "none",
        "Sec-Fetch-User": "?1",
        "Priority": "u=0, i",
    }
    if referer:
        headers["Referer"] = referer
    return headers


def build_ajax_headers(referer: str) -> Dict[str, str]:
    return {
        "Accept": "text/html,application/json,text/javascript,*/*;q=0.8",
        "Accept-Language": "en-AE,en-US;q=0.9,en;q=0.8",
        "Referer": referer,
        "X-Requested-With": "XMLHttpRequest",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "Priority": "u=1, i",
    }


LARGE_BODY_SKIP_BYTES = 30_000
DEFAULT_RETRY_BACKOFF_BASE = 2.0
DEFAULT_RETRY_BACKOFF_MAX = 30.0


def _get_header_ci(headers: Optional[Dict], name: str) -> str:
    if not headers:
        return ""
    target = name.lower()
    for k, v in headers.items():
        key = k.decode("utf-8", errors="ignore").lower() if isinstance(k, bytes) else str(k).lower()
        if key == target:
            return v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else str(v or "")
    return ""


def compute_retry_backoff(
    retry_attempt: int,
    retry_after: Optional[str] = None,
    base_delay: float = DEFAULT_RETRY_BACKOFF_BASE,
    max_delay: float = DEFAULT_RETRY_BACKOFF_MAX,
    jitter: Optional[float] = None,
) -> float:
    if retry_after is not None:
        raw = str(retry_after).strip()
        if raw:
            try:
                parsed = float(raw)
                if parsed >= 0:
                    return min(max_delay, parsed)
            except ValueError:
                pass

    attempt = max(0, int(retry_attempt))
    jitter_val = random.uniform(0.2, 0.8) if jitter is None else max(0.0, float(jitter))
    return min(max_delay, (base_delay * (2 ** attempt)) + jitter_val)


def is_store_blocked(
    body: Union[bytes, str],
    status: int = 200,
    headers: Optional[Dict] = None,
    content_type: Optional[str] = None,
) -> bool:
    if status in ROTATE_STATUS_CODES:
        return True

    cf_mitigated = _get_header_ci(headers, "cf-mitigated").strip().lower()
    if cf_mitigated == "challenge":
        return True

    if status == 200:
        ctype = (content_type if content_type is not None else _get_header_ci(headers, "content-type")).lower()
        if "application/json" in ctype or "xml" in ctype:
            return False
        body_len = len(body) if isinstance(body, (bytes, bytearray)) else len((body or "").encode("utf-8", errors="ignore"))
        if body_len > LARGE_BODY_SKIP_BYTES:
            return False

    if isinstance(body, (bytes, bytearray)):
        text = body.decode("utf-8", errors="ignore")
    else:
        text = body or ""
    return any(marker in text for marker in BLOCK_BODY_MARKERS)


class _ManagedSession:
    def __init__(self, session: AsyncSession, proxy: Optional[str] = None):
        self.session = session
        self.proxy = proxy
        self.in_flight: int = 0
        self.requests_used: int = 0
        self.retired: bool = False
        self.closed: bool = False


class CurlCffiDownloaderMiddleware:
    def __init__(
        self,
        impersonate: str = "chrome",
        timeout: int = 20,
        proxy_template: Optional[str] = None,
        rotate_every: int = 15,
        warmup_enabled: bool = True,
        warmup_url: str = "https://jumbo.ae/",
        retry_backoff_base: float = DEFAULT_RETRY_BACKOFF_BASE,
        retry_backoff_max: float = DEFAULT_RETRY_BACKOFF_MAX,
        download_delay: float = 0.0,
        randomize_download_delay: bool = True,
        download_delay_jitter: Optional[float] = None,
    ):
        self.impersonate = impersonate
        self.timeout = timeout
        self.proxy_template = proxy_template
        self.rotate_every = rotate_every
        self.warmup_enabled = warmup_enabled
        self.warmup_url = warmup_url
        self.retry_backoff_base = retry_backoff_base
        self.retry_backoff_max = retry_backoff_max
        self.download_delay = max(0.0, float(download_delay))
        self.randomize_download_delay = bool(randomize_download_delay)
        if download_delay_jitter is not None:
            self.download_delay_jitter = max(0.0, float(download_delay_jitter))
        else:
            self.download_delay_jitter = 0.5 if self.randomize_download_delay else 0.0

        self._current_session: Optional[_ManagedSession] = None
        self._retired_sessions: list[_ManagedSession] = []
        self.session_id = self._new_session_id()
        self.request_count = 0
        self._force_rotate = False
        self._lock = asyncio.Lock()
        self._rate_lock = asyncio.Lock()
        self._next_allowed_at = 0.0

    @property
    def session(self) -> Optional[AsyncSession]:
        return self._current_session.session if self._current_session is not None else None

    @session.setter
    def session(self, value: Optional[AsyncSession]) -> None:
        if value is None:
            self._current_session = None
        else:
            self._current_session = _ManagedSession(session=value)

    @classmethod
    def from_crawler(cls, crawler):
        settings = crawler.settings
        impersonate = settings.get("CURL_CFFI_IMPERSONATE", "chrome")
        timeout = settings.getint("DOWNLOAD_TIMEOUT", 20)
        proxy_env_var = settings.get("PROXY_ENV_VAR", "MERCORA_PROXY_AE")
        proxy_template = os.environ.get(proxy_env_var) or settings.get("CURL_CFFI_PROXY")
        rotate_every = settings.getint("PROXY_ROTATE_EVERY", 15)
        warmup_enabled = settings.getbool("SESSION_WARMUP_ENABLED", True)
        warmup_url = settings.get("SESSION_WARMUP_URL", "https://jumbo.ae/")
        retry_backoff_base = settings.getfloat("RETRY_BACKOFF_BASE", DEFAULT_RETRY_BACKOFF_BASE)
        retry_backoff_max = settings.getfloat("RETRY_BACKOFF_MAX", DEFAULT_RETRY_BACKOFF_MAX)
        download_delay = settings.getfloat("DOWNLOAD_DELAY", 0.0)
        raw_jitter = settings.get("DOWNLOAD_DELAY_JITTER")
        if raw_jitter is not None:
            download_delay_jitter = max(0.0, float(raw_jitter))
            randomize_download_delay = download_delay_jitter > 0.0
        else:
            randomize_download_delay = settings.getbool("RANDOMIZE_DOWNLOAD_DELAY", True)
            download_delay_jitter = 0.5 if randomize_download_delay else 0.0

        mw = cls(
            impersonate=impersonate,
            timeout=timeout,
            proxy_template=proxy_template,
            rotate_every=rotate_every,
            warmup_enabled=warmup_enabled,
            warmup_url=warmup_url,
            retry_backoff_base=retry_backoff_base,
            retry_backoff_max=retry_backoff_max,
            download_delay=download_delay,
            randomize_download_delay=randomize_download_delay,
            download_delay_jitter=download_delay_jitter,
        )
        crawler.signals.connect(mw.spider_closed, signal=signals.spider_closed)
        return mw

    async def _wait_download_delay(self) -> None:
        if self.download_delay <= 0.0:
            return
        async with self._rate_lock:
            now = time.monotonic()
            wait_for = max(0.0, self._next_allowed_at - now)
            jitter = self.download_delay_jitter if self.randomize_download_delay else 0.0
            factor = random.uniform(max(0.0, 1.0 - jitter), 1.0 + jitter) if jitter > 0.0 else 1.0
            step = self.download_delay * factor
            self._next_allowed_at = max(now, self._next_allowed_at) + step
        if wait_for > 0.0:
            await asyncio.sleep(wait_for)

    @staticmethod
    def _new_session_id() -> str:
        return uuid.uuid4().hex[:12]

    def _resolve_proxy(self, override_template: Optional[str] = None) -> Optional[str]:
        template = override_template or self.proxy_template
        if not template:
            return None
        if "{session_id}" in template:
            return template.replace("{session_id}", self.session_id)
        return template

    @staticmethod
    def _seed_store_cookies(session: AsyncSession) -> None:
        # Override or extend with store-specific locale/currency cookies if needed
        _ = session

    @staticmethod
    async def _close_raw_session(session: Optional[AsyncSession]) -> None:
        if session is not None:
            try:
                await session.close()
            except Exception:
                pass

    async def _create_and_warmup_session(self, proxy: Optional[str]) -> AsyncSession:
        session = AsyncSession(impersonate=self.impersonate)
        self._seed_store_cookies(session)

        if self.warmup_enabled and self.warmup_url:
            proxies = {"http": proxy, "https": proxy} if proxy else None
            try:
                await session.request(
                    method="GET",
                    url=self.warmup_url,
                    headers=build_document_headers(referer=None),
                    impersonate=self.impersonate,
                    proxies=proxies,
                    timeout=self.timeout,
                    allow_redirects=True,
                )
            except Exception as exc:
                logger.warning("Session warmup failed for %s: %s", self.warmup_url, exc)

        return session

    async def _acquire_session(self, request):
        to_close: Optional[_ManagedSession] = None
        async with self._lock:
            current = self._current_session
            should_rotate = (
                current is None
                or self._force_rotate
                or bool(request.meta.get("rotate_session"))
                or (self.rotate_every > 0 and current.requests_used >= self.rotate_every)
            )
            if should_rotate:
                if current is not None:
                    current.retired = True
                    if current.in_flight == 0 and not current.closed:
                        current.closed = True
                        to_close = current
                    elif not current.closed and current not in self._retired_sessions:
                        self._retired_sessions.append(current)
                    self._current_session = None

                self.session_id = self._new_session_id()
                self.request_count = 0
                self._force_rotate = False
                proxy = self._resolve_proxy(request.meta.get("proxy"))
                raw_session = await self._create_and_warmup_session(proxy)
                current = _ManagedSession(session=raw_session, proxy=proxy)
                self._current_session = current
            else:
                proxy = current.proxy if request.meta.get("proxy") is None else self._resolve_proxy(request.meta.get("proxy"))

            current.in_flight += 1
            current.requests_used += 1
            self.request_count = current.requests_used
            handle = current

        if to_close is not None:
            await self._close_raw_session(to_close.session)
        return handle, proxy

    async def _release_session(self, handle: _ManagedSession) -> None:
        to_close: Optional[_ManagedSession] = None
        async with self._lock:
            handle.in_flight = max(0, handle.in_flight - 1)
            if handle.retired and handle.in_flight == 0 and not handle.closed:
                handle.closed = True
                to_close = handle
                if handle in self._retired_sessions:
                    self._retired_sessions.remove(handle)

        if to_close is not None:
            await self._close_raw_session(to_close.session)

    async def _mark_handle_retired(self, handle: _ManagedSession) -> None:
        async with self._lock:
            handle.retired = True
            if self._current_session is handle:
                self._force_rotate = True
            elif not handle.closed and handle not in self._retired_sessions:
                self._retired_sessions.append(handle)

    async def spider_closed(self) -> None:
        to_close: list[AsyncSession] = []
        async with self._lock:
            if self._current_session is not None:
                self._current_session.retired = True
                if not self._current_session.closed:
                    self._current_session.closed = True
                    to_close.append(self._current_session.session)
                self._current_session = None

            for retired in self._retired_sessions:
                retired.retired = True
                if not retired.closed:
                    retired.closed = True
                    to_close.append(retired.session)
            self._retired_sessions.clear()

        for raw_session in to_close:
            await self._close_raw_session(raw_session)

    def _build_request_headers(self, request) -> Dict[str, str]:
        if request.meta.get("is_ajax"):
            headers = build_ajax_headers(referer=request.meta.get("referer") or "https://jumbo.ae/")
        else:
            headers = build_document_headers(referer=request.meta.get("referer"))

        extra = request.meta.get("extra_headers")
        if isinstance(extra, dict):
            for k, v in extra.items():
                kl = str(k).lower()
                if kl in FORBIDDEN_OVERRIDE_HEADERS or kl.startswith("sec-ch-ua"):
                    continue
                headers[str(k)] = str(v)

        return headers

    async def process_request(self, request):
        handle, proxy = await self._acquire_session(request)
        try:
            headers = self._build_request_headers(request)
            proxies = {"http": proxy, "https": proxy} if proxy else None
            timeout = request.meta.get("download_timeout", self.timeout)

            await self._wait_download_delay()

            try:
                res = await handle.session.request(
                    method=request.method,
                    url=request.url,
                    headers=headers,
                    data=request.body or None,
                    impersonate=self.impersonate,
                    proxies=proxies,
                    timeout=timeout,
                    allow_redirects=not request.meta.get("dont_redirect", False),
                )
            except Exception as exc:
                retry_attempt = int(request.meta.get("retry_times", 0) or 0)
                backoff_delay = compute_retry_backoff(
                    retry_attempt,
                    base_delay=self.retry_backoff_base,
                    max_delay=self.retry_backoff_max,
                )
                logger.warning(
                    "CurlCffi request failed for %s (retry=%d): %s; backing off %.2fs and scheduling session rotation",
                    request.url,
                    retry_attempt,
                    exc,
                    backoff_delay,
                )
                await self._mark_handle_retired(handle)
                if backoff_delay > 0:
                    await asyncio.sleep(backoff_delay)
                raise IOError(f"CurlCffi request error for {request.url}: {exc}") from exc

            final_url = str(res.url or request.url)
            status = res.status_code
            raw_headers = dict(res.headers)
            body_bytes = res.content if isinstance(res.content, (bytes, bytearray)) else str(res.content or "").encode("utf-8")

            retry_reason: Optional[str] = None
            if status == 0:
                retry_reason = "status=0"
            elif request.method.upper() in ("GET", "POST") and status == 200 and len(body_bytes.strip()) == 0:
                retry_reason = "empty 200 body"
            elif is_store_blocked(body_bytes, status, headers=raw_headers):
                retry_reason = f"block/CAPTCHA (status={status})"

            if retry_reason is not None:
                retry_attempt = int(request.meta.get("retry_times", 0) or 0)
                retry_after = _get_header_ci(raw_headers, "retry-after")
                backoff_delay = compute_retry_backoff(
                    retry_attempt,
                    retry_after=retry_after,
                    base_delay=self.retry_backoff_base,
                    max_delay=self.retry_backoff_max,
                )
                logger.warning(
                    "Jumbo Electronics transient failure [%s] for %s (retry=%d); backing off %.2fs and scheduling session rotation",
                    retry_reason,
                    final_url,
                    retry_attempt,
                    backoff_delay,
                )
                await self._mark_handle_retired(handle)
                if status in (0, 200):
                    status = 503
                if backoff_delay > 0:
                    await asyncio.sleep(backoff_delay)

            clean_headers = {
                k: v
                for k, v in raw_headers.items()
                if (k.encode("utf-8") if isinstance(k, str) else k).lower() not in STRIP_RESPONSE_HEADERS
            }

            return HtmlResponse(
                url=final_url,
                status=status,
                headers=clean_headers,
                body=res.content,
                encoding="utf-8",
                request=request,
            )
        finally:
            await self._release_session(handle)
