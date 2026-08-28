"""金十普通快讯的官方逐条分类富化。

分类接口只作为 ``flash_newest.js`` 的补充请求：它按官方事件 ID 返回
``classify`` 数组，但不会自行创建资讯事件。前端请求标识从金十当前 bundle
在内存中读取，不写入代码、日志或研究文档。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urljoin

import requests

JIN10_HOME_URL = "https://www.jin10.com/"
CLASSIFIED_FLASH_URL = "https://3318fc142ea545eab931e22a61ec6e5c.z3c.jin10.com/flash"
TARGET_CLASSIFICATION_IDS = (12, 26, 33, 35)

# 仅记录已由官方 /classify 目录响应验证的名称。其他官方 classify ID 仍按
# 原数组保存为关系，但不会在这里猜测名称。
PROVEN_CLASSIFICATIONS = {
    12: "外汇",
    13: "欧元",
    14: "英镑",
    15: "日元",
    16: "美元",
    17: "瑞郎",
    18: "人民币",
    26: "央行",
    33: "债券",
    35: "经济数据",
    53: "美联储",
    54: "中国央行",
    55: "欧洲央行",
    56: "日本央行",
    82: "中国",
    83: "美国",
    84: "欧盟",
    85: "日本",
    137: "货币政策调整",
    141: "英国央行",
    159: "澳洲联储",
    160: "新西兰联储",
    161: "加拿大央行",
}

_ASSET_RE = re.compile(
    r"(?:src|href)\s*=\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s>]+))",
    re.IGNORECASE,
)
_APP_ID_RE = re.compile(r"[\"']x-app-id[\"']\s*:\s*[\"']([^\"']+)[\"']")
_VERSION_RE = re.compile(r"classifyXVersion\s*:\s*[\"']([^\"']+)[\"']")


class Jin10ClassificationClient:
    """一次请求四个目标目录，并按官方 ID 返回完整 classify 数组。"""

    def __init__(
        self,
        session: Optional[requests.Session] = None,
        *,
        timeout: int = 30,
    ) -> None:
        self._session = session or requests.Session()
        self.timeout = timeout
        self._request_headers: Optional[Dict[str, str]] = None
        self.last_window_size = 0
        self.last_duplicate_ids = 0

    def fetch_by_id(self) -> Dict[str, Tuple[int, ...]]:
        """返回 ``官方事件 ID -> 完整 classify 数组``。

        请求只筛选四个已验证父目录，但保留响应单条记录中的全部官方
        ``classify`` ID 及其顺序。``kinds`` 和 ``channel`` 不参与映射。
        """

        self.last_window_size = 0
        self.last_duplicate_ids = 0
        response = self._session.get(
            CLASSIFIED_FLASH_URL,
            params={
                "params": json.dumps(
                    {"classify": list(TARGET_CLASSIFICATION_IDS)},
                    separators=(",", ":"),
                )
            },
            headers=self._get_request_headers(),
            timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.json()
        rows = self._response_rows(payload)
        self.last_window_size = len(rows)

        result: Dict[str, Tuple[int, ...]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            event_id = str(row.get("id") or "").strip()
            raw_classify = row.get("classify")
            if not event_id or not isinstance(raw_classify, (list, tuple)):
                continue
            classify: list[int] = []
            for value in raw_classify:
                if isinstance(value, bool):
                    continue
                try:
                    classify.append(int(value))
                except (TypeError, ValueError):
                    continue
            if classify:
                if event_id in result:
                    self.last_duplicate_ids += 1
                result[event_id] = tuple(classify)
        return result

    def _get_request_headers(self) -> Dict[str, str]:
        if self._request_headers is None:
            self._request_headers = self._discover_request_headers()
        return dict(self._request_headers)

    def _discover_request_headers(self) -> Dict[str, str]:
        homepage = self._session.get(JIN10_HOME_URL, timeout=self.timeout)
        homepage.raise_for_status()
        for bundle_url in self._find_bundle_urls(homepage.text):
            bundle = self._session.get(bundle_url, timeout=self.timeout)
            bundle.raise_for_status()

            app_id_match = _APP_ID_RE.search(bundle.text)
            version_match = _VERSION_RE.search(bundle.text)
            if app_id_match is None or version_match is None:
                continue
            return {
                "Accept": "application/json, text/plain, */*",
                "Origin": JIN10_HOME_URL.rstrip("/"),
                "Referer": JIN10_HOME_URL,
                "handleError": "1",
                "x-app-id": app_id_match.group(1),
                "x-version": version_match.group(1),
            }
        raise ValueError("金十前端 bundle 缺少分类请求契约")

    @staticmethod
    def _find_bundle_urls(html: str) -> Tuple[str, ...]:
        assets = []
        for match in _ASSET_RE.finditer(html):
            asset = next((value for value in match.groups() if value), "")
            path = asset.split("?", 1)[0]
            if "/new/js/" not in path or not path.endswith(".js"):
                continue
            url = urljoin(JIN10_HOME_URL, asset)
            if url not in assets:
                assets.append(url)
        if not assets:
            raise ValueError("金十首页未声明前端 bundle")
        assets.sort(
            key=lambda value: (
                0 if "/chunk-common." in value else 1 if "/index." in value else 2,
                value,
            )
        )
        return tuple(assets)

    @staticmethod
    def _response_rows(payload: Any) -> list[Any]:
        if not isinstance(payload, dict):
            raise ValueError("金十分类响应顶层不是对象")
        if payload.get("status") not in (None, 200):
            raise ValueError(
                f"金十分类响应失败: {payload.get('status')} {payload.get('message', '')}"
            )
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise ValueError("金十分类响应 data 不是数组")
        return rows
