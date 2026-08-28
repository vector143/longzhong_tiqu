"""
金十期货（qihuo.jin10.com）数据爬虫

提供期货快讯、期货日历、期现基差三类核心数据的抓取，支持增量去重。
"""

import json
import logging
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

MAX_RETRIES = 3
RETRY_BACKOFF = 1.0

# 各子域对应的认证信息，缺失或版本错误都会导致 502
APP_CONFIG = {
    "qh-flash-api.jin10.com": {"app_id": "KxBcVoDHStE6CUkQ", "version": "1.0.0"},
    "qhcal-api.jin10.com": {"app_id": "1coXNOi34tU5TDTl", "version": "1.0"},
    "mp-api.jin10.com": {"app_id": "fiXF2nOnDycGutVA", "version": "1.0"},
    "28e2bd69d5104a428d25ff1df132b716.z3c.jin10.com": {
        "app_id": "KxBcVoDHStE6CUkQ",
        "version": "1.0",
    },
}

CHANNEL_MAP = {
    -1: "综合",
    19: "油脂油料",
    20: "钢矿",
    21: "煤炭",
    22: "油气",
    23: "贵金属",
    24: "有色",
    25: "化工",
    26: "碳排放",
    27: "糖棉果蛋",
    28: "谷物",
    29: "生猪",
    30: "宏观",
    31: "平衡表",
    32: "热图科普",
    60: "VIP",
}

DEFAULT_FLASH_CHANNELS = (-1, 19, 20, 22, 23, 24, 25, 29, 31, 32)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MEDIA_URL_KEYS = (
    "public_url",
    "publicUrl",
    "url",
    "link",
    "href",
)
_MEDIA_TYPE_KEYS = ("media_type", "mediaType", "mime_type", "mimeType", "type")


def _clean_text(value: Any) -> str:
    """将官方响应中的可读字段转换为非空纯文本。"""
    if value is None:
        return ""
    text = str(value).strip()
    return _HTML_TAG_RE.sub("", text).strip()


def _public_url(value: Any) -> str:
    """只接受公开 HTTP(S) URL，不触发网络请求。"""
    if not isinstance(value, str):
        return ""
    url = value.strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return url


def _iter_values(value: Any) -> List[Any]:
    if isinstance(value, (list, tuple, set)):
        return list(value)
    if value is None:
        return []
    return [value]


def _first_text(mapping: Dict[str, Any], keys: Tuple[str, ...]) -> str:
    for key in keys:
        text = _clean_text(mapping.get(key))
        if text:
            return text
    return ""


def _infer_media_type(url: str, default: str = "link") -> str:
    if default:
        normalized = str(default).strip()
        if normalized and normalized not in {"0", "1", "2", "3"}:
            return normalized
    path = urlparse(url).path.lower()
    if path.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")):
        return "image"
    return "link"


def _coerce_media_ref(
    value: Any, default_type: str = "link"
) -> Optional[Dict[str, str]]:
    """将一个媒体/remark项规整成账本可消费的三字段引用。"""
    if isinstance(value, str):
        url = _public_url(value)
        if url:
            return {
                "media_type": _infer_media_type(url, default_type),
                "public_url": url,
                "remark": "",
            }
        remark = _clean_text(value)
        if remark:
            return {
                "media_type": default_type or "remark",
                "public_url": "",
                "remark": remark,
            }
        return None

    if not isinstance(value, dict):
        return None

    url = ""
    for key in _MEDIA_URL_KEYS:
        url = _public_url(value.get(key))
        if url:
            break
    media_type = _first_text(value, _MEDIA_TYPE_KEYS)
    remark = _first_text(value, ("remark", "title", "text", "name", "content"))
    if not url and not remark:
        return None
    return {
        "media_type": _infer_media_type(url, media_type or default_type),
        "public_url": url,
        "remark": remark,
    }


def extract_media_refs(item: Dict[str, Any]) -> List[Dict[str, str]]:
    """提取 Qihuo 32 图文响应中的媒体类型、公开 URL 和 remark。

    这里只整理官方响应里已经给出的字符串引用；不会请求图片、详情页，也不会
    进行 OCR。返回字段固定为 ``media_type``、``public_url``、``remark``，便于
    后续事件账本写入独立的媒体关系表。
    """
    if not isinstance(item, dict):
        return []

    data = item.get("data")
    if not isinstance(data, dict):
        data = {}

    refs: List[Dict[str, str]] = []
    seen = set()

    def add(value: Any, default_type: str = "link") -> None:
        for candidate in _iter_values(value):
            ref = _coerce_media_ref(candidate, default_type=default_type)
            if not ref:
                continue
            key = (ref["media_type"], ref["public_url"], ref["remark"])
            if key in seen:
                continue
            seen.add(key)
            refs.append(ref)

    # 热图接口使用 data.pic；它是公开图片 URL，但绝不能在此下载。
    for key in ("pic", "image", "image_url", "imageUrl", "cover", "cover_url"):
        if key in data:
            add(data.get(key), default_type="image")

    # 兼容官方响应中显式的媒体对象/数组和公开链接字段。
    for container in (data.get("media"), data.get("medias"), item.get("media")):
        add(container)
    for mapping in (data, item):
        url = ""
        for key in _MEDIA_URL_KEYS:
            url = _public_url(mapping.get(key))
            if url:
                break
        if url:
            media_type = _first_text(mapping, _MEDIA_TYPE_KEYS)
            add(
                {
                    "media_type": media_type,
                    "public_url": url,
                    "remark": _first_text(mapping, ("remark", "title")),
                },
                default_type="link",
            )

    # 某些热图响应的可读跳转入口放在顶层 remark 数组。
    add(item.get("remark"), default_type="link")
    # 调用方重放/转交时若已整理过引用，也保持其内容而不复制下载。
    add(item.get("media_refs"), default_type="link")
    return refs


class QihuoCrawler:
    """金十期货数据爬虫"""

    def __init__(
        self,
        include_channels: Tuple[int, ...] = DEFAULT_FLASH_CHANNELS,
        skip_vip: bool = True,
    ):
        self.include_channels = set(include_channels)
        self.skip_vip = skip_vip
        self.last_id: Optional[str] = None
        self.last_poll_complete: bool = True
        self.total_fetched: int = 0
        # staged fetch 的暂存区。未 ack 前不推进 last_id，失败时下一轮可重放同一批。
        self._staged_items: Dict[str, Dict[str, Any]] = {}
        self._staged_watermark: Optional[str] = None
        self._session = requests.Session()
        self._session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Referer": "https://qihuo.jin10.com/",
                "Origin": "https://qihuo.jin10.com",
                "Accept": "application/json, text/plain, */*",
            }
        )

    # ------------------------------------------------------------------
    # 通用请求
    # ------------------------------------------------------------------
    def _request(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        method: str = "GET",
        **kwargs,
    ) -> Dict[str, Any]:
        """发送请求并解析 JSON，自动注入 x-app-id 与 x-version"""
        host = url.split("/", 3)[2]
        headers = kwargs.pop("headers", {})
        cfg = APP_CONFIG.get(host)
        if cfg:
            headers.setdefault("x-app-id", cfg["app_id"])
            headers.setdefault("x-version", cfg["version"])

        last_exc: Optional[Exception] = None
        for attempt in range(MAX_RETRIES):
            try:
                resp = self._session.request(
                    method,
                    url,
                    params=params,
                    headers=headers,
                    timeout=30,
                    **kwargs,
                )
                resp.raise_for_status()
                return resp.json()
            except (requests.RequestException, json.JSONDecodeError) as e:
                last_exc = e
                if attempt < MAX_RETRIES - 1:
                    wait = RETRY_BACKOFF * (2**attempt)
                    logger.warning(
                        "金十期货请求失败(尝试 %d/%d)，%s后重试: %s",
                        attempt + 1,
                        MAX_RETRIES,
                        wait,
                        e,
                    )
                    time.sleep(wait)

        raise last_exc

    # ------------------------------------------------------------------
    # 快讯
    # ------------------------------------------------------------------
    def fetch_flash_list(
        self,
        channel: int = -1,
        max_time: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        获取期货快讯列表

        Args:
            channel: 频道 ID，默认 -1 综合
            max_time: 翻页时间戳，格式 "YYYY-MM-DD HH:MM:SS"

        Returns:
            快讯条目列表
        """
        params: Dict[str, Any] = {"channel": channel}
        if max_time:
            params["max_time"] = max_time

        result = self._request(
            "https://qh-flash-api.jin10.com/get_flash_list",
            params=params,
        )
        return result.get("data", []) or []

    def fetch_flash_detail(self, flash_id: str) -> Optional[Dict[str, Any]]:
        """获取单条快讯详情"""
        result = self._request(
            "https://qh-flash-api.jin10.com/get_flash_detail",
            params={"flash_id": flash_id},
        )
        return result.get("data")

    def fetch_channels(self) -> List[Dict[str, Any]]:
        """获取频道列表"""
        result = self._request("https://qh-flash-api.jin10.com/get_channel_list")
        return result.get("data", []) or []

    @staticmethod
    def _channel_ids(item: Dict[str, Any]) -> List[Any]:
        channels = item.get("channel", [])
        if isinstance(channels, (list, tuple, set)):
            return list(channels)
        return [] if channels is None else [channels]

    @classmethod
    def _has_channel(cls, item: Dict[str, Any], channel_id: int) -> bool:
        return any(str(value) == str(channel_id) for value in cls._channel_ids(item))

    @classmethod
    def _merge_channels(cls, left: Any, right: Any) -> List[Any]:
        """合并同一 ID 从多个频道返回的完整频道列表，并保留原始 ID 值。"""
        merged: List[Any] = []
        for value in cls._channel_ids({"channel": left}) + cls._channel_ids(
            {"channel": right}
        ):
            if not any(str(value) == str(existing) for existing in merged):
                merged.append(value)
        return merged

    @classmethod
    def _merge_items(
        cls, existing: Dict[str, Any], incoming: Dict[str, Any]
    ) -> Dict[str, Any]:
        """合并重复响应，避免后一个频道覆盖原站返回的频道关系。"""
        merged = dict(existing)
        merged["channel"] = cls._merge_channels(
            existing.get("channel", []), incoming.get("channel", [])
        )

        existing_data = existing.get("data")
        incoming_data = incoming.get("data")
        if isinstance(existing_data, dict) and isinstance(incoming_data, dict):
            data = dict(existing_data)
            for key, value in incoming_data.items():
                if key not in data or not _clean_text(data.get(key)):
                    data[key] = value
            merged["data"] = data
        else:
            for key, value in incoming.items():
                if key not in merged or merged[key] in (None, "", [], {}):
                    merged[key] = value

        # remark/media_refs 也可能只在某一个频道响应中出现。
        for key in ("remark", "media_refs", "tags"):
            current = merged.get(key)
            incoming_value = incoming.get(key)
            if current in (None, "", [], {}):
                if incoming_value not in (None, "", [], {}):
                    merged[key] = incoming_value
            elif isinstance(current, list) and isinstance(incoming_value, list):
                for value in incoming_value:
                    if value not in current:
                        current.append(value)
        return merged

    @staticmethod
    def _item_id(item: Dict[str, Any]) -> str:
        value = item.get("id")
        return "" if value is None else str(value).strip()

    @classmethod
    def _item_has_public_content(cls, item: Dict[str, Any]) -> bool:
        data = item.get("data")
        if not isinstance(data, dict):
            data = {}

        # 仅标题不构成公开内容；正文/摘要、remark 或结构化媒体才算有效。
        for value in (
            data.get("content"),
            data.get("summary"),
            item.get("content"),
            item.get("summary"),
        ):
            if _clean_text(value):
                return True

        refs = item.get("media_refs")
        if refs is None and cls._has_channel(item, 32):
            refs = extract_media_refs(item)
        return any(
            isinstance(ref, dict)
            and (_public_url(ref.get("public_url")) or _clean_text(ref.get("remark")))
            for ref in _iter_values(refs)
        )

    def _should_include_flash(self, item: Dict[str, Any]) -> bool:
        if self.include_channels:
            if not any(
                any(str(ch) == str(allowed) for allowed in self.include_channels)
                for ch in self._channel_ids(item)
            ):
                return False
        if self.skip_vip:
            data = item.get("data", {})
            if not isinstance(data, dict):
                data = {}
            if self._has_channel(item, 60) or data.get("lock") or item.get("lock"):
                return False
        return self._item_has_public_content(item)

    @classmethod
    def _prepare_flash_item(cls, item: Dict[str, Any]) -> Dict[str, Any]:
        """在不改写官方字段的前提下，为 32 频道附加原始媒体引用。"""
        prepared = dict(item)
        if cls._has_channel(prepared, 32):
            prepared["media_refs"] = extract_media_refs(prepared)
        return prepared

    def _fetch_flash_snapshot(self) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """拉取并按原站 ID 合并一轮各频道响应，返回所有观察到的最大 ID。"""
        merged: Dict[str, Dict[str, Any]] = {}
        observed_ids: List[str] = []
        poll_complete = True

        for channel in sorted(self.include_channels):
            try:
                items = self.fetch_flash_list(channel=channel)
            except Exception as e:
                logger.warning("金十期货快讯频道 %s 请求失败: %s", channel, e)
                poll_complete = False
                continue

            for item in items:
                if not isinstance(item, dict):
                    continue
                item_id = self._item_id(item)
                if not item_id:
                    continue
                observed_ids.append(item_id)
                if item_id in merged:
                    merged[item_id] = self._merge_items(merged[item_id], item)
                else:
                    merged[item_id] = dict(item)

        watermark = max(observed_ids) if observed_ids else None
        self.last_poll_complete = poll_complete
        return list(merged.values()), watermark

    def _build_flash_batch(
        self, baseline: bool = False
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        snapshot, observed_watermark = self._fetch_flash_snapshot()
        result: List[Dict[str, Any]] = []
        candidate_ids: List[str] = []

        for item in snapshot:
            item_id = self._item_id(item)
            if not item_id:
                continue
            if not baseline and self.last_id is not None and item_id <= self.last_id:
                continue
            candidate_ids.append(item_id)
            if not self._should_include_flash(item):
                continue
            result.append(self._prepare_flash_item(item))

        result.sort(key=lambda value: self._item_id(value))
        watermark = max(candidate_ids) if candidate_ids else None
        # baseline 需要把当前快照的最大 ID 作为可确认水位；轮询只取 last_id 之后的 ID。
        if baseline and observed_watermark:
            watermark = observed_watermark
        return result, watermark

    def _stage_batch(
        self, items: List[Dict[str, Any]], watermark: Optional[str]
    ) -> None:
        for item in items:
            item_id = self._item_id(item)
            if item_id:
                self._staged_items[item_id] = item
        if watermark and (
            self._staged_watermark is None or watermark > self._staged_watermark
        ):
            self._staged_watermark = watermark

    def _staged_batch(self) -> List[Dict[str, Any]]:
        """返回当前尚未确认的批次，不重新请求来源。"""
        return sorted(
            (dict(item) for item in self._staged_items.values()),
            key=lambda value: self._item_id(value),
        )

    @staticmethod
    def _ack_ids(items: Any) -> List[str]:
        if isinstance(items, dict):
            items = [items]
        elif isinstance(items, (str, int)):
            items = [items]
        elif items is None:
            return []

        ids: List[str] = []
        for item in items:
            if isinstance(item, dict):
                value = item.get("id")
            else:
                value = item
            if value is not None and str(value).strip():
                ids.append(str(value).strip())
        return ids

    def ack(self, items: Any) -> Optional[str]:
        """确认成功处理的暂存批次并推进水位。

        ``items`` 通常就是最近一次 fetch 返回的整批条目。空批次也需要显式
        确认，以便安全跳过的 VIP/空内容条目能够推进观察水位。
        """
        staged_ids = set(self._staged_items)
        requested_ids = set(self._ack_ids(items))
        if not requested_ids:
            # 空批次表示调用方已处理完当前暂存快照（可能所有条目都被过滤）。
            acknowledged_ids = staged_ids
        else:
            acknowledged_ids = requested_ids.intersection(staged_ids)

        self.total_fetched += len(acknowledged_ids)
        for item_id in acknowledged_ids:
            self._staged_items.pop(item_id, None)

        # 只有当前暂存批次全部确认后才推进完整观察水位，避免确认一个较新的
        # 条目时跳过仍未处理的较旧条目。
        if not self._staged_items:
            watermark = self._staged_watermark
            if watermark and (self.last_id is None or watermark > self.last_id):
                self.last_id = watermark
            self._staged_watermark = None
        return self.last_id

    def release(self, items: Any) -> None:
        """释放处理失败的暂存批次，使其下一次可以原样重放。"""
        requested_ids = set(self._ack_ids(items))
        if not requested_ids:
            self._staged_items.clear()
            self._staged_watermark = None
            return

        for item_id in requested_ids:
            self._staged_items.pop(item_id, None)
        if not self._staged_items:
            self._staged_watermark = None

    def fetch_latest_flash(self) -> List[Dict[str, Any]]:
        """增量获取并暂存快讯；处理成功后必须调用 :meth:`ack`。"""
        if self._staged_items or self._staged_watermark:
            return self._staged_batch()
        items, watermark = self._build_flash_batch(baseline=False)
        self._stage_batch(items, watermark)
        return items

    def init_flash_baseline(self) -> List[Dict[str, Any]]:
        """获取并暂存启动基线；处理成功后必须调用 :meth:`ack`。"""
        if self._staged_items or self._staged_watermark:
            return self._staged_batch()
        items, watermark = self._build_flash_batch(baseline=True)
        self._stage_batch(items, watermark)
        return items

    # ------------------------------------------------------------------
    # 日历
    # ------------------------------------------------------------------
    def fetch_calendar(
        self,
        date: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        获取期货财经日历

        Args:
            date: 日期，格式 YYYYMMDD，默认今天

        Returns:
            日历事件列表
        """
        if date is None:
            date = datetime.now().strftime("%Y%m%d")

        result = self._request(
            "https://qhcal-api.jin10.com/data",
            params={"date": date},
        )
        data = result.get("data", []) or []
        for item in data:
            item["_date"] = date
        return data

    def fetch_calendar_range(
        self,
        start_date: str,
        end_date: str,
    ) -> List[Dict[str, Any]]:
        """获取一段日期范围内的日历数据"""
        items: List[Dict[str, Any]] = []
        cur = datetime.strptime(start_date, "%Y%m%d")
        end = datetime.strptime(end_date, "%Y%m%d")
        while cur <= end:
            date_str = cur.strftime("%Y%m%d")
            try:
                items.extend(self.fetch_calendar(date_str))
            except Exception as e:
                logger.warning("金十期货日历 %s 获取失败: %s", date_str, e)
            cur += timedelta(days=1)
        return items

    # ------------------------------------------------------------------
    # 期现基差
    # ------------------------------------------------------------------
    def fetch_basis(self, date: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        获取期现基差数据

        Args:
            date: 日期，格式 YYYY-MM-DD，默认今天

        Returns:
            基差条目列表（平铺）
        """
        if date is None:
            date = datetime.now().strftime("%Y-%m-%d")

        result = self._request(
            "https://28e2bd69d5104a428d25ff1df132b716.z3c.jin10.com/basic_data",
            params={"date": date},
        )
        groups = result.get("data", {}).get("list", []) or []
        flat: List[Dict[str, Any]] = []
        for group in groups:
            group_name = group.get("name", "")
            for row in group.get("data", []) or []:
                row = dict(row)
                row["_group"] = group_name
                row["_date"] = date
                flat.append(row)
        return flat

    # ------------------------------------------------------------------
    # 动态数据卡片
    # ------------------------------------------------------------------
    def fetch_dynamic_data(
        self,
        tb_name: str,
        search: Optional[Dict[str, Any]] = None,
        page: int = 1,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """
        获取 mp-api 动态数据表

        Args:
            tb_name: 表名，如 _vir_20（仓单）、_vir_22（基差）、_vir_23（资金流）
            search: 查询条件，默认 {"status": 1}
            page: 页码
            limit: 每页数量
        """
        if search is None:
            search = {"status": 1}

        params = {
            "tb_name": tb_name,
            "order": "date,desc",
            "search": json.dumps(search, ensure_ascii=False, separators=(",", ":")),
            "page": page,
            "limit": limit,
        }

        result = self._request(
            "https://mp-api.jin10.com/api/dynamic-data/child",
            params=params,
        )
        return result.get("data", []) or []
