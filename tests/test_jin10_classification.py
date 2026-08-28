from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from convert import CLEANED_JSON_KEYS
from crawl.jin10_classification import (  # noqa: E402
    PROVEN_CLASSIFICATIONS,
    Jin10ClassificationClient,
)
from crawl.jin10_crawler import Jin10Crawler  # noqa: E402
from crawl.jin10_formatter import Jin10Formatter  # noqa: E402
import monitor.adapter as monitor_adapter_module  # noqa: E402
from monitor.adapters import Jin10Adapter  # noqa: E402
from monitor.event_ingress import EventIngress  # noqa: E402


FIXTURES = Path(__file__).parent / "fixtures"


class _Response:
    def __init__(self, *, text: str = "", payload: Any = None) -> None:
        self.text = text
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return self._payload


class _IdleThread:
    def __init__(self, target=None, daemon=None) -> None:
        self.target = target
        self.daemon = daemon

    def start(self) -> None:
        return None

    def is_alive(self) -> bool:
        return False

    def join(self, timeout=None) -> None:
        del timeout


class _Session:
    def __init__(self, classified_payload: dict) -> None:
        self.classified_payload = classified_payload
        self.calls: list[tuple[str, dict]] = []

    def get(self, url: str, **kwargs):
        self.calls.append((url, kwargs))
        if url == "https://www.jin10.com/":
            return _Response(
                text=(
                    '<html><script src="/new/js/chunk-common.fixture.js"></script>'
                    '<script src="/new/js/index.fixture.js"></script></html>'
                )
            )
        if url == "https://www.jin10.com/new/js/chunk-common.fixture.js":
            return _Response(
                text=(
                    'const client=create({headers:{"x-app-id":"fixture-public-app"}});'
                    'var config={classifyXVersion:"1.0"};'
                )
            )
        if url == "https://www.jin10.com/new/js/index.fixture.js":
            return _Response(text="const version=config.classifyXVersion;")
        return _Response(payload=self.classified_payload)


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _catalog_names(value: Any) -> dict[int, str]:
    result: dict[int, str] = {}
    if isinstance(value, dict):
        item_id = value.get("id")
        name = value.get("name")
        if isinstance(item_id, int) and isinstance(name, str):
            result[item_id] = name
        for child in value.values():
            result.update(_catalog_names(child))
    elif isinstance(value, list):
        for child in value:
            result.update(_catalog_names(child))
    return result


def _ordinary_item(item_id: str, content: str = "英国央行维持利率不变") -> dict:
    return {
        "id": item_id,
        "time": "2026-08-28 13:26:52",
        "channel": [5],
        "important": 1,
        "data": {"content": content, "title": "", "lock": False},
    }


def test_proven_classification_map_matches_official_catalog_fixture() -> None:
    catalog = _catalog_names(_fixture("jin10_classify_catalog.json.fixture"))

    assert PROVEN_CLASSIFICATIONS == {
        item_id: catalog[item_id] for item_id in PROVEN_CLASSIFICATIONS
    }


def test_classification_client_uses_one_joint_official_request_and_preserves_arrays() -> (
    None
):
    session = _Session(_fixture("jin10_classified_flash.json.fixture"))
    client = Jin10ClassificationClient(session=session)

    by_id = client.fetch_by_id()

    assert by_id["20260828132652496800"] == (14, 12, 120, 34, 123, 133)
    assert by_id["20260828132047164800"] == (
        2,
        1,
        13,
        12,
        55,
        26,
        121,
        123,
        127,
    )
    assert by_id["20260828131739624800"] == (2, 1, 3, 96, 38, 121, 136)
    assert 26 not in by_id["20260828131739624800"]

    assert len(session.calls) == 3
    flash_url, request = session.calls[-1]
    assert flash_url.endswith(".z3c.jin10.com/flash")
    assert json.loads(request["params"]["params"]) == {"classify": [12, 26, 33, 35]}
    assert request["headers"]["x-version"] == "1.0"
    assert client.last_window_size == len(
        _fixture("jin10_classified_flash.json.fixture")["data"]
    )
    assert client.last_duplicate_ids == 0


def test_classification_client_records_duplicate_official_ids() -> None:
    payload = _fixture("jin10_classified_flash.json.fixture")
    rows = list(payload["data"])
    rows.append(dict(rows[0]))
    session = _Session({**payload, "data": rows})
    client = Jin10ClassificationClient(session=session)

    by_id = client.fetch_by_id()

    assert len(by_id) == len({str(row["id"]) for row in rows})
    assert client.last_window_size == len(rows)
    assert client.last_duplicate_ids == 1


class _Classifier:
    def __init__(self, by_id: dict[str, tuple[int, ...]]) -> None:
        self.by_id = by_id
        self.calls = 0

    def fetch_by_id(self) -> dict[str, tuple[int, ...]]:
        self.calls += 1
        return self.by_id


def test_crawler_enriches_only_matching_ordinary_ids_and_stages_until_ack(
    monkeypatch,
) -> None:
    first_id = "20260828132652496800"
    second_id = "20260828132652496900"
    classifier = _Classifier({first_id: (14, 12, 120, 34, 123, 133)})
    crawler = Jin10Crawler(classification_client=classifier)
    monkeypatch.setattr(
        crawler,
        "fetch_raw",
        lambda: [_ordinary_item(first_id), _ordinary_item(second_id)],
    )

    batch = crawler.fetch_latest()

    assert batch[0]["classify"] == [14, 12, 120, 34, 123, 133]
    assert "classify" not in batch[1]
    assert crawler.last_id is None
    assert crawler.last_classification_window_size == 1
    assert crawler.last_classification_matches == 1
    assert crawler.last_classification_unmatched == 1
    assert crawler.last_classification_duplicates == 0

    crawler.release(batch)
    replay = crawler.fetch_latest()
    assert [item["id"] for item in replay] == [first_id, second_id]
    assert crawler.last_id is None

    crawler.ack(replay)
    assert crawler.last_id == int(second_id)
    assert crawler.total_fetched == 2


def test_crawler_preserves_official_response_order_while_staged(monkeypatch) -> None:
    older_id = "20260828132652496800"
    newer_id = "20260828132652496900"
    crawler = Jin10Crawler(classification_client=_Classifier({}))
    monkeypatch.setattr(
        crawler,
        "fetch_raw",
        lambda: [_ordinary_item(newer_id), _ordinary_item(older_id)],
    )

    batch = crawler.fetch_latest()
    staged_replay = crawler.fetch_latest()

    assert [item["id"] for item in batch] == [newer_id, older_id]
    assert [item["id"] for item in staged_replay] == [newer_id, older_id]
    crawler.ack(staged_replay)


def test_classification_failure_does_not_block_or_guess_ordinary_items(
    monkeypatch,
) -> None:
    class BrokenClassifier:
        def fetch_by_id(self):
            raise RuntimeError("classification unavailable")

    item_id = "20260828132652496800"
    crawler = Jin10Crawler(classification_client=BrokenClassifier())
    monkeypatch.setattr(crawler, "fetch_raw", lambda: [_ordinary_item(item_id)])

    batch = crawler.fetch_latest()

    assert [item["id"] for item in batch] == [item_id]
    assert "classify" not in batch[0]
    assert crawler.last_classification_matches == 0
    assert "classification unavailable" in crawler.last_classification_error
    crawler.ack(batch)
    assert crawler.last_id == int(item_id)


def test_empty_ordinary_snapshot_does_not_request_classification(monkeypatch) -> None:
    classifier = _Classifier({})
    crawler = Jin10Crawler(classification_client=classifier)
    monkeypatch.setattr(crawler, "fetch_raw", lambda: [])

    batch = crawler.fetch_latest()

    assert batch == []
    assert classifier.calls == 0
    crawler.ack(batch)


def test_classification_enriches_ordinary_window_without_replacing_it(
    monkeypatch,
) -> None:
    fixture = _fixture("jin10_window_overlap_50_31.json.fixture")
    ordinary_ids = set(fixture["ordinary_ids"])
    classified_ids = set(fixture["classified_ids"])
    classified = {item_id: (12,) for item_id in classified_ids}
    crawler = Jin10Crawler(
        include_channels=(5,),
        classification_client=_Classifier(classified),
    )
    monkeypatch.setattr(
        crawler,
        "fetch_raw",
        lambda: [_ordinary_item(item_id) for item_id in fixture["ordinary_ids"]],
    )

    batch = crawler.fetch_latest()

    assert len(ordinary_ids) == 50
    assert len(classified_ids) == 50
    assert len(ordinary_ids & classified_ids) == fixture["expected_overlap"]
    assert {item["id"] for item in batch} == ordinary_ids
    assert {item["id"] for item in batch if "classify" in item} == (
        ordinary_ids & classified_ids
    )
    assert all(item.get("classify") == [12] for item in batch if "classify" in item)
    crawler.ack(batch)


def test_formatter_keeps_classification_out_of_strict_cleaned_payload() -> None:
    item = _ordinary_item("20260828132652496800")
    item["classify"] = [14, 12, 120, 34, 123, 133]

    payload = Jin10Formatter().format_to_standard(item)

    assert set(payload) == set(CLEANED_JSON_KEYS)
    assert "classify" not in payload


def test_formatter_does_not_invent_identity_url_when_official_id_is_missing() -> None:
    for missing_id in (None, "", "  ", "None", "none", "unknown", "null", "nan"):
        item = _ordinary_item("")
        item["id"] = missing_id

        payload = Jin10Formatter().format_to_standard(item)

        assert payload["article_id"] == ""
        assert payload["source_url"] == ""


def test_jin10_adapter_reports_missing_official_identity_as_invalid(
    tmp_path: Path,
    monkeypatch,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    ledger = tmp_path / "events.sqlite3"
    output = tmp_path / "output"
    EventIngress.bootstrap(ledger, history)
    ingress = EventIngress.open(ledger, output)
    adapter = Jin10Adapter(output_dir=str(output), event_ingress=ingress)
    crawler = Jin10Crawler(classification_client=_Classifier({}))
    item = _ordinary_item("")
    item["id"] = None
    monkeypatch.setattr(crawler, "fetch_raw", lambda: [item])

    report = adapter.ingest_flash(crawler, Jin10Formatter(), crawler.fetch_latest())
    ingress.close()

    assert report.skipped_invalid_identity == 1
    assert report.new_events == 0
    assert list(output.glob("JIN10_*.json")) == []


def test_jin10_incremental_path_does_not_hide_missing_identity_after_watermark(
    tmp_path: Path,
    monkeypatch,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    ledger = tmp_path / "events.sqlite3"
    output = tmp_path / "output"
    EventIngress.bootstrap(ledger, history)
    ingress = EventIngress.open(ledger, output)
    adapter = Jin10Adapter(output_dir=str(output), event_ingress=ingress)
    crawler = Jin10Crawler(classification_client=_Classifier({}))
    formatter = Jin10Formatter()

    baseline_item = _ordinary_item("20260828132652496800")
    baseline = adapter.ingest_flash(crawler, formatter, [baseline_item])
    assert baseline.baseline_established is True

    crawler.last_id = int(baseline_item["id"])
    invalid_item = _ordinary_item(None)
    calls = 0

    def fetch_raw():
        nonlocal calls
        calls += 1
        return [invalid_item]

    monkeypatch.setattr(crawler, "fetch_raw", fetch_raw)

    batch = crawler.fetch_latest()
    replay = crawler.fetch_latest()
    report = adapter.ingest_flash(crawler, formatter, batch)
    ingress.close()

    assert batch == [invalid_item]
    assert replay == [invalid_item]
    assert calls == 1
    assert report.skipped_invalid_identity == 1
    assert report.new_events == 0


def test_jin10_adapter_start_resets_session_stats_but_keeps_persistent_baseline(
    tmp_path: Path,
    monkeypatch,
) -> None:
    class FakeCrawler:
        def ack(self, items) -> None:
            self.acked = list(items)

        def release(self, items) -> None:
            self.released = list(items)

    history = tmp_path / "history"
    history.mkdir()
    ledger = tmp_path / "events.sqlite3"
    output = tmp_path / "output"
    EventIngress.bootstrap(ledger, history)
    ingress = EventIngress.open(ledger, output)
    adapter = Jin10Adapter(output_dir=str(output), event_ingress=ingress)
    crawler = FakeCrawler()
    formatter = Jin10Formatter()
    baseline_item = _ordinary_item("20260828132652496800")
    created_item = _ordinary_item("20260828132652496900")

    adapter.ingest_flash(crawler, formatter, [baseline_item])
    adapter.ingest_flash(crawler, formatter, [created_item])
    adapter.ingest_flash(crawler, formatter, [_ordinary_item("")])
    state = adapter.get_state()
    state.last_error = "previous session"
    state.extra["classification_window_size"] = 50
    state.extra["classification_matches"] = 7
    state.extra["classification_unmatched"] = 43
    state.extra["classification_duplicates"] = 2
    state.extra["classification_error"] = "previous classification error"
    state.extra["last_items"] = [{"title": "old", "time": "old"}]
    state.extra["recent_items"] = [{"title": "old", "time": "old"}]
    state.extra["pending_materializations"] = 3
    state.extra["next_run_at"] = "previous schedule"
    monkeypatch.setattr(monitor_adapter_module, "Thread", _IdleThread)

    adapter.start()

    restarted = adapter.get_state()
    assert restarted.items_count == 0
    assert restarted.total_items == 0
    assert restarted.last_error is None
    assert restarted.extra["channel_stats"] == {}
    assert restarted.extra["stream_stats"] == {}
    assert restarted.extra["skipped_invalid_identity"] == 0
    assert restarted.extra["skipped_invalid_content"] == 0
    assert restarted.extra["classification_window_size"] == 0
    assert restarted.extra["classification_matches"] == 0
    assert restarted.extra["classification_unmatched"] == 0
    assert restarted.extra["classification_duplicates"] == 0
    assert restarted.extra["classification_error"] == ""
    assert restarted.extra["last_items"] == []
    assert restarted.extra["recent_items"] == []
    assert restarted.extra["total_fetched"] == 0
    assert restarted.extra["last_id"] is None
    assert restarted.extra["pending_materializations"] == 0
    assert restarted.extra["next_run_at"] is None
    assert ingress.stream_requires_baseline("jin10:flash") is False
    ingress.close()


def test_jin10_adapter_baselines_then_adds_full_namespaced_relations(
    tmp_path: Path,
) -> None:
    class FakeCrawler:
        def __init__(self) -> None:
            self.acked: list[list[dict]] = []
            self.released: list[list[dict]] = []

        def ack(self, items) -> None:
            self.acked.append(list(items))

        def release(self, items) -> None:
            self.released.append(list(items))

    history = tmp_path / "history"
    history.mkdir()
    ledger = tmp_path / "events.sqlite3"
    output = tmp_path / "output"
    EventIngress.bootstrap(ledger, history)
    ingress = EventIngress.open(ledger, output)
    adapter = Jin10Adapter(output_dir=str(output), event_ingress=ingress)
    crawler = FakeCrawler()
    formatter = Jin10Formatter()

    baseline_item = _ordinary_item("20260828132652496800")
    baseline_item["classify"] = [14, 12, 120, 34, 123, 133]
    created_item = _ordinary_item("20260828132517272800", "美元债券市场波动")
    created_item["classify"] = [2, 1, 3, 16, 12, 105, 33, 121, 123, 128, 27]

    baseline = adapter.ingest_flash(crawler, formatter, [baseline_item])
    created = adapter.ingest_flash(crawler, formatter, [created_item])

    assert baseline.baseline_established is True
    assert baseline.new_events == 0
    assert created.new_events == 1
    assert created.added_channels == 12
    assert crawler.released == []
    assert len(crawler.acked) == 2
    assert created.written_paths[0].name == ("JIN10_20260828_20260828132517272800.json")
    payload = json.loads(created.written_paths[0].read_text(encoding="utf-8"))
    assert set(payload) == set(CLEANED_JSON_KEYS)
    assert "classify" not in payload
    assert adapter.get_state().extra["recent_items"] == [
        {"title": payload["title"], "time": payload["publish_time"]}
    ]
    assert adapter.get_state().extra["last_items"] == [
        {"title": payload["title"], "time": payload["publish_time"]}
    ]

    relation_update = dict(created_item)
    relation_update["classify"] = [
        *created_item["classify"],
        55,
        26,
    ]
    routed = adapter.ingest_flash(crawler, formatter, [relation_update])
    ingress.close()

    assert routed.new_events == 0
    assert routed.added_channels == 2
    assert routed.written_paths == ()
    state = adapter.get_state()
    assert state.total_items == 1
    assert state.extra["channel_stats"]["channel:5"] == 1
    assert state.extra["channel_stats"]["classify:12"] == 1
    assert state.extra["channel_stats"]["classify:33"] == 1
    assert state.extra["channel_stats"]["classify:26"] == 1


def test_jin10_baseline_survives_reopen_without_duplicate_materialization(
    tmp_path: Path,
) -> None:
    class FakeCrawler:
        def __init__(self) -> None:
            self.acked: list[list[dict]] = []
            self.released: list[list[dict]] = []

        def ack(self, items) -> None:
            self.acked.append(list(items))

        def release(self, items) -> None:
            self.released.append(list(items))

    history = tmp_path / "history"
    history.mkdir()
    ledger = tmp_path / "events.sqlite3"
    output = tmp_path / "output"
    EventIngress.bootstrap(ledger, history)
    formatter = Jin10Formatter()
    baseline_item = _ordinary_item("20260828132652496800")
    baseline_item["classify"] = [14, 12, 120, 34, 123, 133]
    created_item = _ordinary_item("20260828132652496900", "美元债券市场波动")
    created_item["classify"] = [16, 12, 33]

    first_ingress = EventIngress.open(ledger, output)
    first_adapter = Jin10Adapter(output_dir=str(output), event_ingress=first_ingress)
    baseline = first_adapter.ingest_flash(FakeCrawler(), formatter, [baseline_item])
    created = first_adapter.ingest_flash(FakeCrawler(), formatter, [created_item])
    created_path = created.written_paths[0]
    original_bytes = created_path.read_bytes()
    first_ingress.close()

    assert baseline.baseline_established is True
    assert baseline.new_events == 0
    assert baseline.written_paths == ()
    assert created.new_events == 1

    reopened = EventIngress.open(ledger, output)
    assert reopened.stream_requires_baseline("jin10:flash") is False
    restarted_adapter = Jin10Adapter(output_dir=str(output), event_ingress=reopened)
    duplicate = restarted_adapter.ingest_flash(
        FakeCrawler(),
        formatter,
        [created_item],
    )
    reopened.close()

    assert duplicate.baseline_established is False
    assert duplicate.new_events == 0
    assert duplicate.added_channels == 0
    assert duplicate.revisions == 0
    assert duplicate.written_paths == ()
    assert duplicate.committable is True
    assert restarted_adapter.get_state().total_items == 0
    assert list(output.glob("JIN10_*.json")) == [created_path]
    assert created_path.read_bytes() == original_bytes


def test_jin10_adapter_releases_batch_when_ledger_materialization_fails(
    tmp_path: Path,
) -> None:
    class FailingWriter:
        def write(self, path: Path, payload: dict) -> None:
            del path, payload
            raise OSError("disk unavailable")

    class FakeCrawler:
        def __init__(self) -> None:
            self.acked: list[list[dict]] = []
            self.released: list[list[dict]] = []

        def ack(self, items) -> None:
            self.acked.append(list(items))

        def release(self, items) -> None:
            self.released.append(list(items))

    history = tmp_path / "history"
    history.mkdir()
    ledger = tmp_path / "events.sqlite3"
    output = tmp_path / "output"
    EventIngress.bootstrap(ledger, history)
    ingress = EventIngress.open(ledger, output, writer=FailingWriter())
    adapter = Jin10Adapter(output_dir=str(output), event_ingress=ingress)
    crawler = FakeCrawler()
    formatter = Jin10Formatter()

    baseline_item = _ordinary_item("20260828132652496800")
    adapter.ingest_flash(crawler, formatter, [baseline_item])
    created_item = _ordinary_item("20260828132652496900")
    report = adapter.ingest_flash(crawler, formatter, [created_item])
    ingress.close()

    assert report.committable is False
    assert report.pending_materializations == 1
    assert crawler.acked == [[baseline_item]]
    assert crawler.released == [[created_item]]
    assert adapter.get_state().total_items == 0
    assert list(output.glob("JIN10_*.json")) == []
