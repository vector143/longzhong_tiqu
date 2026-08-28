from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from monitor import adapter as adapter_module
from monitor import adapters as module
from monitor.adapter import MonitorStatus
from monitor.event_ingress import EventCandidate, EventIngress


class _FakeThread:
    def __init__(self, target=None, daemon=None):
        self.target = target
        self.daemon = daemon
        self._alive = False

    def start(self) -> None:
        self._alive = True

    def is_alive(self) -> bool:
        return self._alive

    def join(self, timeout=None) -> None:
        del timeout
        self._alive = False


def test_wallstreetcn_adapter_uses_runtime_project_relative_output_dir() -> None:
    adapter = module.WallStreetCNAdapter(channels=["oil-channel"])

    expected_dir = (
        Path(module.__file__).resolve().parent.parent / "output" / "report" / "cleaned"
    )
    assert Path(adapter.output_dir) == expected_dir


def test_event_aware_adapter_reports_event_channel_and_stream_stats(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    ingress = EventIngress.open(db_path, tmp_path / "output")
    adapter = module.WSJAdapter(
        output_dir=str(tmp_path / "output"),
        event_ingress=ingress,
    )
    payload = {
        "cleaned_text": "# 美元\n\n正文",
        "date": "2026-08-28",
        "institution": "WSJ Markets",
        "title": "美元",
        "period": "d",
        "category": "外汇",
        "researchers": [],
        "content_type": "资讯",
        "source_json_path": "",
        "content_digest": "digest-1",
        "publish_time": "2026-08-28 10:00:00",
        "source_url": "https://example.test/1",
        "article_id": "guid-1",
    }
    candidates = [
        EventCandidate(
            source_namespace="wsj",
            event_id="guid-1",
            source_url=payload["source_url"],
            source_channels=(channel,),
            cleaned_data=payload,
            file_prefix="WSJ_MARKETS",
        )
        for channel in ("markets", "economy")
    ]

    adapter.ingest_observations("wsj:markets", [], baseline=True)
    first = adapter.ingest_observations("wsj:markets", candidates)
    duplicate = adapter.ingest_observations("wsj:markets", candidates)
    ingress.close()

    state = adapter.get_state()
    assert first.new_events == 1
    assert duplicate.new_events == 0
    assert state.total_items == 1
    assert state.extra["channel_stats"] == {"economy": 1, "markets": 1}
    assert state.extra["stream_stats"] == {"wsj:markets": 4}


def test_wsj_adapter_baselines_then_acks_only_committable_batches(
    tmp_path: Path,
) -> None:
    class FakeCrawler:
        def __init__(self) -> None:
            self.acked = []
            self.released = []

        def ack(self, articles) -> None:
            self.acked.append(list(articles))

        def release(self, articles) -> None:
            self.released.append(list(articles))

    def article(guid: str) -> dict:
        return {
            "guid": guid,
            "article_id": guid,
            "title": f"标题{guid}",
            "content": "公开摘要",
            "description": "公开摘要",
            "date": "2026-08-28",
            "publish_time": "2026-08-28 10:00:00",
            "source_url": f"https://example.test/{guid}",
            "category": "外汇",
            "author": "",
            "feed": "RSSMarketsMain",
        }

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    ingress = EventIngress.open(db_path, tmp_path / "output")
    adapter = module.WSJAdapter(
        output_dir=str(tmp_path / "output"),
        event_ingress=ingress,
    )
    crawler = FakeCrawler()
    formatter = module.WSJFormatter()

    baseline = adapter.ingest_articles(crawler, formatter, [article("guid-1")])
    created = adapter.ingest_articles(crawler, formatter, [article("guid-2")])
    ingress.close()

    assert baseline.baseline_established is True
    assert baseline.new_events == 0
    assert created.new_events == 1
    assert len(crawler.acked) == 2
    assert crawler.released == []
    assert created.written_paths[0].name == "WSJ_MARKETS_20260828_guid-2.json"
    assert adapter.get_state().extra["stream_stats"] == {"wsj:markets": 1}


def test_qihuo_adapter_routes_full_channels_through_event_ingress(
    tmp_path: Path,
) -> None:
    class FakeCrawler:
        def __init__(self) -> None:
            self.acked = []
            self.released = []

        def ack(self, items) -> None:
            self.acked.append(list(items))

        def release(self, items) -> None:
            self.released.append(list(items))

    def item(item_id: str) -> dict:
        return {
            "id": item_id,
            "time": "2026-08-28 10:00:00",
            "channel": [31, 32],
            "data": {"content": "USDA 供需平衡表更新"},
            "important": 0,
            "media_refs": [
                {
                    "media_type": "image",
                    "public_url": "https://example.test/balance-sheet.png",
                    "remark": "公开供需图",
                }
            ],
        }

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    ingress = EventIngress.open(db_path, tmp_path / "output")
    adapter = module.QihuoAdapter(
        output_dir=str(tmp_path / "output"),
        event_ingress=ingress,
    )
    crawler = FakeCrawler()
    formatter = module.QihuoFormatter()

    baseline = adapter.ingest_flash(crawler, formatter, [item("1")])
    created = adapter.ingest_flash(crawler, formatter, [item("2")])
    ingress.close()

    assert baseline.new_events == 0
    assert created.new_events == 1
    assert created.added_media == 1
    assert crawler.released == []
    assert len(crawler.acked) == 2
    assert adapter.get_state().extra["channel_stats"] == {"31": 1, "32": 1}


def test_qihuo_incomplete_batch_is_released_without_acknowledging_watermark(
    tmp_path: Path,
) -> None:
    class FakeCrawler:
        def __init__(self) -> None:
            self.acked = []
            self.released = []

        def ack(self, items) -> None:
            self.acked.append(list(items))

        def release(self, items) -> None:
            self.released.append(list(items))

    item = {
        "id": "partial-1",
        "time": "2026-08-28 10:00:00",
        "channel": [31],
        "data": {"content": "部分频道已返回的供需平衡表"},
        "important": 0,
    }
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    ingress = EventIngress.open(db_path, tmp_path / "output")
    adapter = module.QihuoAdapter(
        output_dir=str(tmp_path / "output"),
        event_ingress=ingress,
    )
    crawler = FakeCrawler()

    adapter.ingest_flash(crawler, module.QihuoFormatter(), [])
    report = adapter.ingest_flash(
        crawler,
        module.QihuoFormatter(),
        [item],
        poll_complete=False,
    )
    ingress.close()

    assert report.committable is False
    assert crawler.acked == [[]]
    assert crawler.released == [[item]]


def test_qihuo_missing_origin_identity_is_skipped_instead_of_merged(
    tmp_path: Path,
) -> None:
    class FakeCrawler:
        def __init__(self) -> None:
            self.acked = []
            self.released = []

        def ack(self, items) -> None:
            self.acked.append(list(items))

        def release(self, items) -> None:
            self.released.append(list(items))

    item = {
        "time": "2026-08-28 10:00:00",
        "channel": [31],
        "data": {"content": "缺少原站身份的公开正文"},
        "important": 0,
    }
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    ingress = EventIngress.open(db_path, tmp_path / "output")
    adapter = module.QihuoAdapter(
        output_dir=str(tmp_path / "output"),
        event_ingress=ingress,
    )
    crawler = FakeCrawler()

    adapter.ingest_flash(crawler, module.QihuoFormatter(), [])
    report = adapter.ingest_flash(crawler, module.QihuoFormatter(), [item])
    ingress.close()

    assert report.skipped_invalid_identity == 1
    assert report.new_events == 0
    assert report.duplicates == 0
    assert list((tmp_path / "output").glob("*.json")) == []


def test_sina_adapter_uses_channel_specific_durable_baseline(tmp_path: Path) -> None:
    def article(article_id: str, cid: str) -> dict:
        return {
            "article_id": article_id,
            "url": f"https://finance.sina.com.cn/{article_id}.shtml",
            "title": f"外汇文章{article_id}",
            "content": "外汇正文",
            "publish_time": "2026-08-28 10:00:00",
            "source": "新浪财经",
            "channel_cid": cid,
        }

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    ingress = EventIngress.open(db_path, tmp_path / "output")
    adapter = module.SinaAdapter(
        output_dir=str(tmp_path / "output"),
        event_ingress=ingress,
    )
    formatter = module.SinaFormatter()

    baseline = adapter.ingest_channel(formatter, 56982, [article("1", "56982")])
    created = adapter.ingest_channel(formatter, 56982, [article("2", "56982")])
    ingress.close()

    assert baseline.baseline_established is True
    assert created.new_events == 1
    assert adapter.get_state().extra["channel_stats"] == {"56982": 1}
    assert adapter.get_state().extra["stream_stats"] == {"sina:56982": 1}


def test_sina_incomplete_detail_round_does_not_advance_seen_ids(
    tmp_path: Path,
    monkeypatch,
) -> None:
    instances = []

    class FakeCrawler:
        def __init__(self) -> None:
            self.last_fetch_complete = False
            self.seen_snapshots = []
            instances.append(self)

        def fetch_list(self, cid, max_articles, seen_ids):
            del max_articles
            self.seen_snapshots.append(set(seen_ids))
            return [
                {
                    "article_id": "partial-sina-1",
                    "title": "外汇文章",
                    "url": "https://finance.sina.com.cn/partial-sina-1.shtml",
                    "display_time": "2026-08-28 10:00:00",
                    "channel_cid": str(cid),
                }
            ]

        def fetch_channel(self, cid, max_articles, seen_ids, list_items):
            del cid, max_articles, seen_ids, list_items
            return [
                {
                    "article_id": "partial-sina-1",
                    "url": "https://finance.sina.com.cn/partial-sina-1.shtml",
                    "title": "外汇文章",
                    "content": "已经成功取得的公开正文",
                    "publish_time": "2026-08-28 10:00:00",
                    "source": "新浪财经",
                    "channel_cid": "56982",
                }
            ]

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    adapter = module.SinaAdapter(
        include_channels=(56982,),
        output_dir=str(tmp_path / "output"),
        ledger_path=str(db_path),
    )
    monkeypatch.setattr(module, "SinaCrawler", FakeCrawler)
    monkeypatch.setattr(adapter, "wait_interval", lambda *_args, **_kwargs: False)

    adapter._run()

    assert instances[0].seen_snapshots == [set()]
    assert adapter.get_state().extra["total_fetched"] == 0
    assert list((tmp_path / "output").glob("*.json")) == []


def test_sina_runtime_keeps_seen_watermarks_per_channel(
    tmp_path: Path,
    monkeypatch,
) -> None:
    channel_ids = (56982, 56995)
    seen_snapshots = []

    class FakeCrawler:
        def __init__(self) -> None:
            self.last_fetch_complete = True

        def fetch_list(self, cid, max_articles, seen_ids):
            del max_articles
            seen_snapshots.append((cid, set(seen_ids)))
            if "shared-sina-1" in seen_ids:
                return []
            return [
                {
                    "article_id": "shared-sina-1",
                    "title": "同文跨频道",
                    "url": "https://finance.sina.com.cn/shared-sina-1.shtml",
                    "display_time": "2026-08-28 10:00:00",
                    "channel_cid": str(cid),
                }
            ]

        def fetch_channel(self, cid, max_articles, seen_ids, list_items):
            del max_articles, seen_ids
            return [
                {
                    "article_id": item["article_id"],
                    "url": item["url"],
                    "title": item["title"],
                    "content": "两个频道共同指向的公开正文",
                    "publish_time": "2026-08-28 10:00:00",
                    "source": "新浪财经",
                    "channel_cid": str(cid),
                }
                for item in list_items
            ]

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    with EventIngress.open(db_path, tmp_path / "output") as ingress:
        for cid in channel_ids:
            ingress.accept(f"sina:{cid}", [], baseline=True)

    adapter = module.SinaAdapter(
        include_channels=channel_ids,
        output_dir=str(tmp_path / "output"),
        ledger_path=str(db_path),
    )
    monkeypatch.setattr(module, "SinaCrawler", FakeCrawler)
    monkeypatch.setattr(adapter, "wait_interval", lambda *_args, **_kwargs: False)

    adapter._run()

    assert seen_snapshots == [(56982, set()), (56995, set())]
    assert adapter.get_state().total_items == 1
    assert adapter.get_state().extra["channel_stats"] == {
        "56982": 1,
        "56995": 1,
    }
    assert len(list((tmp_path / "output").glob("SINA_*.json"))) == 1


def test_wscn_adapter_persists_all_origin_channels_from_one_observation(
    tmp_path: Path,
) -> None:
    def item(item_id: int) -> dict:
        return {
            "id": item_id,
            "title": "美元走弱",
            "content_text": "外汇市场正文",
            "display_time_str": "2026-08-28 10:00:00",
            "source_url": f"https://wallstreetcn.com/live/{item_id}",
            "channels": ["global-channel", "forex-channel"],
            "score": 1,
        }

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    ingress = EventIngress.open(db_path, tmp_path / "output")
    adapter = module.WallStreetCNAdapter(
        channels=["global-channel", "forex-channel"],
        output_dir=str(tmp_path / "output"),
        event_ingress=ingress,
    )

    adapter.ingest_items("global-channel", [item(1)])
    created = adapter.ingest_items("global-channel", [item(2)])
    ingress.close()

    assert created.new_events == 1
    assert adapter.get_state().extra["channel_stats"] == {
        "forex-channel": 1,
        "global-channel": 1,
    }


def test_wsj_feeds_share_identity_without_feed_only_content_revision(
    tmp_path: Path,
) -> None:
    class FakeCrawler:
        def ack(self, articles) -> None:
            return None

        def release(self, articles) -> None:
            return None

    article = {
        "guid": "shared-guid",
        "article_id": "shared-guid",
        "title": "Fed policy update",
        "content": "Shared public summary",
        "description": "Shared public summary",
        "date": "2026-08-28",
        "publish_time": "2026-08-28 10:00:00",
        "source_url": "https://www.wsj.com/economy/shared",
        "category": "宏观经济",
        "author": "",
    }
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    ingress = EventIngress.open(db_path, tmp_path / "output")
    markets = module.WSJAdapter(
        event_ingress=ingress, output_dir=str(tmp_path / "output")
    )
    economy = module.WSJEconomyAdapter(
        event_ingress=ingress,
        output_dir=str(tmp_path / "output"),
    )
    crawler = FakeCrawler()

    markets.ingest_articles(crawler, module.WSJFormatter(), [])
    economy.ingest_articles(crawler, module.WSJEconomyFormatter(), [])
    first = markets.ingest_articles(
        crawler,
        module.WSJFormatter(),
        [{**article, "feed": "RSSMarketsMain"}],
    )
    routed = economy.ingest_articles(
        crawler,
        module.WSJEconomyFormatter(),
        [{**article, "feed": "socialeconomyfeed"}],
    )
    ingress.close()

    assert first.new_events == 1
    assert routed.new_events == 0
    assert routed.revisions == 0
    assert routed.added_channels == 1
    assert routed.written_paths == ()


def test_oilprice_feeds_share_identity_without_feed_only_content_revision(
    tmp_path: Path,
) -> None:
    class FakeCrawler:
        def ack(self, articles) -> None:
            return None

        def release(self, articles) -> None:
            return None

    article = {
        "guid": "shared-oil-guid",
        "article_id": "shared-oil-guid",
        "title": "Oil supply update",
        "content": "Shared public summary",
        "description": "Shared public summary",
        "date": "2026-08-28",
        "publish_time": "2026-08-28 10:00:00",
        "source_url": "https://oilprice.com/shared-oil-guid.html",
        "category": "能源化工",
        "author": "",
    }
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    ingress = EventIngress.open(db_path, tmp_path / "output")
    main = module.OilPriceAdapter(
        event_ingress=ingress,
        output_dir=str(tmp_path / "output"),
    )
    energy = module.OilPriceEnergyAdapter(
        event_ingress=ingress,
        output_dir=str(tmp_path / "output"),
    )
    crawler = FakeCrawler()

    main.ingest_articles(crawler, module.OilPriceFormatter(), [])
    energy.ingest_articles(crawler, module.OilPriceEnergyFormatter(), [])
    first = main.ingest_articles(
        crawler,
        module.OilPriceFormatter(),
        [{**article, "feed": "main"}],
    )
    routed = energy.ingest_articles(
        crawler,
        module.OilPriceEnergyFormatter(),
        [{**article, "feed": "energy"}],
    )
    ingress.close()

    assert first.new_events == 1
    assert routed.new_events == 0
    assert routed.revisions == 0
    assert routed.added_channels == 1
    assert routed.written_paths == ()


def test_fx678_incomplete_batch_is_released_without_advancing_seen(
    tmp_path: Path,
) -> None:
    class FakeCrawler:
        seen_count = 0

        def __init__(self) -> None:
            self.acked = []
            self.released = []

        def ack(self, articles) -> None:
            self.acked.append(list(articles))

        def release(self, articles) -> None:
            self.released.append(list(articles))

    article = {
        "article_id": "fx-partial-1",
        "title": "美元指数窄幅震荡",
        "content": "市场等待央行讲话。",
        "summary": "",
        "date": "2026-08-28",
        "publish_time": "2026-08-28 10:00:00",
        "source_url": "https://futures.fx678.com/kx/fx-partial-1.html",
        "category": "外汇",
    }
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    ingress = EventIngress.open(db_path, tmp_path / "output")
    adapter = module.Fx678Adapter(
        output_dir=str(tmp_path / "output"),
        event_ingress=ingress,
    )
    crawler = FakeCrawler()

    adapter.ingest_articles(crawler, module.Fx678Formatter(), [])
    report = adapter.ingest_articles(
        crawler,
        module.Fx678Formatter(),
        [article],
        poll_complete=False,
    )
    ingress.close()

    assert report.committable is False
    assert crawler.acked == [[]]
    assert crawler.released == [[article]]


def test_scoped_reconcile_failure_marks_only_the_affected_adapter_unhealthy(
    tmp_path: Path,
) -> None:
    class FailingWriter:
        def write(self, path: Path, payload: dict) -> None:
            raise OSError("disk unavailable")

    payload = {
        "cleaned_text": "# 美元\n\n公开摘要",
        "date": "2026-08-28",
        "institution": "WSJ",
        "title": "美元",
        "period": "d",
        "category": "外汇",
        "researchers": [],
        "content_type": "资讯",
        "source_json_path": "",
        "content_digest": "digest-broken",
        "publish_time": "2026-08-28 10:00:00",
        "source_url": "https://example.test/broken",
        "article_id": "broken-guid",
    }
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    output = tmp_path / "output"
    EventIngress.bootstrap(db_path, history)
    with EventIngress.open(db_path, output, writer=FailingWriter()) as ingress:
        ingress.accept("wsj:markets", [], baseline=True)
        failed = ingress.accept(
            "wsj:markets",
            [
                EventCandidate.from_source(
                    "wsj",
                    payload,
                    stable_id="broken-guid",
                    source_url=payload["source_url"],
                    file_prefix="WSJ_MARKETS",
                )
            ],
        )
    failed.pending_paths[0].unlink()

    ingress = EventIngress.open(db_path, output)
    affected = module.WSJAdapter(event_ingress=ingress, output_dir=str(output))
    unaffected = module.OilPriceAdapter(
        event_ingress=ingress,
        output_dir=str(output),
    )

    bad_report = affected.reconcile_pending("wsj", "wsj:markets")
    good_report = unaffected.reconcile_pending("oilprice", "oilprice:main")
    crawler = type(
        "Crawler",
        (),
        {
            "ack": lambda self, articles: None,
            "release": lambda self, articles: None,
        },
    )()
    unaffected.ingest_articles(crawler, module.OilPriceFormatter(), [])
    oil_report = unaffected.ingest_articles(
        crawler,
        module.OilPriceFormatter(),
        [
            {
                "guid": "healthy-oil-guid",
                "article_id": "healthy-oil-guid",
                "title": "Oil market update",
                "content": "Public summary",
                "description": "Public summary",
                "date": "2026-08-28",
                "publish_time": "2026-08-28 11:00:00",
                "source_url": "https://oilprice.com/healthy-oil-guid.html",
                "category": "能源化工",
                "author": "",
                "feed": "main",
            }
        ],
    )
    ingress.close()

    assert bad_report.committable is False
    assert affected.get_state().status == MonitorStatus.ERROR
    assert affected.get_state().extra["ledger_healthy"] is False
    assert good_report.committable is True
    assert oil_report.committable is True
    assert oil_report.pending_materializations == 0
    assert unaffected.get_state().status == MonitorStatus.IDLE
    assert unaffected.get_state().extra["ledger_healthy"] is True


def test_adapter_reconciles_its_source_before_the_first_rss_fetch(
    tmp_path: Path,
    monkeypatch,
) -> None:
    class FailingWriter:
        def write(self, path: Path, payload: dict) -> None:
            raise OSError("disk unavailable")

    payload = {
        "cleaned_text": "# 美元\n\n公开摘要",
        "date": "2026-08-28",
        "institution": "WSJ",
        "title": "美元",
        "period": "d",
        "category": "外汇",
        "researchers": [],
        "content_type": "资讯",
        "source_json_path": "",
        "content_digest": "digest-pending",
        "publish_time": "2026-08-28 10:00:00",
        "source_url": "https://example.test/pending",
        "article_id": "pending-guid",
    }
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    output = tmp_path / "output"
    EventIngress.bootstrap(db_path, history)
    with EventIngress.open(db_path, output, writer=FailingWriter()) as ingress:
        ingress.accept("wsj:markets", [], baseline=True)
        ingress.accept(
            "wsj:markets",
            [
                EventCandidate.from_source(
                    "wsj",
                    payload,
                    stable_id="pending-guid",
                    source_url=payload["source_url"],
                    source_channels=("RSSMarketsMain",),
                    file_prefix="WSJ_MARKETS",
                )
            ],
        )

    class ProbeCrawler:
        def fetch_latest(self):
            recovered = output / "WSJ_MARKETS_20260828_pending-guid.json"
            if not recovered.exists():
                raise AssertionError("pending 事件未在首次抓取前协调")
            raise KeyboardInterrupt

    adapter = module.WSJAdapter(
        output_dir=str(output),
        ledger_path=str(db_path),
    )
    monkeypatch.setattr(adapter, "_build_crawler", lambda: ProbeCrawler())
    monkeypatch.setattr(adapter, "wait_interval", lambda *_args, **_kwargs: False)

    with pytest.raises(KeyboardInterrupt):
        adapter._run()

    state = adapter.get_state()
    assert state.total_items == 1
    assert state.extra["stream_stats"] == {}
    assert state.extra["ledger_healthy"] is True
    assert adapter._event_ingress is None


def test_wallstreetcn_adapter_exposes_detail_metadata() -> None:
    adapter = module.WallStreetCNAdapter(
        channels=["oil-channel", "gold-channel"],
        important_only=True,
    )

    state = adapter.get_state()
    assert state.extra["important_only"] is True
    assert state.extra["output_dir"] == adapter.output_dir
    assert state.extra["channel_stats"] == {}


def test_wallstreetcn_adapter_records_standard_runtime_state_for_channel_poll() -> None:
    adapter = module.WallStreetCNAdapter(
        channels=["oil-channel", "gold-channel"],
        interval=30,
    )
    started_at = datetime(2026, 3, 15, 9, 30, 0)
    finished_at = datetime(2026, 3, 15, 9, 30, 2)
    next_run_at = datetime(2026, 3, 15, 9, 30, 32)

    adapter._record_channel_poll_result(
        channel="oil-channel",
        started_at=started_at,
        finished_at=finished_at,
        new_count=2,
        next_run_at=next_run_at,
    )

    state = adapter.get_state()
    assert state.last_run == finished_at
    assert state.extra["last_success_at"] == finished_at
    assert state.extra["last_poll_started_at"] == started_at
    assert state.extra["last_poll_finished_at"] == finished_at
    assert state.extra["last_round_duration_seconds"] == 2.0
    assert state.extra["last_round_new"] == 2
    assert state.extra["next_run_at"] == next_run_at
    assert state.extra["channel_statuses"]["oil-channel"] == "running"
    assert state.extra["failed_channels"] == []


def test_wallstreetcn_adapter_run_now_broadcasts_to_all_channels() -> None:
    adapter = module.WallStreetCNAdapter(
        channels=["oil-channel", "gold-channel"],
        interval=30,
    )

    assert adapter._consume_run_now_broadcast(0) is None

    adapter.run_now()

    assert adapter._consume_run_now_broadcast(0) == 1
    assert adapter._consume_run_now_broadcast(0) == 1
    assert adapter._consume_run_now_broadcast(1) is None


def test_wallstreetcn_adapter_on_new_items_updates_state_under_lock() -> None:
    class _CountingLock:
        def __init__(self) -> None:
            self.enter_count = 0

        def __enter__(self):
            self.enter_count += 1
            return self

        def __exit__(self, exc_type, exc, tb):
            del exc_type, exc, tb
            return False

    adapter = module.WallStreetCNAdapter(
        channels=["oil-channel", "gold-channel"],
        interval=30,
    )
    counting_lock = _CountingLock()
    adapter._state_lock = counting_lock

    adapter._on_new_items(
        "oil-channel",
        [
            {"title": "快讯A", "display_time_str": "2026-03-16 10:00:00"},
            {"title": "快讯B", "display_time_str": "2026-03-16 10:01:00"},
        ],
    )

    assert counting_lock.enter_count >= 1
    state = adapter.get_state()
    assert state.total_items == 2
    assert state.extra["channel_stats"]["oil-channel"] == 2


def test_wallstreetcn_adapter_tracks_runtime_lifecycle_on_start_and_stop(
    monkeypatch,
) -> None:
    adapter = module.WallStreetCNAdapter(
        channels=["oil-channel", "gold-channel"],
        interval=30,
    )

    monkeypatch.setattr(adapter_module, "Thread", _FakeThread)

    adapter.start()
    running_state = adapter.get_state()

    assert running_state.extra["runtime_mode"] == "multi-thread"
    assert running_state.extra["runtime_status"] == "starting"
    assert running_state.extra["runtime_worker_count"] == 2
    assert running_state.extra["runtime_active_workers"] == 2
    assert running_state.extra["runtime_restarts"] == 0
    assert running_state.extra["runtime_controller_ready"] is True

    adapter.stop()
    stopped_state = adapter.get_state()

    assert stopped_state.status == MonitorStatus.STOPPED
    assert stopped_state.extra["runtime_status"] == "stopped"
    assert stopped_state.extra["runtime_active_workers"] == 0
    assert stopped_state.extra["runtime_last_stopped_at"] is not None


def test_investing_adapter_marks_interval_unit_as_seconds() -> None:
    adapter = module.InvestingAdapter(channels=["economy"], interval=30)

    assert adapter.get_state().extra["interval_unit"] == "seconds"


def test_investing_adapter_passes_workers_and_rate_limit_to_monitor_constructor(
    monkeypatch,
) -> None:
    captured = {}

    class _DummyInvestingMonitor:
        def __init__(
            self,
            output_dir=None,
            proxy=None,
            max_workers=5,
            rate_limit=1.0,
        ) -> None:
            captured.update(
                {
                    "output_dir": output_dir,
                    "proxy": proxy,
                    "max_workers": max_workers,
                    "rate_limit": rate_limit,
                }
            )

    monkeypatch.setattr(module, "InvestingMonitor", _DummyInvestingMonitor)
    adapter = module.InvestingAdapter(
        channels=["economy"],
        interval=30,
        proxy="http://127.0.0.1:7897",
        delay=1.5,
        max_pages=5,
        workers=2,
    )

    assert captured["proxy"] == "http://127.0.0.1:7897"
    assert captured["max_workers"] == 2
    assert captured["rate_limit"] == 1.5
    assert adapter.get_state().extra["workers"] == 2


def test_investing_adapter_uses_configurable_delay_and_max_pages(monkeypatch) -> None:
    captured = {}
    adapter = module.InvestingAdapter(
        channels=["economy"],
        interval=30,
        delay=1.5,
        max_pages=5,
    )

    monkeypatch.setattr(
        adapter,
        "wait_interval",
        lambda _seconds, poll_interval=0.2: False,
    )
    monkeypatch.setattr(
        adapter._monitor,
        "crawl_incremental",
        lambda channels, delay, max_pages: captured.update(
            {
                "channels": channels,
                "delay": delay,
                "max_pages": max_pages,
            }
        )
        or {"economy": 2},
    )

    adapter._run()

    assert captured == {
        "channels": ["economy"],
        "delay": 1.5,
        "max_pages": 5,
    }
    state = adapter.get_state()
    assert state.extra["delay"] == 1.5
    assert state.extra["max_pages"] == 5


def test_investing_adapter_tracks_standard_runtime_state_on_success(
    monkeypatch,
) -> None:
    started_at = datetime(2026, 3, 15, 9, 30, 0)
    finished_at = datetime(2026, 3, 15, 9, 30, 2)

    class _FakeDatetime:
        values = [started_at, finished_at]

        @classmethod
        def now(cls):
            if cls.values:
                return cls.values.pop(0)
            return finished_at

    adapter = module.InvestingAdapter(
        channels=["commodities", "economy"],
        interval=30,
        delay=1.5,
        max_pages=5,
    )

    monkeypatch.setattr(module, "datetime", _FakeDatetime)
    monkeypatch.setattr(
        adapter,
        "wait_interval",
        lambda _seconds, poll_interval=0.2: False,
    )
    monkeypatch.setattr(
        adapter._monitor,
        "crawl_incremental",
        lambda channels, delay, max_pages: {
            "commodities": 2,
            "economy": 0,
        },
    )

    adapter._run()

    state = adapter.get_state()
    assert state.last_run == finished_at
    assert state.extra["last_poll_started_at"] == started_at
    assert state.extra["last_poll_finished_at"] == finished_at
    assert state.extra["last_success_at"] == finished_at
    assert state.extra["last_round_duration_seconds"] == 2.0
    assert state.extra["last_round_new"] == 2
    assert state.extra["next_run_at"] == finished_at + timedelta(seconds=30)
    assert state.extra["channel_stats"] == {"commodities": 2, "economy": 0}
    assert state.extra["active_channels"] == ["commodities"]
    assert state.extra["consecutive_failures"] == 0
    assert state.extra["backoff_seconds"] == 0


def test_investing_adapter_uses_adaptive_interval_when_idle(monkeypatch) -> None:
    started_at = datetime(2026, 3, 16, 9, 30, 0)
    finished_at = datetime(2026, 3, 16, 9, 30, 2)
    wait_calls = []

    class _FakeDatetime:
        values = [started_at, finished_at]

        @classmethod
        def now(cls):
            if cls.values:
                return cls.values.pop(0)
            return finished_at

    adapter = module.InvestingAdapter(
        channels=["economy"],
        interval=30,
        delay=1.5,
        max_pages=5,
        adaptive_interval=True,
        max_interval=120,
    )

    monkeypatch.setattr(module, "datetime", _FakeDatetime)
    monkeypatch.setattr(
        adapter,
        "wait_interval",
        lambda seconds, poll_interval=0.2: wait_calls.append(seconds) or False,
    )
    monkeypatch.setattr(
        adapter._monitor,
        "crawl_incremental",
        lambda channels, delay, max_pages: {"economy": 0},
    )

    adapter._run()

    state = adapter.get_state()
    assert wait_calls == [60]
    assert state.extra["adaptive_interval"] is True
    assert state.extra["adaptive_idle_rounds"] == 1
    assert state.extra["adaptive_next_interval"] == 60
    assert state.extra["next_run_at"] == finished_at + timedelta(seconds=60)


def test_investing_adapter_resets_adaptive_interval_after_new_items(
    monkeypatch,
) -> None:
    first_started_at = datetime(2026, 3, 16, 9, 30, 0)
    first_finished_at = datetime(2026, 3, 16, 9, 30, 2)
    second_started_at = datetime(2026, 3, 16, 9, 31, 2)
    second_finished_at = datetime(2026, 3, 16, 9, 31, 4)
    wait_calls = []
    wait_results = iter([True, False])
    stats_results = iter([{"economy": 0}, {"economy": 2}])

    class _FakeDatetime:
        values = [
            first_started_at,
            first_finished_at,
            second_started_at,
            second_finished_at,
        ]

        @classmethod
        def now(cls):
            if cls.values:
                return cls.values.pop(0)
            return second_finished_at

    adapter = module.InvestingAdapter(
        channels=["economy"],
        interval=30,
        delay=1.5,
        max_pages=5,
        adaptive_interval=True,
        max_interval=120,
    )

    monkeypatch.setattr(module, "datetime", _FakeDatetime)
    monkeypatch.setattr(
        adapter,
        "wait_interval",
        lambda seconds, poll_interval=0.2: wait_calls.append(seconds)
        or next(wait_results),
    )
    monkeypatch.setattr(
        adapter._monitor,
        "crawl_incremental",
        lambda channels, delay, max_pages: next(stats_results),
    )

    adapter._run()

    state = adapter.get_state()
    assert wait_calls == [60, 30]
    assert state.extra["adaptive_idle_rounds"] == 0
    assert state.extra["adaptive_next_interval"] == 30
    assert state.extra["next_run_at"] == second_finished_at + timedelta(seconds=30)


def test_investing_adapter_tracks_backoff_state_on_failure(monkeypatch) -> None:
    failed_at = datetime(2026, 3, 15, 9, 30, 5)

    class _FakeDatetime:
        values = [failed_at, failed_at]

        @classmethod
        def now(cls):
            if cls.values:
                return cls.values.pop(0)
            return failed_at

    adapter = module.InvestingAdapter(
        channels=["economy"],
        interval=30,
        delay=1.5,
        max_pages=5,
    )

    monkeypatch.setattr(module, "datetime", _FakeDatetime)
    monkeypatch.setattr(
        adapter,
        "wait_interval",
        lambda _seconds, poll_interval=0.2: False,
    )

    def _raise_error(channels, delay, max_pages):
        del channels, delay, max_pages
        raise RuntimeError("boom")

    monkeypatch.setattr(adapter._monitor, "crawl_incremental", _raise_error)

    adapter._run()

    state = adapter.get_state()
    assert state.status == MonitorStatus.ERROR
    assert state.last_error == "Investing: boom"
    assert state.extra["last_poll_started_at"] == failed_at
    assert state.extra["last_poll_finished_at"] == failed_at
    assert state.extra["next_run_at"] == failed_at + timedelta(seconds=10)
    assert state.extra["consecutive_failures"] == 1
    assert state.extra["backoff_seconds"] == 10


def test_investing_adapter_restart_resets_runtime_and_failure_state(
    monkeypatch,
) -> None:
    adapter = module.InvestingAdapter(
        channels=["economy"],
        interval=30,
        delay=1.5,
        max_pages=5,
    )

    adapter._state.status = MonitorStatus.ERROR
    adapter._state.last_error = "Investing: boom"
    adapter._state.extra["next_run_at"] = datetime(2026, 3, 15, 9, 40, 0)
    adapter._state.extra["consecutive_failures"] = 3
    adapter._state.extra["backoff_seconds"] = 10
    adapter._state.extra["channel_stats"] = {"economy": 2}
    adapter._state.extra["recent_items"] = [{"time": "09:39:00", "title": "旧数据"}]

    monkeypatch.setattr(adapter_module, "Thread", _FakeThread)

    adapter.start()
    first_start = adapter.get_state()
    assert first_start.extra["runtime_mode"] == "single-loop"
    assert first_start.extra["runtime_status"] == "starting"
    assert first_start.extra["runtime_restarts"] == 0
    assert first_start.last_error is None
    assert first_start.extra["next_run_at"] is None
    assert first_start.extra["consecutive_failures"] == 0
    assert first_start.extra["backoff_seconds"] == 0
    assert first_start.extra["channel_stats"] == {}
    assert first_start.extra["recent_items"] == []

    adapter.stop()
    adapter.start()
    second_start = adapter.get_state()

    assert second_start.extra["runtime_restarts"] == 1
    assert second_start.extra["runtime_active_workers"] == 1


def test_longzhong_adapter_marks_interval_unit_as_minutes() -> None:
    adapter = module.LongZhongAdapter(keywords=["原油"], interval=30)

    assert adapter.get_state().extra["interval_unit"] == "minutes"


def test_longzhong_adapter_passes_cleaned_output_to_embedded_runtime(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from monitor import runner

    captured = {}
    runtime = type("Runtime", (), {"controller": None, "state": None})()

    def fake_build_monitor_runtime(**kwargs):
        captured.update(kwargs)
        return runtime

    monkeypatch.setattr(runner, "build_monitor_runtime", fake_build_monitor_runtime)
    monkeypatch.setattr(runner, "start_monitor_runtime", lambda _runtime: None)
    monkeypatch.setattr(runner, "stop_monitor_runtime", lambda *args, **kwargs: None)

    output_dir = tmp_path / "cleaned"
    adapter = module.LongZhongAdapter(
        keywords=["原油"],
        interval=30,
        output_dir=str(output_dir),
    )
    monkeypatch.setattr(adapter, "should_stop", lambda: True)

    adapter._run()

    assert captured["cleaned_output_dir"] == str(output_dir)
    assert adapter.get_state().extra["output_dir"] == str(output_dir)


def test_longzhong_adapter_delegates_control_to_embedded_runtime() -> None:
    class _DummyController:
        def __init__(self) -> None:
            self.pause_calls = 0
            self.resume_calls = 0
            self.run_now_calls = 0
            self.is_paused = False
            self.is_running = True

        def pause(self) -> None:
            self.pause_calls += 1
            self.is_paused = True

        def resume(self) -> None:
            self.resume_calls += 1
            self.is_paused = False

        def run_now(self) -> None:
            self.run_now_calls += 1

    controller = _DummyController()
    adapter = module.LongZhongAdapter(keywords=["原油"], interval=30)
    adapter._runtime = type("Runtime", (), {"controller": controller})()

    adapter.pause()
    adapter.resume()
    adapter.run_now()

    assert controller.pause_calls == 1
    assert controller.resume_calls == 1
    assert controller.run_now_calls == 1


def test_longzhong_adapter_maps_embedded_runtime_snapshot_to_unified_state() -> None:
    snapshot = {
        "status": "running",
        "last_error": None,
        "next_poll_time": datetime(2026, 3, 15, 9, 45, 0),
        "today_total": 7,
        "today_success": 5,
        "today_failed": 1,
        "today_skipped": 1,
        "total_polls": 3,
        "uptime_seconds": 120.0,
        "recent_articles": [
            type(
                "Article",
                (),
                {
                    "keyword": "原油",
                    "title": "测试文章",
                    "crawl_time": datetime(2026, 3, 15, 9, 31, 0),
                    "publish_time": "2026-03-15 09:30:00",
                },
            )()
        ],
        "poll_history": [
            type(
                "Poll",
                (),
                {
                    "keyword": "原油",
                    "poll_time": datetime(2026, 3, 15, 9, 32, 0),
                    "new_count": 4,
                    "success_count": 4,
                    "failed_count": 0,
                    "skipped_count": 1,
                    "elapsed_seconds": 2.5,
                },
            )()
        ],
    }

    class _DummyState:
        def get_snapshot(self):
            return snapshot

    adapter = module.LongZhongAdapter(keywords=["原油"], interval=30)
    adapter._runtime = type(
        "Runtime", (), {"state": _DummyState(), "controller": None}
    )()

    state = adapter.get_state()

    assert state.status == MonitorStatus.RUNNING
    assert state.items_count == 4
    assert state.total_items == 5
    assert state.last_run == datetime(2026, 3, 15, 9, 32, 0)
    assert state.extra["recent_items"][0]["title"] == "测试文章"
