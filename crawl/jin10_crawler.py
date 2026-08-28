"""
金十数据快讯爬虫

从 flash_newest.js 接口获取实时快讯，支持频道过滤和ID去重
"""

import json
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

from crawl.jin10_classification import Jin10ClassificationClient

logger = logging.getLogger(__name__)

FLASH_URL = "https://www.jin10.com/flash_newest.js"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
MAX_RETRIES = 3
RETRY_BACKOFF = 1.0
_INVALID_ID_VALUES = {"", "unknown", "none", "null", "nan"}


class Jin10Crawler:
    """金十快讯爬虫"""

    def __init__(
        self,
        include_channels: Tuple[int, ...] = (1, 2, 3, 5),
        skip_vip: bool = True,
        classification_client: Optional[Any] = None,
    ):
        self.include_channels = set(include_channels)
        self.skip_vip = skip_vip
        self.last_id: Optional[int] = None
        self.last_poll_complete: bool = True
        self.last_classification_window_size: int = 0
        self.last_classification_error: str = ""
        self.last_classification_matches: int = 0
        self.last_classification_unmatched: int = 0
        self.last_classification_duplicates: int = 0
        self.total_fetched: int = 0
        self._staged_batch_items: List[Dict[str, Any]] = []
        self._staged_watermark: Optional[int] = None
        self._session = requests.Session()
        self._session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Referer": "https://www.jin10.com/",
            }
        )
        self._classification_client = (
            classification_client or Jin10ClassificationClient(self._session)
        )

    def fetch_raw(self) -> List[Dict[str, Any]]:
        """获取原始快讯数据，带重试"""
        last_exc = None
        for attempt in range(MAX_RETRIES):
            try:
                resp = self._session.get(FLASH_URL, timeout=30)
                resp.raise_for_status()

                text = resp.text.strip()
                if text.startswith("var newest = "):
                    text = text[len("var newest = ") :]
                if text.endswith(";"):
                    text = text[:-1]

                return json.loads(text)
            except (requests.RequestException, json.JSONDecodeError) as e:
                last_exc = e
                if attempt < MAX_RETRIES - 1:
                    wait = RETRY_BACKOFF * (2**attempt)
                    logger.warning(
                        "金十请求失败(尝试 %d/%d)，%s后重试: %s",
                        attempt + 1,
                        MAX_RETRIES,
                        wait,
                        e,
                    )
                    time.sleep(wait)

        raise last_exc

    def fetch_latest(self) -> List[Dict[str, Any]]:
        """获取并暂存增量快讯；成功入账后必须调用 :meth:`ack`。"""

        if self._staged_batch_items or self._staged_watermark is not None:
            return self._staged_batch()
        items, watermark = self._build_batch(baseline=False)
        self._stage_batch(items, watermark)
        return items

    def init_baseline(self) -> List[Dict[str, Any]]:
        """获取并暂存启动快照；成功建立持久基线后再确认水位。"""

        if self._staged_batch_items or self._staged_watermark is not None:
            return self._staged_batch()
        items, watermark = self._build_batch(baseline=True)
        self._stage_batch(items, watermark)
        return items

    def _build_batch(
        self, *, baseline: bool
    ) -> Tuple[List[Dict[str, Any]], Optional[int]]:
        raw_items = self.fetch_raw()
        self.last_poll_complete = True
        enriched = self._enrich_classifications(raw_items)
        observed_ids = [
            self._parse_id(item.get("id"))
            for item in raw_items
            if isinstance(item, dict) and item.get("id")
        ]
        watermark = max(observed_ids) if observed_ids else None
        result = []
        for item in enriched:
            if not self._should_include(item):
                continue
            if not baseline and not self._is_new(item):
                continue
            result.append(item)
        return result, watermark

    def _enrich_classifications(
        self, raw_items: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        if not raw_items:
            self.last_classification_window_size = 0
            self.last_classification_error = ""
            self.last_classification_matches = 0
            self.last_classification_unmatched = 0
            self.last_classification_duplicates = 0
            return []
        try:
            by_id = self._classification_client.fetch_by_id()
        except Exception as exc:
            self.last_classification_window_size = int(
                getattr(self._classification_client, "last_window_size", 0)
            )
            self.last_classification_error = str(exc)
            self.last_classification_matches = 0
            self.last_classification_unmatched = sum(
                1
                for item in raw_items
                if isinstance(item, dict) and str(item.get("id") or "").strip()
            )
            self.last_classification_duplicates = int(
                getattr(self._classification_client, "last_duplicate_ids", 0)
            )
            logger.warning("金十官方分类富化失败，继续普通流: %s", exc)
            return [dict(item) for item in raw_items if isinstance(item, dict)]

        self.last_classification_window_size = int(
            getattr(self._classification_client, "last_window_size", len(by_id))
        )
        self.last_classification_error = ""
        enriched = []
        matches = 0
        observed = 0
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            prepared = dict(item)
            event_id = str(item.get("id") or "").strip()
            if event_id:
                observed += 1
            classify = by_id.get(event_id)
            if classify:
                prepared["classify"] = list(classify)
                matches += 1
            enriched.append(prepared)
        self.last_classification_matches = matches
        self.last_classification_unmatched = max(observed - matches, 0)
        self.last_classification_duplicates = int(
            getattr(self._classification_client, "last_duplicate_ids", 0)
        )
        return enriched

    def _stage_batch(
        self, items: List[Dict[str, Any]], watermark: Optional[int]
    ) -> None:
        self._staged_batch_items = [dict(item) for item in items]
        self._staged_watermark = watermark

    def _staged_batch(self) -> List[Dict[str, Any]]:
        return [dict(item) for item in self._staged_batch_items]

    @staticmethod
    def _has_invalid_identity(item: Any) -> bool:
        if not isinstance(item, dict):
            return False
        value = str(item.get("id") or "").strip()
        return value.casefold() in _INVALID_ID_VALUES

    @classmethod
    def _contains_invalid_identity(cls, items: Any) -> bool:
        if isinstance(items, dict):
            return cls._has_invalid_identity(items)
        if items is None or isinstance(items, (str, int)):
            return False
        return any(cls._has_invalid_identity(item) for item in items)

    @staticmethod
    def _item_ids(items: Any) -> set[str]:
        if isinstance(items, dict):
            items = [items]
        elif items is None:
            return set()
        result = set()
        for item in items:
            value = item.get("id") if isinstance(item, dict) else item
            text = str(value or "").strip()
            if text:
                result.add(text)
        return result

    def ack(self, items: Any) -> Optional[int]:
        """确认完整暂存批次并推进普通流水位。"""

        requested_ids = self._item_ids(items)
        acknowledge_invalid = self._contains_invalid_identity(items)
        acknowledge_all = not requested_ids
        remaining = []
        acknowledged = 0
        for item in self._staged_batch_items:
            item_id = str(item.get("id") or "").strip()
            invalid = self._has_invalid_identity(item)
            selected = acknowledge_all or (
                acknowledge_invalid if invalid else item_id in requested_ids
            )
            if selected:
                acknowledged += 1
            else:
                remaining.append(item)
        self._staged_batch_items = remaining
        self.total_fetched += acknowledged
        if not self._staged_batch_items:
            watermark = self._staged_watermark
            if watermark is not None and (
                self.last_id is None or watermark > self.last_id
            ):
                self.last_id = watermark
            self._staged_watermark = None
        return self.last_id

    def release(self, items: Any) -> None:
        """释放处理失败的批次，使下一轮重新请求且不推进水位。"""

        requested_ids = self._item_ids(items)
        release_invalid = self._contains_invalid_identity(items)
        release_all = not requested_ids
        self._staged_batch_items = [
            item
            for item in self._staged_batch_items
            if not (
                release_all
                or (
                    release_invalid
                    if self._has_invalid_identity(item)
                    else str(item.get("id") or "").strip() in requested_ids
                )
            )
        ]
        if not self._staged_batch_items:
            self._staged_watermark = None

    def _should_include(self, item: Dict[str, Any]) -> bool:
        channels = item.get("channel", [])

        if self.include_channels:
            if not any(ch in self.include_channels for ch in channels):
                return False

        if self.skip_vip:
            data = item.get("data", {})
            if data.get("lock") and not data.get("content"):
                return False

        return True

    def _is_new(self, item: Dict[str, Any]) -> bool:
        item_id = str(item.get("id") or "").strip()
        if item_id.casefold() in _INVALID_ID_VALUES:
            return True
        if self.last_id is None:
            return True
        return self._parse_id(item_id) > self.last_id

    @staticmethod
    def _parse_id(raw_id) -> int:
        try:
            return int(raw_id)
        except (ValueError, TypeError):
            return 0
