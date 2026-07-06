from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import unified_monitor as module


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

    class _DummyUI:
        def __init__(self, manager, refresh_rate: float = 0.2):
            self.manager = manager
            self.refresh_rate = refresh_rate

        def run(self):
            return None

    monkeypatch.setattr(module, "MonitorManager", _DummyManager)
    monkeypatch.setattr(module, "InvestingAdapter", _DummyInvestingAdapter)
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
    monkeypatch.setattr(module, "UnifiedMonitorUI", _DummyUI)
    monkeypatch.setattr(module.signal, "signal", lambda *args, **kwargs: None)
    monkeypatch.setattr(sys, "argv", ["unified_monitor.py"])

    assert module.main() == 0

    by_name = {adapter.name: adapter for adapter in registered}
    assert "隆众资讯" not in by_name
    assert "生意社" not in by_name
    assert by_name["华尔街见闻"].kwargs["interval"] == 30
    assert by_name["Investing.com"].kwargs["interval"] == 30
    assert by_name["Investing.com"].kwargs["proxy"] == "http://127.0.0.1:7897"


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
    monkeypatch.setattr(module, "UnifiedMonitorUI", _DummyUI)
    monkeypatch.setattr(module.signal, "signal", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        sys, "argv", ["unified_monitor.py", "--enable-lz", "--enable-ppi100"]
    )

    assert module.main() == 0

    by_name = {adapter.name: adapter for adapter in registered}
    assert by_name["隆众资讯"].kwargs["interval"] == 1
    assert "生意社" in by_name
