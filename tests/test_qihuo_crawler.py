"""
金十期货爬虫测试
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crawl.qihuo_crawler import (
    CHANNEL_MAP,
    DEFAULT_FLASH_CHANNELS,
    QihuoCrawler,
)
from crawl.qihuo_formatter import QihuoFormatter


STANDARD_KEYS = {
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


# ---------------------------------------------------------------------------
# Formatter 单元测试
# ---------------------------------------------------------------------------
class TestQihuoFormatter:
    def test_format_flash_basic(self):
        item = {
            "id": "20260724161515487800",
            "time": "2026-07-24 16:15:15",
            "channel": [24],
            "important": 1,
            "data": {"content": "LME铜库存减少4650吨。", "title": ""},
        }
        fmt = QihuoFormatter()
        result = fmt.format_flash(item)
        assert result["article_id"] == "20260724161515487800"
        assert result["institution"] == "金十期货"
        assert result["category"] == "有色"
        assert result["content_type"] == "快讯"
        assert "LME铜库存减少4650吨" in result["cleaned_text"]
        assert result["source_url"].endswith("flashDetail.html?id=20260724161515487800")
        assert len(result["content_digest"]) == 40

    def test_format_flash_multi_channel(self):
        item = {
            "id": "20260724160058794800",
            "time": "2026-07-24 16:00:58",
            "channel": [30, 60],
            "important": 0,
            "data": {"content": "商务部公告...", "title": ""},
        }
        fmt = QihuoFormatter()
        result = fmt.format_flash(item)
        assert "宏观" in result["category"]
        assert "VIP" not in result["category"]

    def test_format_flash_without_origin_id_does_not_invent_detail_url(self):
        item = {
            "time": "2026-07-24 16:00:58",
            "channel": [31],
            "important": 0,
            "data": {"content": "缺少原站身份的公开正文", "title": ""},
        }

        result = QihuoFormatter().format_flash(item)

        assert result["article_id"] == ""
        assert result["source_url"] == ""

    def test_format_calendar(self):
        item = {
            "id": 1182595,
            "dataId": 1182595,
            "name": "MPOA马棕油产量预估",
            "title": "马来西亚7月1-20日MPOA马棕油产量预估",
            "country": "马来西亚",
            "actual": "6.85",
            "consensus": None,
            "previous": "4.76",
            "unit": "%",
            "star": 3,
            "qh_affect_text": "马棕油",
            "status_name": "利空",
            "publictime": "2026-07-24 00:00:00",
            "datename": "7月1-20日",
        }
        fmt = QihuoFormatter()
        result = fmt.format_calendar(item)
        assert result["article_id"] == "1182595"
        assert result["category"] == "马棕油"
        assert result["content_type"] == "数据"
        assert "公布值：6.85 %" in result["cleaned_text"]
        assert "影响：利空" in result["cleaned_text"]

    def test_format_basis(self):
        item = {
            "id": 125279,
            "category": "不锈钢",
            "city": "无锡",
            "spec": "宝新不锈钢304/2B卷板",
            "spot_data": 15000,
            "futures_data": 15200,
            "jicha": -200,
            "jicha_rate": -1.32,
            "futures_code": "ss2501.SHFE",
            "unit": "元/吨",
            "_date": "2026-07-24",
        }
        fmt = QihuoFormatter()
        result = fmt.format_basis(item)
        assert result["article_id"] == "125279"
        assert result["category"] == "不锈钢"
        assert result["content_type"] == "基差"
        assert "现货价：15000 元/吨" in result["cleaned_text"]
        assert "基差率：-1.32%" in result["cleaned_text"]

    def test_format_dynamic(self):
        item = {
            "id": 1403405,
            "date": "2026-07-24",
            "c_2": "豆粕",
            "c_4": 40352,
            "c_5": -166,
            "c_6": -0.41,
            "c_7": 40352,
        }
        fmt = QihuoFormatter()
        result = fmt.format_dynamic(item, tb_name="_vir_20")
        assert result["article_id"] == "1403405"
        assert result["category"] == "豆粕"
        assert result["content_type"] == "仓单日报"
        assert "豆粕_仓单日报" in result["title"]

    def test_format_heatmap_keeps_media_refs_out_of_cleaned_top_level(self):
        item = {
            "id": "20260724161515487800",
            "time": "2026-07-24 16:15:15",
            "channel": [25, 32],
            "important": 1,
            "data": {
                "content": "橡胶供给扰动预期升温。",
                "title": "",
                "pic": "https://flash-scdn.jin10.com/heatmap.jpg",
            },
            "remark": [
                {
                    "id": 1024,
                    "link": "https://qihuo.jin10.com/articleDetail.html?id=228574",
                    "title": "相关链接",
                    "type": "link",
                }
            ],
            "media_refs": [
                {
                    "media_type": "image",
                    "public_url": "https://flash-scdn.jin10.com/heatmap.jpg",
                    "remark": "",
                },
                {
                    "media_type": "link",
                    "public_url": "https://qihuo.jin10.com/articleDetail.html?id=228574",
                    "remark": "相关链接",
                },
            ],
        }

        result = QihuoFormatter().format_flash(item)

        assert set(result) == STANDARD_KEYS
        assert "media_refs" not in result
        assert "相关链接" in result["cleaned_text"]
        assert (
            "https://qihuo.jin10.com/articleDetail.html?id=228574"
            in result["cleaned_text"]
        )
        assert "https://flash-scdn.jin10.com/heatmap.jpg" in result["cleaned_text"]


# ---------------------------------------------------------------------------
# Crawler 单元测试（mock 网络）
# ---------------------------------------------------------------------------
class TestQihuoCrawler:
    def test_default_flash_channels_include_balance_sheet_and_heatmap(self):
        assert 31 in DEFAULT_FLASH_CHANNELS
        assert 32 in DEFAULT_FLASH_CHANNELS

    def test_should_include_flash_filters_vip(self):
        crawler = QihuoCrawler(include_channels=(-1, 19))
        assert crawler._should_include_flash(
            {
                "channel": [19],
                "data": {"content": "正常内容"},
            }
        )
        assert not crawler._should_include_flash(
            {
                "channel": [20],
                "data": {"content": "正常内容"},
            }
        )
        assert not crawler._should_include_flash(
            {
                "channel": [19],
                "data": {"lock": True, "content": ""},
            }
        )

    def test_channel_map_covers_known_channels(self):
        assert CHANNEL_MAP[-1] == "综合"
        assert CHANNEL_MAP[19] == "油脂油料"
        assert CHANNEL_MAP[60] == "VIP"

    def test_fetch_flash_list_parses_response(self):
        crawler = QihuoCrawler()
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "status": 200,
            "data": [{"id": "1", "time": "2026-07-24 16:00:00"}],
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(crawler._session, "request", return_value=mock_resp):
            items = crawler.fetch_flash_list(channel=-1)
            assert len(items) == 1
            assert items[0]["id"] == "1"

    def test_init_flash_baseline_requires_explicit_ack(self):
        crawler = QihuoCrawler(include_channels=(-1,))
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "status": 200,
            "data": [
                {
                    "id": "20260724161515487800",
                    "time": "2026-07-24 16:15:15",
                    "channel": [-1],
                    "data": {"content": "a"},
                },
                {
                    "id": "20260724161515487700",
                    "time": "2026-07-24 16:15:14",
                    "channel": [-1],
                    "data": {"content": "b"},
                },
            ],
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(crawler._session, "request", return_value=mock_resp):
            items = crawler.init_flash_baseline()
            assert len(items) == 2
            assert crawler.last_id is None
            crawler.ack(items)
            assert crawler.last_id == "20260724161515487800"

    def test_fetch_latest_flash_returns_only_new_items(self):
        crawler = QihuoCrawler(include_channels=(-1,))
        crawler.last_id = "20260724161515487700"
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "status": 200,
            "data": [
                {
                    "id": "20260724161515487800",
                    "time": "2026-07-24 16:15:15",
                    "channel": [-1],
                    "data": {"content": "a"},
                },
                {
                    "id": "20260724161515487700",
                    "time": "2026-07-24 16:15:14",
                    "channel": [-1],
                    "data": {"content": "b"},
                },
            ],
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(crawler._session, "request", return_value=mock_resp):
            items = crawler.fetch_latest_flash()
            assert len(items) == 1
            assert items[0]["id"] == "20260724161515487800"
            assert crawler.last_id == "20260724161515487700"
            crawler.ack(items)
            assert crawler.last_id == "20260724161515487800"

    def test_heatmap_keeps_all_channel_ids_and_extracts_media_refs(self):
        crawler = QihuoCrawler(include_channels=(32,))
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "status": 200,
            "data": [
                {
                    "id": "20260724161515487800",
                    "time": "2026-07-24 16:15:15",
                    "channel": [25, 32],
                    "important": 1,
                    "data": {
                        "content": "橡胶供给扰动预期升温。",
                        "title": "",
                        "pic": "https://flash-scdn.jin10.com/heatmap.jpg",
                    },
                    "remark": [
                        {
                            "id": 1024,
                            "link": "https://qihuo.jin10.com/articleDetail.html?id=228574",
                            "title": "相关链接",
                            "type": "link",
                        }
                    ],
                }
            ],
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(crawler._session, "request", return_value=mock_resp) as req:
            items = crawler.fetch_latest_flash()

        assert len(items) == 1
        assert items[0]["channel"] == [25, 32]
        assert items[0]["media_refs"] == [
            {
                "media_type": "image",
                "public_url": "https://flash-scdn.jin10.com/heatmap.jpg",
                "remark": "",
            },
            {
                "media_type": "link",
                "public_url": "https://qihuo.jin10.com/articleDetail.html?id=228574",
                "remark": "相关链接",
            },
        ]
        assert req.call_count == 1
        assert all(
            "flash-scdn.jin10.com/heatmap.jpg" not in str(c) for c in req.call_args_list
        )
        assert crawler.last_id is None

    def test_staged_fetch_replays_until_ack(self):
        crawler = QihuoCrawler(include_channels=(32,))
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "status": 200,
            "data": [
                {
                    "id": "20260724161515487800",
                    "time": "2026-07-24 16:15:15",
                    "channel": [32],
                    "data": {"content": "可公开正文"},
                }
            ],
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(crawler._session, "request", return_value=mock_resp):
            first = crawler.fetch_latest_flash()
            replay = crawler.fetch_latest_flash()

            assert [x["id"] for x in first] == ["20260724161515487800"]
            assert [x["id"] for x in replay] == ["20260724161515487800"]
            assert crawler.last_id is None

            crawler.release(first)
            retry = crawler.fetch_latest_flash()
            assert [x["id"] for x in retry] == ["20260724161515487800"]
            assert crawler.last_id is None

            crawler.ack(retry)
            assert crawler.last_id == "20260724161515487800"
            assert crawler.total_fetched == 1

            assert crawler.fetch_latest_flash() == []

    def test_staged_baseline_replays_until_ack(self):
        crawler = QihuoCrawler(include_channels=(32,))
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "status": 200,
            "data": [
                {
                    "id": "20260724161515487800",
                    "time": "2026-07-24 16:15:15",
                    "channel": [32],
                    "data": {"content": "基线正文"},
                }
            ],
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(crawler._session, "request", return_value=mock_resp):
            baseline = crawler.init_flash_baseline()
            assert crawler.last_id is None
            assert crawler.init_flash_baseline()[0]["id"] == baseline[0]["id"]
            crawler.ack(baseline)
            assert crawler.last_id == "20260724161515487800"

    def test_duplicate_responses_merge_all_channel_ids(self):
        crawler = QihuoCrawler(include_channels=(19, 32))
        responses = []
        for channel in ([19], [32]):
            response = MagicMock()
            response.raise_for_status = MagicMock()
            response.json.return_value = {
                "status": 200,
                "data": [
                    {
                        "id": "20260724161515487800",
                        "time": "2026-07-24 16:15:15",
                        "channel": channel,
                        "data": {"content": "同一条公开正文"},
                    }
                ],
            }
            responses.append(response)

        with patch.object(crawler._session, "request", side_effect=responses):
            items = crawler.fetch_latest_flash()

        assert len(items) == 1
        assert items[0]["channel"] == [19, 32]

    def test_partial_channel_snapshot_is_marked_incomplete(self):
        crawler = QihuoCrawler(include_channels=(31, 32))

        def fetch(channel, max_time=None):
            del max_time
            if channel == 32:
                raise RuntimeError("channel unavailable")
            return [
                {
                    "id": "20260724161515487800",
                    "time": "2026-07-24 16:15:15",
                    "channel": [31],
                    "data": {"content": "供需平衡表"},
                }
            ]

        with patch.object(crawler, "fetch_flash_list", side_effect=fetch):
            items = crawler.init_flash_baseline()

        assert len(items) == 1
        assert crawler.last_poll_complete is False

    def test_skips_vip_title_only_and_keeps_public_media_only_item(self):
        crawler = QihuoCrawler(include_channels=(32,))
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "status": 200,
            "data": [
                {
                    "id": "20260724161515487802",
                    "time": "2026-07-24 16:15:17",
                    "channel": [60],
                    "data": {"lock": True, "content": "VIP正文"},
                },
                {
                    "id": "20260724161515487801",
                    "time": "2026-07-24 16:15:16",
                    "channel": [32],
                    "data": {"title": "只有标题"},
                },
                {
                    "id": "20260724161515487800",
                    "time": "2026-07-24 16:15:15",
                    "channel": [32],
                    "data": {
                        "title": "只有图文引用",
                        "pic": "https://flash-scdn.jin10.com/heatmap.jpg",
                    },
                },
            ],
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(crawler._session, "request", return_value=mock_resp):
            items = crawler.fetch_latest_flash()

        assert [item["id"] for item in items] == ["20260724161515487800"]

    def test_fetch_calendar_parses_response(self):
        crawler = QihuoCrawler()
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "status": 200,
            "data": [{"id": 1, "name": "测试", "publictime": "2026-07-24 00:00:00"}],
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(crawler._session, "request", return_value=mock_resp):
            items = crawler.fetch_calendar("20260724")
            assert len(items) == 1
            assert items[0]["_date"] == "20260724"

    def test_fetch_basis_flattens_groups(self):
        crawler = QihuoCrawler()
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "status": 200,
            "data": {
                "date": "2026-07-24",
                "list": [
                    {"name": "黑色系", "data": [{"id": 1, "category": "焦煤"}]},
                    {"name": "金属", "data": [{"id": 2, "category": "铜"}]},
                ],
            },
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(crawler._session, "request", return_value=mock_resp):
            items = crawler.fetch_basis("2026-07-24")
            assert len(items) == 2
            assert items[0]["_group"] == "黑色系"
            assert items[1]["_group"] == "金属"

    def test_request_injects_app_id(self):
        crawler = QihuoCrawler()
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"status": 200, "data": []}
        mock_resp.raise_for_status = MagicMock()

        with patch.object(
            crawler._session, "request", return_value=mock_resp
        ) as mock_request:
            crawler.fetch_flash_list(channel=-1)
            call_kwargs = mock_request.call_args.kwargs
            assert call_kwargs["headers"]["x-app-id"] == "KxBcVoDHStE6CUkQ"


# ---------------------------------------------------------------------------
# 集成测试（轻量，访问真实 API）
# ---------------------------------------------------------------------------
@pytest.mark.integration
class TestQihuoIntegration:
    def test_fetch_channels_integration(self):
        crawler = QihuoCrawler()
        channels = crawler.fetch_channels()
        assert len(channels) > 0
        ids = {ch["id"] for ch in channels}
        assert -1 in ids
        assert 19 in ids

    def test_fetch_flash_integration(self):
        crawler = QihuoCrawler(include_channels=(-1,))
        items = crawler.fetch_flash_list(channel=-1)
        assert len(items) > 0
        assert "id" in items[0]
        assert "time" in items[0]

    def test_fetch_calendar_integration(self):
        crawler = QihuoCrawler()
        items = crawler.fetch_calendar("20260724")
        assert isinstance(items, list)
        if items:
            assert "name" in items[0] or "title" in items[0]
