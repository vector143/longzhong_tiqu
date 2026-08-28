"""WSCN crawler/formatter 的来源事件契约测试。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crawl.wallstreetcn import WallStreetCNLiveCrawler
from crawl.wallstreetcn_formatter import WallStreetCNFormatter


EXPECTED_CLEANED_KEYS = {
    "cleaned_text",
    "date",
    "institution",
    "title",
    "period",
    "category",
    "researchers",
    "content_type",
    "source_json_path",
    "content_digest",
    "publish_time",
    "source_url",
    "article_id",
}


class _Response:
    def __init__(self, payload: Dict[str, Any]) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Dict[str, Any]:
        return self.payload


def _raw_item(*, item_id: Any = 8301, channels=None, **extra: Any) -> Dict[str, Any]:
    item = {
        "id": item_id,
        "title": "央行释放流动性信号",
        "content": "<p>正文</p>",
        "content_text": "正文",
        "display_time": 1770690364,
        "uri": "/livenews/8301",
        "channels": channels or ["global-channel", "forex-channel"],
        "score": 1,
    }
    item.update(extra)
    return item


def test_fetch_and_parse_preserve_wscn_id_channels_and_source_url(monkeypatch):
    raw = _raw_item()
    crawler = WallStreetCNLiveCrawler()

    monkeypatch.setattr(
        crawler.session,
        "get",
        lambda *_args, **_kwargs: _Response(
            {
                "code": 20000,
                "data": {
                    "items": [raw],
                    "next_cursor": None,
                    "polling_cursor": "8301",
                },
            }
        ),
    )

    fetched = crawler.fetch_lives(channel="forex-channel", limit=1)
    parsed = crawler.parse_live_item(fetched["data"][0])

    assert parsed["id"] == raw["id"]
    assert parsed["channels"] == raw["channels"]
    assert parsed["uri"] == raw["uri"]
    assert parsed["url"] == raw["uri"]
    assert parsed["source_url"] == raw["uri"]


def test_missing_wscn_id_is_not_derived_from_title_or_time():
    item = WallStreetCNLiveCrawler().parse_live_item(
        _raw_item(item_id=None, channels=["global-channel"])
    )

    standard = WallStreetCNFormatter().format_to_standard(item)

    assert item["id"] is None
    assert standard["article_id"] == ""
    assert standard["source_url"] == item["source_url"]
    assert set(standard) == EXPECTED_CLEANED_KEYS


def test_formatter_accepts_raw_source_url_and_keeps_exact_13_keys():
    raw = _raw_item(
        item_id="wscn-8302",
        channels=["global-channel"],
        source_url="https://wallstreetcn.com/livenews/8302",
    )

    standard = WallStreetCNFormatter().format_to_standard(raw)

    assert standard["article_id"] == "wscn-8302"
    assert standard["source_url"] == raw["source_url"]
    assert set(standard) == EXPECTED_CLEANED_KEYS


def test_specific_channel_wins_when_global_channel_is_first():
    formatter = WallStreetCNFormatter()

    forex = formatter.format_to_standard(
        _raw_item(item_id=8303, channels=["global-channel", "forex-channel"])
    )
    bond = formatter.format_to_standard(
        _raw_item(item_id=8304, channels=["global-channel", "bond-channel"])
    )

    assert forex["category"] == "外汇市场"
    assert bond["category"] == "债券市场"


def test_incremental_fetch_skips_items_without_id_or_source_url(monkeypatch):
    crawler = WallStreetCNLiveCrawler()
    missing_identity = _raw_item(item_id="", channels=["global-channel"], uri="")
    valid = _raw_item(item_id=8305, channels=["global-channel"])

    monkeypatch.setattr(
        crawler,
        "fetch_lives",
        lambda **_kwargs: {
            "success": True,
            "data": [missing_identity, valid],
            "next_cursor": None,
            "polling_cursor": "8305",
            "error": None,
        },
    )

    result = crawler.fetch_incremental_with_meta(last_id=None, limit=2)

    assert [item["id"] for item in result.items] == [8305]


def test_incremental_fetch_uses_source_url_when_id_is_missing(monkeypatch):
    crawler = WallStreetCNLiveCrawler()
    url_only = _raw_item(
        item_id="",
        channels=["global-channel"],
        uri="",
        source_url="https://wallstreetcn.com/livenews/url-only",
    )

    monkeypatch.setattr(
        crawler,
        "fetch_lives",
        lambda **_kwargs: {
            "success": True,
            "data": [url_only],
            "next_cursor": None,
            "polling_cursor": None,
            "error": None,
        },
    )

    result = crawler.fetch_incremental_with_meta(last_id=8300, limit=1)

    assert result.complete is True
    assert result.items[0]["source_url"] == url_only["source_url"]
