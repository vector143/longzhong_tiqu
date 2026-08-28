"""
具体监控适配器实现
"""

import json
import logging
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

import requests

logger = logging.getLogger(__name__)

sys.path.insert(0, str(Path(__file__).parent.parent))

from monitor.adapter import MonitorAdapter, MonitorStatus  # noqa: E402
from monitor.event_ingress import (  # noqa: E402
    BatchReport,
    EventCandidate,
    EventIngress,
    EventIngressError,
)
from crawl.wallstreetcn import (  # noqa: E402
    WallStreetCNLiveCrawler,
    WallStreetCNMonitor,
)
from crawl.wallstreetcn_formatter import WallStreetCNFormatter  # noqa: E402
from crawl.investing_monitor import InvestingMonitor  # noqa: E402
from crawl.jin10_crawler import Jin10Crawler  # noqa: E402
from crawl.jin10_formatter import Jin10Formatter  # noqa: E402
from crawl.qihuo_crawler import QihuoCrawler  # noqa: E402
from crawl.qihuo_formatter import QihuoFormatter  # noqa: E402
from crawl.sina_crawler import SinaCrawler  # noqa: E402
from crawl.sina_formatter import SinaFormatter  # noqa: E402
from crawl.oilprice_crawler import (  # noqa: E402
    OilPriceCrawler,
    OilPriceEnergyCrawler,
)
from crawl.oilprice_formatter import (  # noqa: E402
    OilPriceEnergyFormatter,
    OilPriceFormatter,
)
from crawl.wsj_crawler import WSJCrawler, WSJEconomyCrawler  # noqa: E402
from crawl.wsj_formatter import WSJEconomyFormatter, WSJFormatter  # noqa: E402
from crawl.fx678_crawler import Fx678Crawler, Fx678ForexCrawler  # noqa: E402
from crawl.fx678_formatter import Fx678Formatter  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WSJ_OUTPUT_DIR = PROJECT_ROOT / "output" / "report" / "cleaned"
DEFAULT_EVENT_LEDGER_PATH = PROJECT_ROOT / "output" / "report" / "events.sqlite3"


class EventAwareAdapter:
    """一期来源共享的事件账本接入与会话统计 seam。"""

    def _configure_event_ingress(
        self,
        *,
        event_ingress: Optional[EventIngress] = None,
        ledger_path: Optional[str] = None,
    ) -> None:
        self._event_ingress = event_ingress
        self._owns_event_ingress = False
        self.ledger_path = str(ledger_path or DEFAULT_EVENT_LEDGER_PATH)
        self._state.extra.setdefault("channel_stats", {})
        self._state.extra.setdefault("stream_stats", {})
        self._state.extra["ledger_path"] = self.ledger_path
        self._state.extra["ledger_healthy"] = event_ingress is not None

    def _get_event_ingress(self) -> EventIngress:
        if self._event_ingress is None:
            self._event_ingress = EventIngress.open(
                self.ledger_path,
                self.output_dir,
            )
            self._owns_event_ingress = True
        return self._event_ingress

    def _close_event_ingress(self) -> None:
        if self._event_ingress is not None and self._owns_event_ingress:
            self._event_ingress.close()
            self._event_ingress = None
            self._owns_event_ingress = False

    def ingest_observations(
        self,
        stream_id: str,
        candidates: Iterable[EventCandidate],
        *,
        baseline: bool = False,
        poll_complete: bool = True,
    ) -> BatchReport:
        """将一批 adapter 观察送入账本，并更新当前会话三类统计。"""

        observations = list(candidates)
        try:
            report = self._get_event_ingress().accept(
                stream_id,
                observations,
                baseline=baseline,
                poll_complete=poll_complete,
            )
        except Exception as exc:
            self._state.status = MonitorStatus.ERROR
            self._state.last_error = f"事件账本失败: {exc}"
            self._state.extra["ledger_healthy"] = False
            if isinstance(exc, EventIngressError):
                raise
            raise EventIngressError(f"事件账本操作失败: {exc}") from exc

        lock = getattr(self, "_state_lock", None)
        if lock is None:
            self._apply_ingress_report(stream_id, report)
        else:
            with lock:
                self._apply_ingress_report(stream_id, report)
        return report

    def reconcile_pending(
        self,
        source_namespace: str,
        stream_id: str,
    ) -> BatchReport:
        """在来源首次抓取前协调其 pending 物化，不制造采集流观察数。"""

        try:
            report = self._get_event_ingress().reconcile(
                source_namespace=source_namespace
            )
        except Exception as exc:
            self._state.status = MonitorStatus.ERROR
            self._state.last_error = f"事件账本协调失败: {exc}"
            self._state.extra["ledger_healthy"] = False
            raise

        lock = getattr(self, "_state_lock", None)
        if lock is None:
            self._apply_ingress_report(stream_id, report)
        else:
            with lock:
                self._apply_ingress_report(stream_id, report)
        if not report.committable:
            self._state.status = MonitorStatus.ERROR
            self._state.extra["ledger_healthy"] = False
            if not report.errors:
                self._state.last_error = (
                    f"事件账本协调失败: {source_namespace} 仍有 "
                    f"{report.pending_materializations} 个 pending 事件"
                )
        return report

    def _apply_ingress_report(
        self,
        stream_id: str,
        report: BatchReport,
    ) -> None:
        self._state.items_count = report.new_events
        self._state.total_items += report.new_events
        if report.stream_observations:
            stream_stats = self._state.extra.setdefault("stream_stats", {})
            stream_stats[stream_id] = stream_stats.get(stream_id, 0) + int(
                report.stream_observations
            )
        channel_stats = self._state.extra.setdefault("channel_stats", {})
        for event in report.events:
            for channel in event.added_channels:
                channel_stats[channel] = channel_stats.get(channel, 0) + 1
        self._state.extra["skipped_invalid_identity"] = (
            self._state.extra.get("skipped_invalid_identity", 0)
            + report.skipped_invalid_identity
        )
        self._state.extra["skipped_invalid_content"] = (
            self._state.extra.get("skipped_invalid_content", 0)
            + report.skipped_invalid_content
        )
        self._state.extra["pending_materializations"] = report.pending_materializations
        self._state.extra["ledger_healthy"] = (
            not report.errors and report.pending_materializations == 0
        )
        if report.errors:
            self._state.status = MonitorStatus.ERROR
            self._state.last_error = f"事件账本失败: {report.errors[0]}"


class WallStreetCNAdapter(EventAwareAdapter, MonitorAdapter):
    """华尔街见闻监控适配器"""

    def __init__(
        self,
        channels: List[str],
        interval: int = 30,
        important_only: bool = False,
        output_dir: Optional[str] = None,
        ledger_path: Optional[str] = None,
        event_ingress: Optional[EventIngress] = None,
    ):
        super().__init__(name="华尔街见闻")
        self.channels = channels
        self.interval = interval
        self.important_only = important_only
        self.output_dir = str(output_dir or DEFAULT_WSJ_OUTPUT_DIR)
        self._configure_event_ingress(
            event_ingress=event_ingress,
            ledger_path=ledger_path,
        )
        self._monitors = []
        self._state_lock = threading.Lock()
        self._run_now_generation = 0
        self._channel_states = {
            channel: self._build_channel_state() for channel in channels
        }
        self._configure_runtime_metadata(
            mode="multi-thread",
            worker_count=len(channels),
        )
        self._state.extra["channels"] = channels
        self._state.extra["interval"] = interval
        self._state.extra["interval_unit"] = "seconds"
        self._state.extra["important_only"] = important_only
        self._state.extra["output_dir"] = self.output_dir
        self._state.extra["channel_stats"] = {}
        self._state.extra["channel_statuses"] = {
            channel: "idle" for channel in channels
        }
        self._state.extra["failed_channels"] = []
        self._state.extra["consecutive_failures"] = 0
        self._state.extra["backoff_seconds"] = 0

    @staticmethod
    def _build_channel_state() -> dict:
        return {
            "status": "idle",
            "next_run_at": None,
            "last_success_at": None,
            "last_poll_started_at": None,
            "last_poll_finished_at": None,
            "last_round_duration_seconds": 0.0,
            "last_round_new": 0,
            "consecutive_failures": 0,
            "backoff_seconds": 0,
            "last_error": None,
        }

    def _before_start(self) -> None:
        with self._state_lock:
            self._monitors = []
            self._run_now_generation = 0
            self._channel_states = {
                channel: self._build_channel_state() for channel in self.channels
            }
            self._state.items_count = 0
            self._state.last_error = None
            self._state.extra["failed_channels"] = []
            self._state.extra["consecutive_failures"] = 0
            self._state.extra["backoff_seconds"] = 0
            self._state.extra["next_run_at"] = None
            self._state.extra["last_success_at"] = None
            self._state.extra["last_poll_started_at"] = None
            self._state.extra["last_poll_finished_at"] = None
            self._state.extra["last_round_duration_seconds"] = 0.0
            self._state.extra["last_round_new"] = 0
            self._state.extra["channel_statuses"] = {
                channel: "idle" for channel in self.channels
            }
            self._state.extra["recent_items"] = []
            self._state.extra["last_items"] = []
            self._state.extra["channel_stats"] = {}
            self._state.extra["stream_stats"] = {}
            self._state.extra["skipped_invalid_identity"] = 0
            self._state.extra["skipped_invalid_content"] = 0
            self._state.extra["pending_materializations"] = 0
            self._state.extra["ledger_healthy"] = self._event_ingress is not None

    def _after_stop(self) -> None:
        with self._state_lock:
            for channel_state in self._channel_states.values():
                channel_state["status"] = "stopped"
                channel_state["next_run_at"] = None
            self._sync_channel_aggregate_state()
        self._close_event_ingress()

    def _sync_runtime_metadata(self) -> None:
        with self._state_lock:
            active_workers = sum(
                1
                for data in self._channel_states.values()
                if data.get("status") not in {"idle", "stopped"}
            )
            if self.is_running() and active_workers == 0:
                active_workers = len(self.channels)
            self._state.extra["runtime_active_workers"] = active_workers

    def _consume_run_now_broadcast(self, last_seen_generation: int) -> Optional[int]:
        """返回尚未消费的 run-now 广播代次。"""
        with self._state_lock:
            if self._run_now_generation > last_seen_generation:
                return self._run_now_generation
        return None

    def _sync_channel_aggregate_state(self) -> None:
        """将各频道轮询状态聚合到统一控制台状态。"""
        channel_statuses = {
            channel: data.get("status", "idle")
            for channel, data in self._channel_states.items()
        }
        failed_channels = sorted(
            channel
            for channel, data in self._channel_states.items()
            if data.get("status") == "error"
        )
        next_run_times = [
            data.get("next_run_at")
            for data in self._channel_states.values()
            if data.get("next_run_at") is not None
        ]
        last_success_times = [
            data.get("last_success_at")
            for data in self._channel_states.values()
            if data.get("last_success_at") is not None
        ]
        last_started_times = [
            data.get("last_poll_started_at")
            for data in self._channel_states.values()
            if data.get("last_poll_started_at") is not None
        ]
        last_finished_times = [
            data.get("last_poll_finished_at")
            for data in self._channel_states.values()
            if data.get("last_poll_finished_at") is not None
        ]

        self._state.extra["channel_statuses"] = channel_statuses
        self._state.extra["failed_channels"] = failed_channels
        self._state.extra["next_run_at"] = (
            min(next_run_times) if next_run_times else None
        )
        self._state.extra["last_success_at"] = (
            max(last_success_times) if last_success_times else None
        )
        self._state.extra["last_poll_started_at"] = (
            max(last_started_times) if last_started_times else None
        )
        self._state.extra["last_poll_finished_at"] = (
            max(last_finished_times) if last_finished_times else None
        )
        self._state.extra["consecutive_failures"] = max(
            (
                int(data.get("consecutive_failures", 0))
                for data in self._channel_states.values()
            ),
            default=0,
        )
        self._state.extra["backoff_seconds"] = max(
            (
                int(data.get("backoff_seconds", 0))
                for data in self._channel_states.values()
            ),
            default=0,
        )

        if failed_channels:
            self._state.status = MonitorStatus.ERROR
        elif self.is_paused():
            self._state.status = MonitorStatus.PAUSED
        elif self.is_running() or any(
            status == "running" for status in channel_statuses.values()
        ):
            self._state.status = MonitorStatus.RUNNING

        if not failed_channels and self._state.last_error:
            self._state.last_error = None

    def _record_channel_poll_result(
        self,
        channel: str,
        started_at: datetime,
        finished_at: datetime,
        new_count: int,
        next_run_at: Optional[datetime],
        error: Optional[Exception] = None,
    ) -> None:
        """记录单频道轮询结果并刷新聚合状态。"""
        duration = max((finished_at - started_at).total_seconds(), 0.0)
        with self._state_lock:
            channel_state = self._channel_states.setdefault(
                channel,
                self._build_channel_state(),
            )
            channel_state["last_poll_started_at"] = started_at
            channel_state["last_poll_finished_at"] = finished_at
            channel_state["last_round_duration_seconds"] = duration
            channel_state["last_round_new"] = new_count
            channel_state["next_run_at"] = next_run_at

            self._state.last_run = finished_at
            self._state.items_count = new_count
            self._state.extra["last_channel"] = channel
            self._state.extra["last_round_new"] = new_count
            self._state.extra["last_round_duration_seconds"] = duration

            if error is None:
                channel_state["status"] = "running"
                channel_state["last_success_at"] = finished_at
                channel_state["consecutive_failures"] = 0
                channel_state["backoff_seconds"] = 0
                channel_state["last_error"] = None
            else:
                channel_state["status"] = "error"
                channel_state["consecutive_failures"] = (
                    int(channel_state.get("consecutive_failures", 0)) + 1
                )
                channel_state["backoff_seconds"] = max(
                    (
                        int((next_run_at - finished_at).total_seconds())
                        if next_run_at is not None
                        else 0
                    ),
                    0,
                )
                channel_state["last_error"] = str(error)
                self._state.last_error = f"{channel}: {error}"

            self._sync_channel_aggregate_state()

    def _on_new_items(self, channel_name: str, items: list):
        """处理新快讯"""
        if not items:
            return

        with self._state_lock:
            self._state.total_items += len(items)
            self._state.extra["last_channel"] = channel_name
            channel_stats = self._state.extra.setdefault("channel_stats", {})
            channel_stats[channel_name] = channel_stats.get(channel_name, 0) + len(
                items
            )
            recent_items = [
                {
                    "title": item.get("title", "")[:50],
                    "time": item.get("display_time_str", ""),
                }
                for item in items[:5]
            ]
            self._state.extra["last_items"] = recent_items
            self._state.extra["recent_items"] = recent_items

    def _wait_for_channel_interval(
        self,
        seconds: int,
        last_seen_generation: int,
        poll_interval: float = 0.2,
    ) -> tuple[bool, int]:
        """等待频道下一轮轮询，同时支持源级 run-now 广播。"""
        deadline = time.time() + max(seconds, 0)
        while not self.should_stop():
            if not self.wait_if_paused(poll_interval=poll_interval):
                return False, last_seen_generation

            generation = self._consume_run_now_broadcast(last_seen_generation)
            if generation is not None:
                return True, generation

            remaining = deadline - time.time()
            if remaining <= 0:
                return True, last_seen_generation
            time.sleep(min(poll_interval, remaining))

        return False, last_seen_generation

    def pause(self):
        """暂停并同步源级聚合状态。"""
        super().pause()
        with self._state_lock:
            self._sync_channel_aggregate_state()

    def resume(self):
        """恢复并同步源级聚合状态。"""
        super().resume()
        with self._state_lock:
            self._sync_channel_aggregate_state()

    def run_now(self):
        """广播一次源级立即执行信号。"""
        with self._state_lock:
            self._run_now_generation += 1
            self._state.extra["next_run_at"] = datetime.now()

    def ingest_items(
        self,
        channel: str,
        items: Iterable[Dict[str, Any]],
        *,
        poll_complete: bool = True,
    ) -> BatchReport:
        """将 WSCN 一批原始快讯送入统一事件账本。

        每个 WSCN 频道是独立采集流，但所有频道共用
        ``wallstreetcn`` 命名空间，因此同一原站 ID 跨频道只物化一次。
        ``stream_requires_baseline`` 让重启后的首轮能够处理基线之后的新
        条目，同时保持新采集流的冷启动快照不落盘。
        """

        batch = list(items)
        formatter = WallStreetCNFormatter()
        candidates = []
        for item in batch:
            payload = formatter.format_to_standard(item)
            source_channels = item.get("channels") or ()
            if not isinstance(source_channels, (list, tuple, set)):
                source_channels = (source_channels,)
            candidates.append(
                EventCandidate.from_source(
                    "wallstreetcn",
                    payload,
                    stable_id=item.get("id") or payload.get("article_id"),
                    source_url=payload.get("source_url"),
                    source_channels=tuple(source_channels) + (channel,),
                    file_prefix="WSCN",
                )
            )

        stream_id = f"wallstreetcn:{channel}"
        ingress = self._get_event_ingress()
        return self.ingest_observations(
            stream_id,
            candidates,
            baseline=ingress.stream_requires_baseline(stream_id),
            poll_complete=poll_complete,
        )

    def _run(self):
        """运行监控"""

        try:
            recovery = self.reconcile_pending(
                "wallstreetcn",
                "wallstreetcn:reconcile",
            )
            if not recovery.committable:
                self._close_event_ingress()
                return
        except Exception:
            self._close_event_ingress()
            return

        def monitor_channel(channel):
            """监控单个频道"""
            crawler = WallStreetCNLiveCrawler()
            monitor = WallStreetCNMonitor(
                crawler=crawler,
                poll_interval=self.interval,
                channel=channel,
                important_only=self.important_only,
            )

            def callback(items, poll_complete=True):
                report = self.ingest_items(
                    channel,
                    items,
                    poll_complete=poll_complete,
                )
                if report.errors or not report.committable:
                    raise EventIngressError(
                        report.errors[0]
                        if report.errors
                        else f"WSCN {channel} 事件账本批次未提交"
                    )
                if items:
                    recent_items = [
                        {
                            "title": item.get("title", "")[:50],
                            "time": item.get("display_time_str", ""),
                        }
                        for item in items[:5]
                    ]
                    with self._state_lock:
                        self._state.extra["last_channel"] = channel
                        self._state.extra["last_items"] = recent_items
                        self._state.extra["recent_items"] = recent_items
                return report

            self._monitors.append(monitor)

            # 初始化，获取基线
            try:
                initial_fetch = crawler.fetch_incremental_with_meta(
                    channel=channel,
                    limit=10,
                    important_only=self.important_only,
                )
                initial_items = initial_fetch.items

                # 即使当前快照为空，也要登记 stream baseline；否则下一轮
                # 会被误判为首次启用并丢失正常轮询语义。
                initial_report = callback(
                    initial_items,
                    poll_complete=initial_fetch.complete,
                )
                if initial_report.committable:
                    ids = [item["id"] for item in initial_items if item.get("id")]
                    if ids:
                        monitor.last_id = max(ids)
            except Exception as e:
                self._state.status = MonitorStatus.ERROR
                self._state.last_error = f"初始化失败: {e}"
                return

            # 轮询循环 - 首次不延迟
            first_run = True
            last_seen_generation = 0
            while not self.should_stop():
                started_at = None
                try:
                    if first_run:
                        if not self.wait_if_paused():
                            break
                    else:
                        should_run, last_seen_generation = (
                            self._wait_for_channel_interval(
                                self.interval,
                                last_seen_generation,
                            )
                        )
                        if not should_run:
                            break
                    first_run = False

                    started_at = datetime.now()
                    new_items, poll_complete = monitor._fetch_new_items_for_poll()
                    callback_items = monitor.prepare_callback_items(
                        new_items,
                        poll_complete,
                    )

                    report = callback(callback_items, poll_complete=poll_complete)

                    if new_items and poll_complete and report.committable:
                        ids = [item["id"] for item in new_items if item.get("id")]
                        if ids:
                            monitor.last_id = max(ids)

                    finished_at = datetime.now()
                    self._record_channel_poll_result(
                        channel=channel,
                        started_at=started_at,
                        finished_at=finished_at,
                        new_count=report.new_events,
                        next_run_at=finished_at + timedelta(seconds=self.interval),
                    )

                except Exception as e:
                    finished_at = datetime.now()
                    self._record_channel_poll_result(
                        channel=channel,
                        started_at=started_at or finished_at,
                        finished_at=finished_at,
                        new_count=0,
                        next_run_at=finished_at + timedelta(seconds=5),
                        error=e,
                    )
                    should_retry, last_seen_generation = (
                        self._wait_for_channel_interval(
                            5,
                            last_seen_generation,
                        )
                    )
                    if not should_retry:
                        break
                    first_run = True

        # 为每个频道创建线程
        threads = []
        for channel in self.channels:
            t = threading.Thread(target=monitor_channel, args=(channel,), daemon=True)
            t.start()
            threads.append(t)
            time.sleep(1)

        # 等待停止信号
        while not self.should_stop():
            time.sleep(1)

        # 等待所有线程结束
        for t in threads:
            t.join(timeout=5)
        self._close_event_ingress()


class InvestingAdapter(MonitorAdapter):
    """Investing.com 监控适配器"""

    def __init__(
        self,
        channels: List[str],
        interval: int = 300,
        proxy: str = None,
        output_dir: str = None,
        delay: float = 3.0,
        max_pages: int = 3,
        workers: int = 3,
        adaptive_interval: bool = False,
        max_interval: int = 180,
    ):
        super().__init__(name="Investing.com")
        self.channels = channels
        self.interval = interval
        self.proxy = proxy
        self.output_dir = output_dir
        self.delay = delay
        self.max_pages = max_pages
        self.workers = workers
        self.adaptive_interval = adaptive_interval
        self.max_interval = max(max_interval, interval)
        self._monitor = InvestingMonitor(
            output_dir=output_dir,
            proxy=proxy,
            max_workers=workers,
            rate_limit=delay,
        )
        self._state.extra["channels"] = channels
        self._state.extra["interval"] = interval
        self._state.extra["interval_unit"] = "seconds"
        self._state.extra["proxy"] = proxy
        self._state.extra["output_dir"] = output_dir
        self._state.extra["delay"] = delay
        self._state.extra["max_pages"] = max_pages
        self._state.extra["workers"] = workers
        self._state.extra["adaptive_interval"] = adaptive_interval
        self._state.extra["adaptive_max_interval"] = self.max_interval
        self._state.extra["max_interval"] = self.max_interval
        self._state.extra["adaptive_idle_rounds"] = 0
        self._state.extra["adaptive_next_interval"] = interval
        self._state.extra["channel_stats"] = {}
        self._state.extra["active_channels"] = []
        self._state.extra["consecutive_failures"] = 0
        self._state.extra["backoff_seconds"] = 0
        self._configure_runtime_metadata(
            mode="single-loop",
            worker_count=1,
        )

    def _before_start(self) -> None:
        self._state.items_count = 0
        self._state.last_error = None
        self._state.extra["next_run_at"] = None
        self._state.extra["last_success_at"] = None
        self._state.extra["last_poll_started_at"] = None
        self._state.extra["last_poll_finished_at"] = None
        self._state.extra["last_round_duration_seconds"] = 0.0
        self._state.extra["last_round_new"] = 0
        self._state.extra["channel_stats"] = {}
        self._state.extra["stats"] = {}
        self._state.extra["active_channels"] = []
        self._state.extra["consecutive_failures"] = 0
        self._state.extra["backoff_seconds"] = 0
        self._state.extra["recent_items"] = []
        self._state.extra["adaptive_idle_rounds"] = 0
        self._state.extra["adaptive_next_interval"] = self.interval

    def _sync_runtime_metadata(self) -> None:
        self._state.extra["runtime_active_workers"] = 1 if self.is_running() else 0

    def _compute_next_wait_seconds(self, total_new: int) -> int:
        if not self.adaptive_interval:
            self._state.extra["adaptive_idle_rounds"] = 0
            self._state.extra["adaptive_next_interval"] = self.interval
            return self.interval

        idle_rounds = int(self._state.extra.get("adaptive_idle_rounds", 0))
        if total_new > 0:
            idle_rounds = 0
            next_interval = self.interval
        else:
            idle_rounds += 1
            next_interval = min(
                self.max_interval,
                max(self.interval, self.interval * (2**idle_rounds)),
            )

        self._state.extra["adaptive_idle_rounds"] = idle_rounds
        self._state.extra["adaptive_next_interval"] = int(next_interval)
        return int(next_interval)

    def _record_poll_result(
        self,
        started_at: datetime,
        finished_at: datetime,
        round_num: int,
        stats: Optional[dict] = None,
        error: Optional[Exception] = None,
        backoff_seconds: int = 0,
        wait_seconds: Optional[int] = None,
    ) -> None:
        """记录 Investing 单轮轮询结果。"""
        if backoff_seconds > 0:
            next_wait_seconds = backoff_seconds
        elif wait_seconds is not None:
            next_wait_seconds = wait_seconds
        else:
            next_wait_seconds = self.interval

        duration = max((finished_at - started_at).total_seconds(), 0.0)
        self._state.last_run = finished_at
        self._state.extra["round"] = round_num
        self._state.extra["last_poll_started_at"] = started_at
        self._state.extra["last_poll_finished_at"] = finished_at
        self._state.extra["last_round_duration_seconds"] = duration
        self._state.extra["next_run_at"] = finished_at + timedelta(
            seconds=next_wait_seconds
        )
        self._state.extra["backoff_seconds"] = backoff_seconds

        if error is None:
            stats = dict(stats or {})
            total_new = sum(stats.values())
            self._state.items_count = total_new
            self._state.total_items += total_new
            self._state.extra["last_round_new"] = total_new
            self._state.extra["last_success_at"] = finished_at
            self._state.extra["stats"] = stats
            self._state.extra["channel_stats"] = stats
            self._state.extra["active_channels"] = [
                channel for channel, count in stats.items() if count > 0
            ]
            self._state.extra["recent_items"] = [
                {
                    "time": finished_at.strftime("%H:%M:%S"),
                    "title": f"{channel}: {count}",
                }
                for channel, count in stats.items()
                if count > 0
            ][:5]
            self._state.extra["consecutive_failures"] = 0
            self._state.last_error = None
            self._state.status = MonitorStatus.RUNNING
            return

        self._state.items_count = 0
        self._state.extra["last_round_new"] = 0
        self._state.extra["stats"] = {}
        self._state.extra["channel_stats"] = {}
        self._state.extra["active_channels"] = []
        self._state.extra["recent_items"] = []
        self._state.extra["adaptive_idle_rounds"] = 0
        self._state.extra["adaptive_next_interval"] = self.interval
        self._state.extra["consecutive_failures"] = (
            int(self._state.extra.get("consecutive_failures", 0)) + 1
        )
        self._state.last_error = f"Investing: {error}"
        self._state.status = MonitorStatus.ERROR

    def _run(self):
        """运行监控"""
        round_num = 1

        while not self.should_stop():
            started_at = None
            try:
                if not self.wait_if_paused():
                    break
                started_at = datetime.now()
                stats = self._monitor.crawl_incremental(
                    channels=self.channels,
                    delay=self.delay,
                    max_pages=self.max_pages,
                )
                finished_at = datetime.now()
                total_new = sum(dict(stats or {}).values())
                next_wait_seconds = self._compute_next_wait_seconds(total_new)
                self._record_poll_result(
                    started_at=started_at,
                    finished_at=finished_at,
                    round_num=round_num,
                    stats=stats,
                    wait_seconds=next_wait_seconds,
                )

                round_num += 1

                # 等待下一轮，支持中断
                if not self.wait_interval(next_wait_seconds):
                    break

            except Exception as e:
                finished_at = datetime.now()
                self._record_poll_result(
                    started_at=started_at or finished_at,
                    finished_at=finished_at,
                    round_num=round_num,
                    error=e,
                    backoff_seconds=10,
                )
                # 失败后等待10秒再重试
                if not self.wait_interval(10):
                    break


class LongZhongAdapter(MonitorAdapter):
    """隆众资讯监控适配器"""

    def __init__(
        self,
        keywords: List[str],
        interval: int = 30,
        no_history: bool = True,
        output_dir: Optional[str] = None,
    ):
        super().__init__(name="隆众资讯")
        self.keywords = keywords
        self.interval = interval
        self.no_history = no_history
        self.output_dir = str(output_dir) if output_dir is not None else None
        self._runtime = None
        self._configure_runtime_metadata(
            mode="embedded-runtime",
            worker_count=len(keywords),
            controller_ready=False,
        )
        self._state.extra["keywords"] = keywords
        self._state.extra["interval"] = interval
        self._state.extra["interval_unit"] = "minutes"
        self._state.extra["runtime_mode"] = "embedded"
        if self.output_dir is not None:
            self._state.extra["output_dir"] = self.output_dir

    def _runtime_controller(self):
        """获取嵌入式 runtime 的调度控制器。"""
        if self._runtime is None:
            return None
        return getattr(self._runtime, "controller", None)

    def _sync_runtime_metadata(self) -> None:
        controller = self._runtime_controller()
        self._state.extra["runtime_controller_ready"] = controller is not None
        if self._runtime is None:
            self._state.extra["runtime_active_workers"] = 0
        else:
            self._state.extra["runtime_active_workers"] = len(self.keywords)

    def _sync_runtime_state(self) -> None:
        """将正式 runtime 的状态快照映射到统一控制台状态。"""
        if self._runtime is None or getattr(self._runtime, "state", None) is None:
            return

        snapshot = self._runtime.state.get_snapshot()
        status_map = {
            "idle": MonitorStatus.IDLE,
            "running": MonitorStatus.RUNNING,
            "paused": MonitorStatus.PAUSED,
            "error": MonitorStatus.ERROR,
        }
        self._state.status = status_map.get(snapshot.get("status"), self._state.status)
        self._state.last_error = snapshot.get("last_error")
        self._state.running_time = float(snapshot.get("uptime_seconds", 0.0))

        poll_history = snapshot.get("poll_history") or []
        recent_articles = snapshot.get("recent_articles") or []
        latest_poll = poll_history[0] if poll_history else None

        self._state.items_count = int(getattr(latest_poll, "new_count", 0))
        self._state.total_items = int(snapshot.get("today_success", 0))
        self._state.last_run = getattr(
            latest_poll,
            "poll_time",
            recent_articles[0].crawl_time if recent_articles else None,
        )

        self._state.extra["current_keyword"] = getattr(
            latest_poll,
            "keyword",
            recent_articles[0].keyword if recent_articles else None,
        )
        self._state.extra["next_poll_time"] = snapshot.get("next_poll_time")
        self._state.extra["total_polls"] = int(snapshot.get("total_polls", 0))
        self._state.extra["today_total"] = int(snapshot.get("today_total", 0))
        self._state.extra["today_success"] = int(snapshot.get("today_success", 0))
        self._state.extra["today_failed"] = int(snapshot.get("today_failed", 0))
        self._state.extra["today_skipped"] = int(snapshot.get("today_skipped", 0))
        self._state.extra["recent_items"] = [
            {
                "time": article.crawl_time.strftime("%H:%M:%S"),
                "title": article.title,
            }
            for article in recent_articles[:5]
        ]

    def pause(self):
        """优先委托正式 runtime 暂停。"""
        controller = self._runtime_controller()
        if controller is not None:
            controller.pause()
            self._sync_runtime_state()
            return
        super().pause()

    def resume(self):
        """优先委托正式 runtime 恢复。"""
        controller = self._runtime_controller()
        if controller is not None:
            controller.resume()
            self._sync_runtime_state()
            return
        super().resume()

    def run_now(self):
        """优先委托正式 runtime 立即运行。"""
        controller = self._runtime_controller()
        if controller is not None:
            controller.run_now()
            self._sync_runtime_state()
            return
        super().run_now()

    def get_state(self):
        """优先返回正式 runtime 的映射状态。"""
        if self._runtime is not None:
            self._sync_runtime_state()
            return self._state
        return super().get_state()

    def _run(self):
        """运行监控 - 复用正式 runner/scheduler/state 链路。"""
        try:
            from monitor.runner import (
                build_monitor_runtime,
                start_monitor_runtime,
                stop_monitor_runtime,
            )

            self._runtime = build_monitor_runtime(
                keywords=self.keywords,
                interval_minutes=self.interval,
                no_history=self.no_history,
                enable_pid=False,
                print_preflight=False,
                cleaned_output_dir=self.output_dir,
            )
            start_monitor_runtime(self._runtime)

            while not self.should_stop():
                self._sync_runtime_state()
                if not self.wait_interval(1):
                    break

        except Exception as e:
            self._state.status = MonitorStatus.ERROR
            self._state.last_error = f"初始化失败: {e}"
        finally:
            if self._runtime is not None:
                try:
                    self._sync_runtime_state()
                    from monitor.runner import stop_monitor_runtime

                    stop_monitor_runtime(self._runtime, wait_for_job=True, timeout=60.0)
                finally:
                    self._runtime = None


DEFAULT_JIN10_OUTPUT_DIR = PROJECT_ROOT / "output" / "report" / "cleaned"


class Jin10Adapter(EventAwareAdapter, MonitorAdapter):
    """金十数据监控适配器"""

    def __init__(
        self,
        interval: int = 300,
        include_channels: tuple = (1, 2, 3, 5),
        output_dir: Optional[str] = None,
        ledger_path: Optional[str] = None,
        event_ingress: Optional[EventIngress] = None,
    ):
        super().__init__(name="金十数据")
        self.interval = interval
        self.include_channels = include_channels
        self.output_dir = str(output_dir or DEFAULT_JIN10_OUTPUT_DIR)
        self._configure_event_ingress(
            event_ingress=event_ingress,
            ledger_path=ledger_path,
        )
        self._configure_runtime_metadata(
            mode="single-loop",
            worker_count=1,
        )
        self._state.extra["interval"] = interval
        self._state.extra["interval_unit"] = "seconds"
        self._state.extra["channels"] = list(include_channels)
        self._state.extra["output_dir"] = self.output_dir
        self._state.extra["total_fetched"] = 0
        self._state.extra["last_id"] = None
        self._state.extra["classification_window_size"] = 0
        self._state.extra["classification_matches"] = 0
        self._state.extra["classification_unmatched"] = 0
        self._state.extra["classification_duplicates"] = 0
        self._state.extra["classification_error"] = ""
        self._state.extra["last_items"] = []
        self._state.extra["recent_items"] = []
        self._idle_rounds = 0

    def _before_start(self) -> None:
        """重置当前监控会话统计，保留持久事件账本。"""

        self._idle_rounds = 0
        self._state.items_count = 0
        self._state.total_items = 0
        self._state.running_time = 0.0
        self._state.last_run = None
        self._state.last_error = None
        self._state.extra["total_fetched"] = 0
        self._state.extra["last_id"] = None
        self._state.extra["classification_window_size"] = 0
        self._state.extra["classification_matches"] = 0
        self._state.extra["classification_unmatched"] = 0
        self._state.extra["classification_duplicates"] = 0
        self._state.extra["classification_error"] = ""
        self._state.extra["last_items"] = []
        self._state.extra["recent_items"] = []
        self._state.extra["channel_stats"] = {}
        self._state.extra["stream_stats"] = {}
        self._state.extra["skipped_invalid_identity"] = 0
        self._state.extra["skipped_invalid_content"] = 0
        self._state.extra["pending_materializations"] = 0
        self._state.extra["next_run_at"] = None
        self._state.extra["ledger_healthy"] = self._event_ingress is not None

    @staticmethod
    def _source_channels(item: Dict[str, Any]) -> tuple[str, ...]:
        """保留 channel/classify 两套独立命名空间；永不消费 kinds。"""

        result = []
        for taxonomy, key in (("channel", "channel"), ("classify", "classify")):
            values = item.get(key) or ()
            if not isinstance(values, (list, tuple, set)):
                values = (values,)
            for value in values:
                if isinstance(value, bool):
                    continue
                normalized = str(value).strip()
                if normalized:
                    result.append(f"{taxonomy}:{normalized}")
        return tuple(result)

    def ingest_flash(
        self,
        crawler,
        formatter: Jin10Formatter,
        items: Iterable[Dict[str, Any]],
        *,
        poll_complete: bool = True,
    ) -> BatchReport:
        """将 staged 普通流连同官方分类关系提交到账本后再确认水位。"""

        batch = list(items)
        try:
            candidates = []
            formatted_items = []
            for item in batch:
                payload = formatter.format_to_standard(item)
                event_id = str(item.get("id") or "").strip()
                formatted_items.append((event_id, payload))
                candidates.append(
                    EventCandidate.from_source(
                        "jin10",
                        payload,
                        stable_id=item.get("id"),
                        source_url=payload.get("source_url"),
                        source_channels=self._source_channels(item),
                        file_prefix="JIN10",
                    )
                )
            stream_id = "jin10:flash"
            ingress = self._get_event_ingress()
            report = self.ingest_observations(
                stream_id,
                candidates,
                baseline=ingress.stream_requires_baseline(stream_id),
                poll_complete=poll_complete,
            )
        except Exception:
            crawler.release(batch)
            raise
        if report.committable:
            crawler.ack(batch)
            new_event_ids = {
                event.identity.event_id
                for event in report.events
                if event.new_event and event.materialized
            }
            recent = [
                {"title": payload["title"], "time": payload["publish_time"]}
                for event_id, payload in formatted_items
                if event_id in new_event_ids
            ][:5]
            if recent:
                self._state.extra["last_items"] = recent
                self._state.extra["recent_items"] = recent
        else:
            crawler.release(batch)
        return report

    def _sync_classification_state(self, crawler) -> None:
        self._state.extra["classification_window_size"] = int(
            getattr(crawler, "last_classification_window_size", 0)
        )
        self._state.extra["classification_matches"] = int(
            getattr(crawler, "last_classification_matches", 0)
        )
        self._state.extra["classification_unmatched"] = int(
            getattr(crawler, "last_classification_unmatched", 0)
        )
        self._state.extra["classification_duplicates"] = int(
            getattr(crawler, "last_classification_duplicates", 0)
        )
        self._state.extra["classification_error"] = str(
            getattr(crawler, "last_classification_error", "") or ""
        )

    def _run(self):
        crawler = Jin10Crawler(include_channels=self.include_channels, skip_vip=True)
        formatter = Jin10Formatter()

        try:
            recovery = self.reconcile_pending("jin10", "jin10:flash")
            if not recovery.committable:
                raise EventIngressError("pending 事件协调未完成")
            initial_items = crawler.init_baseline()
            initial_report = self.ingest_flash(
                crawler,
                formatter,
                initial_items,
                poll_complete=getattr(crawler, "last_poll_complete", True),
            )
            if not initial_report.committable:
                raise EventIngressError("启动基线未完成")
            self._state.extra["last_id"] = crawler.last_id
            self._sync_classification_state(crawler)
        except Exception as e:
            self._state.status = MonitorStatus.ERROR
            self._state.last_error = f"金十初始化失败: {e}"
            self._close_event_ingress()
            return

        try:
            while not self.should_stop():
                if not self.wait_if_paused():
                    break

                try:
                    new_items = crawler.fetch_latest()
                    report = self.ingest_flash(
                        crawler,
                        formatter,
                        new_items,
                        poll_complete=getattr(crawler, "last_poll_complete", True),
                    )

                    finished_at = datetime.now()
                    self._state.extra["total_fetched"] = crawler.total_fetched
                    self._state.extra["last_id"] = crawler.last_id
                    self._sync_classification_state(crawler)
                    self._state.last_run = finished_at
                    if report.committable:
                        self._state.last_error = None

                    if report.new_events > 0:
                        self._idle_rounds = 0
                    else:
                        self._idle_rounds += 1

                    self._state.extra["next_run_at"] = finished_at + timedelta(
                        seconds=self._compute_wait()
                    )

                except Exception as e:
                    self._idle_rounds = 0
                    finished_at = datetime.now()
                    self._state.last_error = f"金十轮询失败: {e}"
                    self._state.items_count = 0
                    self._state.extra["next_run_at"] = finished_at + timedelta(
                        seconds=10
                    )

                if not self.wait_interval(self._compute_wait()):
                    break
        finally:
            self._close_event_ingress()

    def _compute_wait(self) -> int:
        if self._idle_rounds == 0:
            return self.interval
        return min(self.interval * (2 ** min(self._idle_rounds, 4)), 600)


DEFAULT_PPI100_OUTPUT_DIR = PROJECT_ROOT / "output" / "report" / "cleaned"


DEFAULT_QIHUO_OUTPUT_DIR = PROJECT_ROOT / "output" / "report" / "cleaned"


class QihuoAdapter(EventAwareAdapter, MonitorAdapter):
    """金十期货监控适配器"""

    def __init__(
        self,
        interval: int = 60,
        include_channels: tuple = (-1, 19, 20, 22, 23, 24, 25, 29, 31, 32),
        output_dir: Optional[str] = None,
        ledger_path: Optional[str] = None,
        event_ingress: Optional[EventIngress] = None,
    ):
        super().__init__(name="金十期货")
        self.interval = interval
        self.include_channels = include_channels
        self.output_dir = str(output_dir or DEFAULT_QIHUO_OUTPUT_DIR)
        self._configure_event_ingress(
            event_ingress=event_ingress,
            ledger_path=ledger_path,
        )
        self._configure_runtime_metadata(
            mode="single-loop",
            worker_count=1,
        )
        self._state.extra["interval"] = interval
        self._state.extra["interval_unit"] = "seconds"
        self._state.extra["channels"] = list(include_channels)
        self._state.extra["output_dir"] = self.output_dir
        self._state.extra["total_fetched"] = 0
        self._state.extra["last_id"] = None
        self._idle_rounds = 0

    def ingest_flash(
        self,
        crawler,
        formatter: QihuoFormatter,
        items: Iterable[Dict[str, Any]],
        *,
        poll_complete: bool = True,
    ) -> BatchReport:
        """将一个 staged 金十期货批次提交到账本后再确认水位。"""

        batch = list(items)
        try:
            candidates = []
            for item in batch:
                payload = formatter.format_flash(item)
                raw_channels = item.get("channel") or ()
                if not isinstance(raw_channels, (list, tuple, set)):
                    raw_channels = (raw_channels,)
                candidates.append(
                    EventCandidate.from_source(
                        "jin10_qihuo",
                        payload,
                        stable_id=item.get("id"),
                        source_url=payload.get("source_url"),
                        source_channels=tuple(str(value) for value in raw_channels),
                        media=item.get("media_refs") or (),
                        file_prefix="QIHUO",
                    )
                )
            stream_id = "jin10_qihuo:flash"
            ingress = self._get_event_ingress()
            report = self.ingest_observations(
                stream_id,
                candidates,
                baseline=ingress.stream_requires_baseline(stream_id),
                poll_complete=poll_complete,
            )
        except Exception:
            crawler.release(batch)
            raise
        if report.committable:
            crawler.ack(batch)
        else:
            crawler.release(batch)
        return report

    def _run(self):
        crawler = QihuoCrawler(
            include_channels=self.include_channels,
            skip_vip=True,
        )
        formatter = QihuoFormatter()

        try:
            recovery = self.reconcile_pending(
                "jin10_qihuo",
                "jin10_qihuo:flash",
            )
            if not recovery.committable:
                raise EventIngressError("pending 事件协调未完成")
            initial_items = crawler.init_flash_baseline()
            initial_report = self.ingest_flash(
                crawler,
                formatter,
                initial_items,
                poll_complete=getattr(crawler, "last_poll_complete", True),
            )
            if not initial_report.committable:
                raise EventIngressError("启动基线未完成")
            self._state.extra["last_id"] = crawler.last_id
        except Exception as e:
            self._state.status = MonitorStatus.ERROR
            self._state.last_error = f"金十期货初始化失败: {e}"
            self._close_event_ingress()
            return

        try:
            while not self.should_stop():
                if not self.wait_if_paused():
                    break

                try:
                    new_items = crawler.fetch_latest_flash()
                    report = self.ingest_flash(
                        crawler,
                        formatter,
                        new_items,
                        poll_complete=getattr(crawler, "last_poll_complete", True),
                    )

                    finished_at = datetime.now()
                    self._state.extra["total_fetched"] = crawler.total_fetched
                    self._state.extra["last_id"] = crawler.last_id
                    self._state.last_run = finished_at
                    if report.committable:
                        self._state.last_error = None

                    if report.new_events > 0:
                        self._idle_rounds = 0
                    else:
                        self._idle_rounds += 1

                    self._state.extra["next_run_at"] = finished_at + timedelta(
                        seconds=self._compute_wait()
                    )

                except Exception as e:
                    self._idle_rounds = 0
                    finished_at = datetime.now()
                    self._state.last_error = f"金十期货轮询失败: {e}"
                    self._state.items_count = 0
                    self._state.extra["next_run_at"] = finished_at + timedelta(
                        seconds=10
                    )

                if not self.wait_interval(self._compute_wait()):
                    break
        finally:
            self._close_event_ingress()

    def _compute_wait(self) -> int:
        if self._idle_rounds == 0:
            return self.interval
        return min(self.interval * (2 ** min(self._idle_rounds, 4)), 600)


DEFAULT_PPI100_OUTPUT_DIR = PROJECT_ROOT / "output" / "report" / "cleaned"


class PPI100Adapter(MonitorAdapter):
    """生意社监控适配器"""

    def __init__(
        self,
        interval: int = 300,
        include_cats: tuple = (11, 12, 13, 14, 15, 16, 18),
        pages_per_variety: int = 1,
        output_dir: Optional[str] = None,
    ):
        super().__init__(name="生意社")
        self.interval = interval
        self.include_cats = include_cats
        self.pages_per_variety = pages_per_variety
        self.output_dir = str(output_dir or DEFAULT_PPI100_OUTPUT_DIR)
        self._configure_runtime_metadata(
            mode="single-loop",
            worker_count=1,
        )
        self._state.extra["interval"] = interval
        self._state.extra["interval_unit"] = "seconds"
        self._state.extra["include_cats"] = list(include_cats)
        self._state.extra["output_dir"] = self.output_dir
        self._state.extra["total_fetched"] = 0
        self._state.extra["variety_count"] = 0
        self._state.extra["seen_ids_count"] = 0
        self._idle_rounds = 0

    def _run(self):
        from crawl.ppi100_crawler import PPI100Crawler  # noqa: F811
        from crawl.ppi100_formatter import PPI100Formatter  # noqa: F811

        crawler = PPI100Crawler(
            include_cats=self.include_cats,
            pages_per_variety=self.pages_per_variety,
        )
        formatter = PPI100Formatter()

        try:
            if not crawler._bypass_hw_check():
                self._state.status = MonitorStatus.ERROR
                self._state.last_error = "生意社 HW_CHECK 绕过失败"
                return
        except Exception as e:
            self._state.status = MonitorStatus.ERROR
            self._state.last_error = f"生意社初始化失败: {e}"
            return

        output_path = Path(self.output_dir)
        output_path.mkdir(parents=True, exist_ok=True)

        # 首轮：init_baseline 同时填充 _seen_ids 并返回数据
        try:
            initial_entries = crawler.init_baseline()
        except Exception as e:
            self._state.status = MonitorStatus.ERROR
            self._state.last_error = f"生意社基线建立失败: {e}"
            return

        self._state.extra["variety_count"] = crawler.variety_count
        self._state.extra["seen_ids_count"] = crawler.seen_count

        # 处理首批数据
        self._process_entries(initial_entries, formatter, crawler._session, output_path)

        while not self.should_stop():
            if not self.wait_if_paused():
                break

            try:
                new_entries = crawler.fetch_latest()
                self._process_entries(
                    new_entries, formatter, crawler._session, output_path
                )

                finished_at = datetime.now()
                self._state.last_run = finished_at
                self._state.last_error = None

                if len(new_entries) > 0:
                    self._idle_rounds = 0
                else:
                    self._idle_rounds += 1

                self._state.extra["total_fetched"] = crawler.total_fetched
                self._state.extra["seen_ids_count"] = crawler.seen_count
                self._state.extra["next_run_at"] = finished_at + timedelta(
                    seconds=self._compute_wait()
                )

            except Exception as e:
                self._idle_rounds = 0
                finished_at = datetime.now()
                self._state.last_error = f"生意社轮询失败: {e}"
                self._state.items_count = 0
                self._state.extra["next_run_at"] = finished_at + timedelta(seconds=10)

            if not self.wait_interval(self._compute_wait()):
                break

    def _process_entries(self, entries, formatter, session, output_path):
        """处理条目列表：抓取详情页、格式化、保存（并发）"""
        # 在HTTP请求前检查文件是否已存在（URL含日期，无需请求详情页）
        pending = []
        for entry in entries:
            date_str = self._extract_date_from_url(entry["url"])
            filename = f"PPI100_{date_str}_{entry['article_id']}.json"
            if not (output_path / filename).exists():
                pending.append(entry)

        if not pending:
            self._state.items_count = 0
            return

        saved_count = 0
        formatted_items = []
        headers = dict(session.headers)

        def _process_one(entry):
            local_session = requests.Session()
            local_session.headers.update(headers)
            try:
                detail_html = self._fetch_detail(local_session, entry["url"])
                if not detail_html:
                    return None
                return formatter.format_to_standard(
                    detail_html, entry["url"], entry["variety"]
                )
            except Exception:
                return None
            finally:
                local_session.close()

        with ThreadPoolExecutor(max_workers=5) as ex:
            results = list(ex.map(_process_one, pending))

        for standard_data in results:
            if standard_data is None:
                continue
            try:
                self._save_item(standard_data, output_path)
                formatted_items.append(standard_data)
                saved_count += 1
            except Exception as e:
                logger.warning(f"生意社保存单条失败: {e}")

        self._state.items_count = saved_count
        self._state.total_items += saved_count

        if saved_count > 0:
            recent = [
                {"title": fd["title"], "time": fd["publish_time"]}
                for fd in formatted_items[:5]
            ]
            self._state.extra["last_items"] = recent
            self._state.extra["recent_items"] = recent

    @staticmethod
    def _extract_date_from_url(url: str) -> str:
        m = re.search(r"detail-(\d{8})-", url)
        if m:
            return m.group(1)
        logger.warning("无法从URL提取日期: %s，使用今天", url)
        return datetime.now().strftime("%Y%m%d")

    def _compute_wait(self) -> int:
        if self._idle_rounds == 0:
            return self.interval
        return min(self.interval * (2 ** min(self._idle_rounds, 4)), 600)

    @staticmethod
    def _save_item(standard_data: dict, output_path: Path) -> None:
        article_id = standard_data.get("article_id", "unknown")
        date_str = standard_data.get("date", "").replace("-", "")
        if not date_str:
            date_str = datetime.now().strftime("%Y%m%d")
        filename = f"PPI100_{date_str}_{article_id}.json"
        filepath = output_path / filename
        if filepath.exists():
            return
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(standard_data, f, ensure_ascii=False, indent=2)

    @staticmethod
    def _fetch_detail(
        session: requests.Session, url: str, timeout: int = 15
    ) -> Optional[str]:
        for _attempt in range(3):
            try:
                resp = session.get(url, timeout=timeout)
                resp.encoding = "utf-8"
                if resp.status_code == 200:
                    return resp.text
            except Exception:
                time.sleep(2)
        return None


DEFAULT_QHRB_OUTPUT_DIR = PROJECT_ROOT / "output" / "report" / "cleaned"


class QHRBAdapter(MonitorAdapter):
    """期货日报监控适配器"""

    def __init__(
        self,
        interval: int = 120,
        channels: tuple = (36, 27, 28, 29, 32, 30, 31, 33, 37),
        output_dir: Optional[str] = None,
        proxy: Optional[str] = None,
    ):
        super().__init__(name="期货日报")
        self.interval = interval
        self.channels = channels
        self.output_dir = str(output_dir or DEFAULT_QHRB_OUTPUT_DIR)
        self.proxy = proxy
        self._configure_runtime_metadata(
            mode="single-loop",
            worker_count=1,
        )
        self._state.extra["interval"] = interval
        self._state.extra["interval_unit"] = "seconds"
        self._state.extra["channels"] = list(channels)
        self._state.extra["output_dir"] = self.output_dir
        self._state.extra["total_fetched"] = 0
        self._idle_rounds = 0
        self._saved_ids: set = set()

    def _run(self):
        from crawl.qhrb_crawler import QHRBCrawler
        from crawl.qhrb_formatter import QHRBFormatter

        crawler = QHRBCrawler(channels=self.channels, proxy=self.proxy)
        formatter = QHRBFormatter()

        try:
            initial_entries = crawler.init_baseline()
        except Exception as e:
            self._state.status = MonitorStatus.ERROR
            self._state.last_error = f"期货日报初始化失败: {e}"
            return

        output_path = Path(self.output_dir)
        output_path.mkdir(parents=True, exist_ok=True)

        self._process_entries(initial_entries, formatter, crawler._session, output_path)

        while not self.should_stop():
            if not self.wait_if_paused():
                break

            try:
                new_entries = crawler.fetch_latest()
                self._process_entries(
                    new_entries, formatter, crawler._session, output_path
                )

                finished_at = datetime.now()
                self._state.last_run = finished_at
                self._state.last_error = None
                self._state.extra["total_fetched"] = crawler.total_fetched
                self._state.extra["seen_ids_count"] = crawler.seen_count

                if len(new_entries) > 0:
                    self._idle_rounds = 0
                else:
                    self._idle_rounds += 1

                self._state.extra["next_run_at"] = finished_at + timedelta(
                    seconds=self._compute_wait()
                )

            except Exception as e:
                self._idle_rounds = 0
                finished_at = datetime.now()
                self._state.last_error = f"期货日报轮询失败: {e}"
                self._state.items_count = 0
                self._state.extra["next_run_at"] = finished_at + timedelta(seconds=10)

            if not self.wait_interval(self._compute_wait()):
                break

    def _compute_wait(self) -> int:
        if self._idle_rounds == 0:
            return self.interval
        return min(self.interval * (2 ** min(self._idle_rounds, 4)), 600)

    def _process_entries(self, entries, formatter, session, output_path):
        # 首次调用时从文件系统加载已有ID，后续用内存集合
        if not self._saved_ids and output_path.exists():
            for fpath in output_path.glob("QHRB_*.json"):
                parts = fpath.stem.split("_", 2)
                if len(parts) == 3:
                    self._saved_ids.add(parts[2])

        pending = [e for e in entries if e["article_id"] not in self._saved_ids]
        if not pending:
            self._state.items_count = 0
            return

        saved_count = 0
        formatted_items = []
        headers = dict(session.headers)

        def _process_one(entry):
            local_session = requests.Session()
            local_session.headers.update(headers)
            try:
                detail_html = self._fetch_detail(local_session, entry["url"])
                if not detail_html:
                    return None
                return formatter.format_to_standard(
                    detail_html, entry["url"], entry["channel_name"]
                )
            except Exception:
                return None
            finally:
                local_session.close()

        with ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(_process_one, pending))

        for standard_data in results:
            if standard_data is None:
                continue
            try:
                self._save_item(standard_data, output_path)
                formatted_items.append(standard_data)
                saved_count += 1
                self._saved_ids.add(standard_data["article_id"])
            except Exception as e:
                logger.warning(f"期货日报保存单条失败: {e}")

        self._state.items_count = saved_count
        self._state.total_items += saved_count

        if saved_count > 0:
            recent = [
                {"title": fd["title"], "time": fd["publish_time"]}
                for fd in formatted_items[:5]
            ]
            self._state.extra["last_items"] = recent
            self._state.extra["recent_items"] = recent

    @staticmethod
    def _save_item(standard_data: dict, output_path: Path) -> None:
        article_id = standard_data.get("article_id", "unknown")
        date_str = standard_data.get("date", "").replace("-", "")
        if not date_str:
            date_str = datetime.now().strftime("%Y%m%d")
        filename = f"QHRB_{date_str}_{article_id}.json"
        filepath = output_path / filename
        if filepath.exists():
            return
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(standard_data, f, ensure_ascii=False, indent=2)

    @staticmethod
    def _fetch_detail(session, url: str, timeout: int = 15) -> Optional[str]:
        for _attempt in range(3):
            try:
                resp = session.get(url, timeout=timeout)
                resp.encoding = "utf-8"
                if resp.status_code == 200:
                    return resp.text
            except Exception:
                time.sleep(2)
        return None


DEFAULT_SINA_OUTPUT_DIR = PROJECT_ROOT / "output" / "report" / "cleaned"


class SinaAdapter(EventAwareAdapter, MonitorAdapter):
    """新浪财经期货监控适配器"""

    def __init__(
        self,
        interval: int = 300,
        include_channels: tuple = (
            56982,
            56995,
            1003,
            56990,
            1005,
            56996,
            1006,
            1002,
            1007,
        ),
        output_dir: Optional[str] = None,
        ledger_path: Optional[str] = None,
        event_ingress: Optional[EventIngress] = None,
    ):
        super().__init__(name="新浪财经")
        self.interval = interval
        self.include_channels = include_channels
        self.output_dir = str(output_dir or DEFAULT_SINA_OUTPUT_DIR)
        self._configure_event_ingress(
            event_ingress=event_ingress,
            ledger_path=ledger_path,
        )
        self._configure_runtime_metadata(
            mode="single-loop",
            worker_count=1,
        )
        self._state.extra["interval"] = interval
        self._state.extra["interval_unit"] = "seconds"
        self._state.extra["channels"] = list(include_channels)
        self._state.extra["output_dir"] = self.output_dir
        self._state.extra["total_fetched"] = 0
        self._idle_rounds = 0

    def ingest_channel(
        self,
        formatter: SinaFormatter,
        channel_id: int,
        articles: Iterable[Dict[str, Any]],
        *,
        poll_complete: bool = True,
    ) -> BatchReport:
        """提交新浪单频道正文，保持频道自身的持久启动基线。"""

        batch = list(articles)
        candidates = []
        for article in batch:
            payload = formatter.format_article(article)
            channel = str(article.get("channel_cid") or "").strip()
            candidates.append(
                EventCandidate.from_source(
                    "sina",
                    payload,
                    stable_id=article.get("article_id"),
                    source_url=article.get("url") or payload.get("source_url"),
                    source_channels=(channel,) if channel else (),
                    file_prefix="SINA",
                )
            )

        stream_id = f"sina:{channel_id}"
        ingress = self._get_event_ingress()
        return self.ingest_observations(
            stream_id,
            candidates,
            baseline=ingress.stream_requires_baseline(stream_id),
            poll_complete=poll_complete,
        )

    def _run(self):
        crawler = SinaCrawler()
        formatter = SinaFormatter()

        seen_ids_by_channel: Dict[int, Set[str]] = {
            cid: set() for cid in self.include_channels
        }

        try:
            recovery = self.reconcile_pending("sina", "sina:reconcile")
            if not recovery.committable:
                raise EventIngressError("pending 事件协调未完成")
            while not self.should_stop():
                if not self.wait_if_paused():
                    break

                try:
                    round_new = 0
                    for cid in self.include_channels:
                        try:
                            seen_ids = seen_ids_by_channel.setdefault(cid, set())
                            list_items = crawler.fetch_list(
                                cid=cid,
                                max_articles=200,
                                seen_ids=seen_ids,
                            )
                            attempted_ids = {
                                str(item["article_id"])
                                for item in list_items
                                if item.get("article_id")
                            }
                            articles = crawler.fetch_channel(
                                cid=cid,
                                max_articles=200,
                                seen_ids=seen_ids,
                                list_items=list_items,
                            )
                            report = self.ingest_channel(
                                formatter,
                                cid,
                                articles,
                                poll_complete=getattr(
                                    crawler,
                                    "last_fetch_complete",
                                    True,
                                ),
                            )
                            if report.committable:
                                seen_ids.update(attempted_ids)
                            round_new += report.new_events
                        except Exception as exc:
                            logger.warning("新浪财经频道 %s 轮询失败: %s", cid, exc)

                    self._state.extra["total_fetched"] = len(
                        set().union(*seen_ids_by_channel.values())
                    )
                    self._state.items_count = round_new
                    if round_new > 0:
                        self._idle_rounds = 0
                    else:
                        self._idle_rounds += 1

                    finished_at = datetime.now()
                    self._state.last_run = finished_at
                    if self._state.extra.get("ledger_healthy"):
                        self._state.last_error = None
                    self._state.extra["next_run_at"] = finished_at + timedelta(
                        seconds=self._compute_wait()
                    )

                except Exception as e:
                    self._idle_rounds = 0
                    finished_at = datetime.now()
                    self._state.last_error = f"新浪财经轮询失败: {e}"
                    self._state.items_count = 0
                    self._state.extra["next_run_at"] = finished_at + timedelta(
                        seconds=10
                    )

                if not self.wait_interval(self._compute_wait()):
                    break
        finally:
            self._close_event_ingress()

    def _compute_wait(self) -> int:
        if self._idle_rounds == 0:
            return self.interval
        return min(self.interval * (2 ** min(self._idle_rounds, 4)), 600)


# ------------------------------------------------------------------
# 通用 RSS 适配器基类（OilPrice.com / WSJ）
# ------------------------------------------------------------------
DEFAULT_RSS_OUTPUT_DIR = PROJECT_ROOT / "output" / "report" / "cleaned"


class RssBasedAdapter(EventAwareAdapter, MonitorAdapter):
    """基于 RSS 的国际新闻监控适配器基类"""

    name: str = "RSS"
    crawler_class = None
    formatter_class = None
    filename_prefix: str = "RSS"
    event_source_namespace: Optional[str] = None
    event_stream: Optional[str] = None
    event_institution: Optional[str] = None

    def __init__(
        self,
        interval: int = 300,
        output_dir: Optional[str] = None,
        proxy: Optional[str] = None,
        ledger_path: Optional[str] = None,
        event_ingress: Optional[EventIngress] = None,
    ):
        super().__init__(name=self.name)
        self.interval = interval
        self.output_dir = str(output_dir or DEFAULT_RSS_OUTPUT_DIR)
        self.proxy = proxy
        self._configure_event_ingress(
            event_ingress=event_ingress,
            ledger_path=ledger_path,
        )
        self._configure_runtime_metadata(
            mode="single-loop",
            worker_count=1,
        )
        self._state.extra["interval"] = interval
        self._state.extra["interval_unit"] = "seconds"
        self._state.extra["output_dir"] = self.output_dir
        self._state.extra["total_fetched"] = 0
        self._idle_rounds = 0

    def _build_crawler(self):
        return self.crawler_class(proxy=self.proxy)

    def ingest_articles(
        self,
        crawler,
        formatter,
        articles: Iterable[Dict[str, Any]],
        *,
        poll_complete: bool = True,
    ) -> BatchReport:
        """格式化并提交一个 staged RSS/正文批次。"""

        batch = list(articles)
        try:
            formatted = formatter.format_batch(batch)
            if self.event_institution:
                formatted = [
                    {**payload, "institution": self.event_institution}
                    for payload in formatted
                ]
            candidates = [
                EventCandidate.from_source(
                    self.event_source_namespace or self.name,
                    payload,
                    stable_id=(raw.get("guid") or raw.get("article_id")),
                    source_url=raw.get("source_url"),
                    source_channels=(
                        raw.get("feed") or self.event_stream or self.name,
                    ),
                    file_prefix=self.filename_prefix,
                )
                for raw, payload in zip(batch, formatted)
            ]
            stream_id = self.event_stream or self.name
            ingress = self._get_event_ingress()
            report = self.ingest_observations(
                stream_id,
                candidates,
                # EventIngress treats a repeated baseline request as a
                # deliberate no-op.  Query the durable stream state so a
                # restart can process items that arrived after the original
                # baseline while a genuinely new stream still gets the
                # startup-snapshot semantics.
                baseline=ingress.stream_requires_baseline(stream_id),
                poll_complete=poll_complete,
            )
        except Exception:
            crawler.release(batch)
            raise

        if report.committable:
            crawler.ack(batch)
        else:
            crawler.release(batch)
        return report

    def _run(self):
        crawler = self._build_crawler()
        formatter = self.formatter_class()

        output_path = Path(self.output_dir)
        output_path.mkdir(parents=True, exist_ok=True)

        try:
            if self.event_source_namespace is not None:
                try:
                    recovery = self.reconcile_pending(
                        self.event_source_namespace,
                        self.event_stream or self.name,
                    )
                    if not recovery.committable:
                        raise EventIngressError("pending 事件协调未完成")
                except Exception as exc:
                    self._state.status = MonitorStatus.ERROR
                    self._state.last_error = f"{self.name} 初始化失败: {exc}"
                    return

            while not self.should_stop():
                if not self.wait_if_paused():
                    break

                try:
                    articles = crawler.fetch_latest()

                    saved_count = 0
                    formatted_items: List[Dict[str, Any]] = []
                    if self.event_source_namespace is not None:
                        report = self.ingest_articles(
                            crawler,
                            formatter,
                            articles,
                            poll_complete=getattr(crawler, "last_poll_complete", True),
                        )
                        saved_count = report.new_events
                        formatted_items = formatter.format_batch(articles)
                    elif articles:
                        formatted_items = formatter.format_batch(articles)
                        for standard_data in formatted_items:
                            try:
                                self._save_item(standard_data, output_path)
                                saved_count += 1
                            except Exception as e:
                                logger.warning("%s 保存单条失败: %s", self.name, e)

                    if self.event_source_namespace is None:
                        self._state.items_count = saved_count
                        self._state.total_items += saved_count
                    self._state.extra["total_fetched"] = crawler.seen_count
                    if hasattr(crawler, "skipped_counts"):
                        self._state.extra["source_skipped"] = dict(
                            crawler.skipped_counts
                        )

                    if saved_count > 0:
                        self._idle_rounds = 0
                        recent = [
                            {"title": fd["title"], "time": fd["publish_time"]}
                            for fd in formatted_items[:5]
                        ]
                        self._state.extra["last_items"] = recent
                        self._state.extra["recent_items"] = recent
                    else:
                        self._idle_rounds += 1

                    finished_at = datetime.now()
                    self._state.last_run = finished_at
                    if self.event_source_namespace is None or report.committable:
                        self._state.last_error = None
                    self._state.extra["next_run_at"] = finished_at + timedelta(
                        seconds=self._compute_wait()
                    )

                except Exception as e:
                    self._idle_rounds = 0
                    finished_at = datetime.now()
                    self._state.last_error = f"{self.name} 轮询失败: {e}"
                    self._state.items_count = 0
                    self._state.extra["next_run_at"] = finished_at + timedelta(
                        seconds=10
                    )

                if not self.wait_interval(self._compute_wait()):
                    break
        finally:
            self._close_event_ingress()

    def _compute_wait(self) -> int:
        if self._idle_rounds == 0:
            return self.interval
        return min(self.interval * (2 ** min(self._idle_rounds, 4)), 600)

    def _save_item(self, standard_data: dict, output_path: Path) -> None:
        article_id = standard_data.get("article_id", "unknown")
        date_str = standard_data.get("date", "").replace("-", "")
        if not date_str:
            date_str = datetime.now().strftime("%Y%m%d")
        filename = f"{self.filename_prefix}_{date_str}_{article_id}.json"
        filepath = output_path / filename
        if filepath.exists():
            return
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(standard_data, f, ensure_ascii=False, indent=2)


class OilPriceAdapter(RssBasedAdapter):
    """OilPrice.com 监控适配器"""

    name = "OilPrice main"
    crawler_class = OilPriceCrawler
    formatter_class = OilPriceFormatter
    filename_prefix = "OILPRICE_MAIN"
    event_source_namespace = "oilprice"
    event_stream = "oilprice:main"
    event_institution = "OilPrice.com"


class OilPriceEnergyAdapter(RssBasedAdapter):
    """OilPrice.com Energy 监控适配器。"""

    name = "OilPrice Energy"
    crawler_class = OilPriceEnergyCrawler
    formatter_class = OilPriceEnergyFormatter
    filename_prefix = "OILPRICE_ENERGY"
    event_source_namespace = "oilprice"
    event_stream = "oilprice:energy"
    event_institution = "OilPrice.com"


class WSJAdapter(RssBasedAdapter):
    """WSJ Markets RSS 监控适配器"""

    name = "WSJ Markets"
    crawler_class = WSJCrawler
    formatter_class = WSJFormatter
    filename_prefix = "WSJ_MARKETS"
    event_source_namespace = "wsj"
    event_stream = "wsj:markets"
    event_institution = "WSJ"


class WSJEconomyAdapter(RssBasedAdapter):
    """WSJ Economy RSS 监控适配器。"""

    name = "WSJ Economy"
    crawler_class = WSJEconomyCrawler
    formatter_class = WSJEconomyFormatter
    filename_prefix = "WSJ_ECONOMY"
    event_source_namespace = "wsj"
    event_stream = "wsj:economy"
    event_institution = "WSJ"


class Fx678Adapter(RssBasedAdapter):
    """汇通网 FX678 期货快讯监控适配器"""

    name = "汇通网期货快讯"
    crawler_class = Fx678Crawler
    formatter_class = Fx678Formatter
    filename_prefix = "FX678_FUTURES"
    event_source_namespace = "fx678-futures"
    event_stream = "fx678-futures-kx"

    def __init__(self, *args, pages: int = 1, **kwargs):
        self.pages = pages
        super().__init__(*args, **kwargs)

    def _build_crawler(self):
        return self.crawler_class(proxy=self.proxy, pages=self.pages)


class Fx678ForexAdapter(Fx678Adapter):
    """汇通网外汇正文独立监控适配器。"""

    name = "汇通网外汇正文"
    crawler_class = Fx678ForexCrawler
    filename_prefix = "FX678_FOREX"
    event_source_namespace = "fx678-news"
    event_stream = "fx678-news-forex"

    def ingest_articles(
        self,
        crawler,
        formatter,
        articles: Iterable[Dict[str, Any]],
        *,
        poll_complete: bool = True,
    ) -> BatchReport:
        batch = list(articles)
        try:
            formatted = [formatter.format_forex_article(item) for item in batch]
            candidates = [
                EventCandidate.from_source(
                    self.event_source_namespace,
                    payload,
                    stable_id=raw.get("article_id"),
                    source_url=raw.get("source_url"),
                    source_channels=(raw.get("channel") or "forex",),
                    file_prefix=self.filename_prefix,
                )
                for raw, payload in zip(batch, formatted)
            ]
            ingress = self._get_event_ingress()
            report = self.ingest_observations(
                self.event_stream,
                candidates,
                baseline=ingress.stream_requires_baseline(self.event_stream),
                poll_complete=poll_complete,
            )
        except Exception:
            crawler.release(batch)
            raise
        if report.committable:
            crawler.ack(batch)
        else:
            crawler.release(batch)
        return report
