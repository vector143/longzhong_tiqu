from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import unified_monitor as module
from monitor.event_ingress import EventCandidate


def test_phase_one_defaults_include_exact_channels_feeds_and_ledger(
    monkeypatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["unified_monitor.py"])

    args = module.parse_args()

    assert args.wsj_channels == [
        "global-channel",
        "commodity-channel",
        "oil-channel",
        "gold-channel",
        "goldc-channel",
        "forex-channel",
        "bond-channel",
    ]
    assert args.qihuo_channels == [
        -1,
        19,
        20,
        21,
        22,
        23,
        24,
        25,
        27,
        28,
        29,
        30,
        31,
        32,
    ]
    assert 56982 in args.sina_channels
    assert args.fx678_interval == 60
    assert args.wsj_economy_interval == 300
    assert args.oilprice_energy_interval == 300
    assert args.ledger.endswith("output/report/events.sqlite3")


def test_bootstrap_subcommand_only_reads_history_and_does_not_start_manager(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    historical = history / "legacy.json"
    historical.write_text(
        json.dumps(
            {
                "institution": "华尔街见闻",
                "article_id": "1",
                "source_url": "https://wallstreetcn.com/live/1",
                "tables": [{"legacy": True}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    original_bytes = historical.read_bytes()
    ledger = tmp_path / "events.sqlite3"

    monkeypatch.setattr(
        module,
        "MonitorManager",
        lambda: (_ for _ in ()).throw(AssertionError("must not start manager")),
    )

    result = module.main(
        [
            "bootstrap",
            "--ledger",
            str(ledger),
            "--cleaned-root",
            str(history),
        ]
    )

    assert result == 0
    assert ledger.exists()
    assert historical.read_bytes() == original_bytes
    assert "播种 1" in capsys.readouterr().out


def test_bootstrap_command_uses_explicit_phase_one_source_mapping(
    tmp_path: Path,
) -> None:
    cases = [
        ("华尔街见闻", "https://wallstreetcn.com/live/1", "wallstreetcn"),
        ("WSJ Markets", "https://www.wsj.com/articles/1", "wsj"),
        ("WSJ Economy", "https://www.wsj.com/articles/2", "wsj"),
        ("金十期货", "https://qihuo.jin10.com/flashDetail.html?id=1", "jin10_qihuo"),
        ("新浪财经", "https://finance.sina.com.cn/doc-1.shtml", "sina"),
        ("OilPrice.com", "https://oilprice.com/article-1", "oilprice"),
        ("OilPrice.com Energy", "https://oilprice.com/article-2", "oilprice"),
        ("汇通网", "https://futures.fx678.com/kx/1.html", "fx678-futures"),
        ("汇通网", "https://news.fx678.com/article/2.shtml", "fx678-news"),
    ]

    for index, (institution, source_url, namespace) in enumerate(cases):
        case_root = tmp_path / str(index)
        history = case_root / "history"
        history.mkdir(parents=True)
        event_id = f"event-{index}"
        payload = {
            "cleaned_text": f"# 事件 {index}\n\n公开正文",
            "date": "2026-08-28",
            "institution": institution,
            "title": f"事件 {index}",
            "period": "d",
            "category": "外汇",
            "researchers": [],
            "content_type": "资讯",
            "source_json_path": "",
            "content_digest": f"digest-{index}",
            "publish_time": "2026-08-28 10:00:00",
            "source_url": source_url,
            "article_id": event_id,
        }
        (history / f"legacy-{index}.json").write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )
        ledger = case_root / "events.sqlite3"

        assert (
            module.main(
                [
                    "bootstrap",
                    "--ledger",
                    str(ledger),
                    "--cleaned-root",
                    str(history),
                ]
            )
            == 0
        )
        with module.EventIngress.open(ledger, case_root / "output") as ingress:
            ingress.accept("probe", [], baseline=True)
            report = ingress.accept(
                "probe",
                [
                    EventCandidate(
                        source_namespace=namespace,
                        event_id=event_id,
                        source_url=source_url,
                        cleaned_data=payload,
                    )
                ],
            )

        assert report.new_events == 0
        assert report.written_paths == ()


def test_main_registers_independent_phase_one_feeds_and_passes_fx_pages(
    monkeypatch,
    tmp_path: Path,
) -> None:
    registered = []

    class DummyManager:
        def register(self, adapter):
            registered.append(adapter)

        def start_all(self):
            return None

        def stop_all(self, timeout: float = 10.0):
            return None

    class DummyUI:
        def __init__(self, manager, refresh_rate: float = 0.2):
            self.manager = manager

        def run(self):
            return None

    def adapter_class(name):
        class DummyAdapter:
            def __init__(self, **kwargs):
                self.name = name
                self.kwargs = kwargs

        return DummyAdapter

    monkeypatch.setattr(module, "MonitorManager", DummyManager)
    monkeypatch.setattr(module, "UnifiedMonitorUI", DummyUI)
    monkeypatch.setattr(
        module, "OilPriceEnergyAdapter", adapter_class("OilPrice Energy")
    )
    monkeypatch.setattr(module, "WSJEconomyAdapter", adapter_class("WSJ Economy"))
    monkeypatch.setattr(module, "Fx678Adapter", adapter_class("汇通网"))
    monkeypatch.setattr(module, "Fx678ForexAdapter", adapter_class("汇通网外汇"))
    monkeypatch.setattr(module.signal, "signal", lambda *args, **kwargs: None)
    ledger = tmp_path / "events.sqlite3"

    result = module.main(
        [
            "--disable-wsj",
            "--disable-inv",
            "--disable-jin10",
            "--disable-qihuo",
            "--disable-qhrb",
            "--disable-sina",
            "--disable-oilprice",
            "--disable-wsj-markets",
            "--fx678-pages",
            "4",
            "--ledger",
            str(ledger),
        ]
    )

    assert result == 0
    by_name = {adapter.name: adapter for adapter in registered}
    assert set(by_name) == {
        "OilPrice Energy",
        "WSJ Economy",
        "汇通网",
        "汇通网外汇",
    }
    assert by_name["汇通网"].kwargs["pages"] == 4
    assert by_name["汇通网外汇"].kwargs["pages"] == 4
    assert all(adapter.kwargs["ledger_path"] == str(ledger) for adapter in registered)


def test_main_passes_investing_runtime_args_from_unified_entry(monkeypatch) -> None:
    captured = {}

    class _DummyManager:
        def __init__(self):
            self.adapters = []

        def register(self, adapter):
            self.adapters.append(adapter)

        def start_all(self):
            return None

        def stop_all(self, timeout: float = 10.0):
            return None

    class _DummyInvestingAdapter:
        name = "Investing.com"

        def __init__(self, **kwargs):
            captured.update(kwargs)

    class _DummyQihuoAdapter:
        name = "金十期货"

        def __init__(self, **kwargs):
            pass

    class _DummyUI:
        def __init__(self, manager, refresh_rate: float = 0.2):
            self.manager = manager
            self.refresh_rate = refresh_rate

        def run(self):
            return None

    monkeypatch.setattr(module, "MonitorManager", _DummyManager)
    monkeypatch.setattr(module, "InvestingAdapter", _DummyInvestingAdapter)
    monkeypatch.setattr(module, "QihuoAdapter", _DummyQihuoAdapter)
    monkeypatch.setattr(module, "UnifiedMonitorUI", _DummyUI)
    monkeypatch.setattr(module.signal, "signal", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "unified_monitor.py",
            "--disable-lz",
            "--disable-wsj",
            "--inv-delay",
            "1.5",
            "--inv-max-pages",
            "5",
            "--inv-workers",
            "2",
            "--inv-adaptive",
            "--inv-max-interval",
            "180",
            "--disable-sina",
            "--disable-oilprice",
            "--disable-wsj-markets",
        ],
    )

    assert module.main() == 0
    assert captured["delay"] == 1.5
    assert captured["max_pages"] == 5
    assert captured["workers"] == 2
    assert captured["adaptive_interval"] is True
    assert captured["max_interval"] == 180


def test_unified_entry_defaults_to_current_command_without_lz_or_ppi100(
    monkeypatch,
) -> None:
    registered = []

    class _DummyManager:
        def __init__(self):
            self.adapters = []

        def register(self, adapter):
            self.adapters.append(adapter)
            registered.append(adapter)

        def start_all(self):
            return None

        def stop_all(self, timeout: float = 10.0):
            return None

    class _DummyAdapter:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _DummyLongZhongAdapter(_DummyAdapter):
        name = "隆众资讯"

    class _DummyWallStreetCNAdapter(_DummyAdapter):
        name = "华尔街见闻"

    class _DummyInvestingAdapter(_DummyAdapter):
        name = "Investing.com"

    class _DummyJin10Adapter(_DummyAdapter):
        name = "金十数据"

    class _DummyPPI100Adapter(_DummyAdapter):
        name = "生意社"

    class _DummyQHRBAdapter(_DummyAdapter):
        name = "期货日报"

    class _DummyQihuoAdapter(_DummyAdapter):
        name = "金十期货"

    class _DummyUI:
        def __init__(self, manager, refresh_rate: float = 0.2):
            self.manager = manager
            self.refresh_rate = refresh_rate

        def run(self):
            return None

    monkeypatch.setattr(module, "MonitorManager", _DummyManager)
    monkeypatch.setattr(module, "LongZhongAdapter", _DummyLongZhongAdapter)
    monkeypatch.setattr(module, "WallStreetCNAdapter", _DummyWallStreetCNAdapter)
    monkeypatch.setattr(module, "InvestingAdapter", _DummyInvestingAdapter)
    monkeypatch.setattr(module, "Jin10Adapter", _DummyJin10Adapter)
    monkeypatch.setattr(module, "PPI100Adapter", _DummyPPI100Adapter)
    monkeypatch.setattr(module, "QHRBAdapter", _DummyQHRBAdapter)
    monkeypatch.setattr(module, "QihuoAdapter", _DummyQihuoAdapter)
    monkeypatch.setattr(module, "UnifiedMonitorUI", _DummyUI)
    monkeypatch.setattr(module.signal, "signal", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "unified_monitor.py",
            "--disable-sina",
            "--disable-oilprice",
            "--disable-wsj-markets",
        ],
    )

    assert module.main() == 0

    by_name = {adapter.name: adapter for adapter in registered}
    assert "隆众资讯" not in by_name
    assert "生意社" not in by_name
    assert by_name["华尔街见闻"].kwargs["interval"] == 30
    assert by_name["Investing.com"].kwargs["interval"] == 30
    assert by_name["Investing.com"].kwargs["proxy"] == "http://127.0.0.1:7897"
    assert "金十期货" in by_name


def test_unified_entry_can_explicitly_enable_lz_and_ppi100(monkeypatch) -> None:
    registered = []

    class _DummyManager:
        def register(self, adapter):
            registered.append(adapter)

        def start_all(self):
            return None

        def stop_all(self, timeout: float = 10.0):
            return None

    class _DummyAdapter:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _DummyLongZhongAdapter(_DummyAdapter):
        name = "隆众资讯"

    class _DummyWallStreetCNAdapter(_DummyAdapter):
        name = "华尔街见闻"

    class _DummyInvestingAdapter(_DummyAdapter):
        name = "Investing.com"

    class _DummyJin10Adapter(_DummyAdapter):
        name = "金十数据"

    class _DummyPPI100Adapter(_DummyAdapter):
        name = "生意社"

    class _DummyQHRBAdapter(_DummyAdapter):
        name = "期货日报"

    class _DummyQihuoAdapter(_DummyAdapter):
        name = "金十期货"

    class _DummyUI:
        def __init__(self, manager, refresh_rate: float = 0.2):
            self.manager = manager
            self.refresh_rate = refresh_rate

        def run(self):
            return None

    monkeypatch.setattr(module, "MonitorManager", _DummyManager)
    monkeypatch.setattr(module, "LongZhongAdapter", _DummyLongZhongAdapter)
    monkeypatch.setattr(module, "WallStreetCNAdapter", _DummyWallStreetCNAdapter)
    monkeypatch.setattr(module, "InvestingAdapter", _DummyInvestingAdapter)
    monkeypatch.setattr(module, "Jin10Adapter", _DummyJin10Adapter)
    monkeypatch.setattr(module, "PPI100Adapter", _DummyPPI100Adapter)
    monkeypatch.setattr(module, "QHRBAdapter", _DummyQHRBAdapter)
    monkeypatch.setattr(module, "QihuoAdapter", _DummyQihuoAdapter)
    monkeypatch.setattr(module, "UnifiedMonitorUI", _DummyUI)
    monkeypatch.setattr(module.signal, "signal", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "unified_monitor.py",
            "--enable-lz",
            "--enable-ppi100",
            "--disable-sina",
            "--disable-oilprice",
            "--disable-wsj-markets",
        ],
    )

    assert module.main() == 0

    by_name = {adapter.name: adapter for adapter in registered}
    assert by_name["隆众资讯"].kwargs["interval"] == 1
    assert "生意社" in by_name
    assert "金十期货" in by_name
