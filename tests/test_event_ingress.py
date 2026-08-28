from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from monitor.event_ingress import (  # noqa: E402
    EventCandidate,
    EventIngress,
    EventMedia,
    InvalidCleanedDataError,
    LedgerCorruptError,
    LedgerNotWritableError,
    StreamBaselineRequiredError,
)


def _payload(
    *,
    article_id: str = "1",
    source_url: str = "https://example.test/article/1",
    title: str = "测试事件",
    body: str = "正文",
    institution: str = "历史源",
) -> dict:
    return {
        "cleaned_text": f"# {title}\n\n{body}",
        "date": "2026-08-28",
        "institution": institution,
        "title": title,
        "period": "d",
        "category": "外汇",
        "researchers": [],
        "content_type": "资讯",
        "source_json_path": "",
        "content_digest": f"digest-{article_id}",
        "publish_time": "2026-08-28 10:00:00",
        "source_url": source_url,
        "article_id": article_id,
    }


def _candidate(
    *,
    source_namespace: str = "source-a",
    event_id: str | None = "1",
    source_url: str | None = "https://example.test/article/1",
    channels: tuple[str, ...] = (),
    media: tuple = (),
    payload: dict | None = None,
    file_prefix: str | None = None,
) -> EventCandidate:
    data = payload or _payload(article_id=event_id or "1", source_url=source_url or "")
    return EventCandidate(
        source_namespace=source_namespace,
        event_id=event_id,
        source_url=source_url,
        source_channels=channels,
        media=media,
        cleaned_data=data,
        file_prefix=file_prefix,
    )


def test_bootstrap_reads_history_without_modifying_it(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    historical_path = history / "WSJ_20260828_1.json"
    historical_payload = _payload(institution="历史源")
    historical_path.write_text(
        json.dumps(
            {**historical_payload, "tables": [{"name": "legacy"}]}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    original_bytes = historical_path.read_bytes()

    db_path = tmp_path / "events.sqlite3"
    report = EventIngress.bootstrap(
        db_path,
        history,
        source_mapping={"历史源": "source-a"},
    )

    assert report.files_scanned == 1
    assert report.events_seeded == 1
    assert historical_path.read_bytes() == original_bytes

    ingress = EventIngress.open(db_path, tmp_path / "output")
    ingress.accept("stream-a", [], baseline=True)
    result = ingress.accept(
        "stream-a",
        [
            _candidate(
                source_namespace="source-a",
                event_id="1",
                channels=("forex-channel",),
            )
        ],
    )
    ingress.close()

    assert result.new_events == 0
    assert result.added_channels == 1
    assert result.written_paths == ()


def test_bootstrap_does_not_infer_namespace_from_filename_or_institution(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    event_id = "event-wscn"
    payload = _payload(
        article_id=event_id,
        source_url=f"https://example.test/{event_id}",
        institution="华尔街见闻",
    )
    historical_path = history / f"WSCN_20260828_{event_id}.json"
    historical_path.write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    db_path = tmp_path / "events.sqlite3"
    report = EventIngress.bootstrap(db_path, history)

    assert report.events_seeded == 0
    assert report.skipped_invalid_identity == 1


def test_stream_baseline_seeds_identity_and_routes_without_materializing(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"

    ingress = EventIngress.open(db_path, output)
    candidate = _candidate(
        source_namespace="wallstreetcn",
        event_id="3156392",
        channels=("global-channel", "forex-channel"),
    )
    baseline = ingress.accept("wscn:forex", [candidate], baseline=True)
    ingress.close()

    assert baseline.baseline_established is True
    assert baseline.stream_observations == 0
    assert baseline.new_events == 0
    assert baseline.added_channels == 0
    assert baseline.written_paths == ()
    assert list(output.glob("*.json")) == []

    reopened = EventIngress.open(db_path, output)
    duplicate = reopened.accept("wscn:forex", [candidate])
    reopened.close()

    assert duplicate.new_events == 0
    assert duplicate.added_channels == 0
    assert duplicate.written_paths == ()
    assert list(output.glob("*.json")) == []


def test_stream_baseline_skips_title_only_content_instead_of_freezing_identity(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"
    title_only = _candidate(payload=_payload(body=""))

    with EventIngress.open(db_path, output) as ingress:
        baseline = ingress.accept(
            "source-a:news",
            [title_only],
            baseline=True,
        )
        created = ingress.accept("source-a:news", [_candidate()])

    assert baseline.skipped_invalid_content == 1
    assert baseline.baseline_events_seeded == 0
    assert created.new_events == 1
    assert len(created.written_paths) == 1


def test_incomplete_poll_does_not_establish_stream_baseline(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)

    with EventIngress.open(db_path, tmp_path / "output") as ingress:
        report = ingress.accept(
            "wscn:forex",
            [_candidate()],
            baseline=True,
            poll_complete=False,
        )

        assert report.committable is False
        assert report.baseline_established is False
        with pytest.raises(StreamBaselineRequiredError):
            ingress.accept("wscn:forex", [_candidate()])


def test_failed_baseline_is_atomic_and_can_be_retried(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)

    with EventIngress.open(db_path, tmp_path / "output") as ingress:
        with pytest.raises(TypeError):
            ingress.accept(
                "wscn:forex",
                [_candidate(media=(object(),))],
                baseline=True,
            )

        retry = ingress.accept("wscn:forex", [_candidate()], baseline=True)

    assert retry.baseline_established is True
    assert retry.baseline_events_seeded == 1
    assert retry.written_paths == ()


def test_title_only_content_is_skipped_without_reserving_event(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    payload = _payload()
    payload["cleaned_text"] = "# 测试事件"

    with EventIngress.open(db_path, tmp_path / "output") as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        report = ingress.accept(
            "source-a:news",
            [_candidate(payload=payload)],
        )

    assert report.stream_observations == 1
    assert report.skipped_invalid_content == 1
    assert report.new_events == 0
    assert report.written_paths == ()
    assert report.committable is True


def test_public_media_makes_title_only_event_valid_and_is_idempotent(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    payload = _payload()
    payload["cleaned_text"] = "# 测试事件"
    media = (EventMedia("image", "https://example.test/chart.png", "供需图"),)
    candidate = _candidate(payload=payload, media=media)

    with EventIngress.open(db_path, tmp_path / "output") as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        first = ingress.accept("source-a:news", [candidate])
        duplicate = ingress.accept("source-a:news", [candidate])

    assert first.new_events == 1
    assert first.added_media == 1
    assert duplicate.new_events == 0
    assert duplicate.added_media == 0
    assert duplicate.written_paths == ()


def test_non_public_media_url_does_not_make_title_only_event_valid(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    payload = _payload(body="")
    candidate = _candidate(
        payload=payload,
        media=(EventMedia("image", "file:///tmp/private.png", ""),),
    )

    with EventIngress.open(db_path, tmp_path / "output") as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        report = ingress.accept("source-a:news", [candidate])

    assert report.skipped_invalid_content == 1
    assert report.added_media == 0
    assert report.written_paths == ()


def test_new_event_uses_explicit_prefix_and_compact_date(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"

    with EventIngress.open(db_path, output) as ingress:
        ingress.accept("wscn:forex", [], baseline=True)
        report = ingress.accept(
            "wscn:forex",
            [
                _candidate(
                    source_namespace="wallstreetcn",
                    event_id="3156392",
                    file_prefix="WSCN_",
                )
            ],
        )

    assert report.written_paths == (output / "WSCN_20260828_3156392.json",)


def test_writer_failure_keeps_pending_and_reports_uncommittable(
    tmp_path: Path,
) -> None:
    class FailingWriter:
        def write(self, path: Path, payload: dict) -> None:
            raise OSError("disk unavailable")

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)

    with EventIngress.open(
        db_path,
        tmp_path / "output",
        writer=FailingWriter(),
    ) as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        report = ingress.accept("source-a:news", [_candidate()])

    assert report.new_events == 0
    assert report.pending_materializations == 1
    assert report.committable is False
    assert report.errors == ("source-a/1: disk unavailable",)
    assert report.written_paths == ()


def test_reconcile_counts_first_successful_materialization_once(tmp_path: Path) -> None:
    class FailingWriter:
        def write(self, path: Path, payload: dict) -> None:
            raise OSError("disk unavailable")

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"

    with EventIngress.open(db_path, output, writer=FailingWriter()) as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        failed = ingress.accept("source-a:news", [_candidate()])
    with EventIngress.open(db_path, output) as ingress:
        recovered = ingress.reconcile()
        repeated = ingress.reconcile()

    assert failed.new_events == 0
    assert recovered.new_events == 1
    assert recovered.pending_materializations == 0
    assert recovered.committable is True
    assert repeated.new_events == 0
    assert repeated.written_paths == ()


def test_reconcile_missing_pending_payload_is_uncommittable(tmp_path: Path) -> None:
    class FailingWriter:
        def write(self, path: Path, payload: dict) -> None:
            raise OSError("disk unavailable")

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"

    with EventIngress.open(db_path, output, writer=FailingWriter()) as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        failed = ingress.accept("source-a:news", [_candidate()])
    failed.pending_paths[0].unlink()

    with EventIngress.open(db_path, output) as ingress:
        report = ingress.reconcile()

    assert report.pending_materializations == 1
    assert report.errors == ("pending 载荷缺失或不匹配: source-a/1",)
    assert report.committable is False


def test_content_revision_atomically_updates_same_path_without_new_event(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"
    revised_payload = _payload(body="修订后的正文")

    with EventIngress.open(db_path, output) as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        created = ingress.accept("source-a:news", [_candidate()])
        revised = ingress.accept(
            "source-a:news",
            [_candidate(payload=revised_payload)],
        )

    assert created.new_events == 1
    assert revised.new_events == 0
    assert revised.revisions == 1
    assert revised.written_paths == created.written_paths
    stored = json.loads(created.written_paths[0].read_text(encoding="utf-8"))
    assert stored["cleaned_text"] == "# 测试事件\n\n修订后的正文"


def test_relation_only_update_does_not_rewrite_cleaned_file(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"

    with EventIngress.open(db_path, output) as ingress:
        ingress.accept("wscn:global", [], baseline=True)
        created = ingress.accept(
            "wscn:global",
            [_candidate(channels=("global-channel",))],
        )
        original_bytes = created.written_paths[0].read_bytes()
        routed = ingress.accept(
            "wscn:global",
            [
                _candidate(
                    channels=("global-channel", "forex-channel"),
                    media=(
                        EventMedia(
                            "image",
                            "https://example.test/chart.png",
                            "外汇图",
                        ),
                    ),
                )
            ],
        )

    assert routed.new_events == 0
    assert routed.added_channels == 1
    assert routed.added_media == 1
    assert routed.written_paths == ()
    assert created.written_paths[0].read_bytes() == original_bytes


def test_same_source_event_observed_in_two_channels_is_materialized_once(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)

    with EventIngress.open(db_path, tmp_path / "output") as ingress:
        ingress.accept("wscn:combined", [], baseline=True)
        report = ingress.accept(
            "wscn:combined",
            [
                _candidate(
                    source_namespace="wallstreetcn",
                    channels=("global-channel",),
                ),
                _candidate(
                    source_namespace="wallstreetcn",
                    channels=("forex-channel",),
                ),
            ],
        )

    assert report.stream_observations == 2
    assert report.new_events == 1
    assert report.added_channels == 2
    assert report.duplicates == 1
    assert len(report.written_paths) == 1


def test_same_id_in_different_source_namespaces_remains_distinct(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)

    with EventIngress.open(db_path, tmp_path / "output") as ingress:
        ingress.accept("combined", [], baseline=True)
        report = ingress.accept(
            "combined",
            [
                _candidate(source_namespace="wallstreetcn"),
                _candidate(source_namespace="wsj"),
            ],
        )

    assert report.new_events == 2
    assert report.duplicates == 0
    assert len(report.written_paths) == 2


def test_canonical_url_is_used_only_when_stable_id_is_missing(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)

    with EventIngress.open(db_path, tmp_path / "output") as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        report = ingress.accept(
            "source-a:news",
            [
                _candidate(
                    event_id=None,
                    source_url="HTTPS://Example.Test/article/1/?b=2&utm_source=x&a=1",
                ),
                _candidate(
                    event_id=None,
                    source_url="https://example.test/article/1?a=1&b=2#fragment",
                ),
            ],
        )

    assert report.new_events == 1
    assert report.duplicates == 1
    assert report.events[0].identity.event_id == (
        "https://example.test/article/1?a=1&b=2"
    )


def test_distinct_event_ids_cannot_collapse_to_the_same_content_path(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"

    with EventIngress.open(db_path, output) as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        report = ingress.accept(
            "source-a:news",
            [
                _candidate(
                    event_id="a/b",
                    source_url="https://example.test/a/slash/b",
                    payload=_payload(
                        article_id="a/b",
                        source_url="https://example.test/a/slash/b",
                    ),
                ),
                _candidate(
                    event_id="a-b",
                    source_url="https://example.test/a-dash-b",
                    payload=_payload(
                        article_id="a-b",
                        source_url="https://example.test/a-dash-b",
                    ),
                ),
            ],
        )

    assert report.new_events == 2
    assert len(set(report.written_paths)) == 2
    assert len(list(output.glob("*.json"))) == 2


def test_bootstrap_seeded_history_is_never_rewritten_by_revision(
    tmp_path: Path,
) -> None:
    history = tmp_path / "history"
    history.mkdir()
    historical_path = history / "legacy.json"
    historical_path.write_text(
        json.dumps(_payload(body="历史正文"), ensure_ascii=False),
        encoding="utf-8",
    )
    original_bytes = historical_path.read_bytes()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(
        db_path,
        history,
        source_mapping={"历史源": "source-a"},
    )

    with EventIngress.open(db_path, tmp_path / "output") as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        report = ingress.accept(
            "source-a:news",
            [
                _candidate(
                    channels=("forex",),
                    payload=_payload(body="新的正文修订"),
                )
            ],
        )

    assert report.new_events == 0
    assert report.revisions == 0
    assert report.added_channels == 1
    assert report.written_paths == ()
    assert historical_path.read_bytes() == original_bytes


def test_corrupt_ledger_fails_closed_without_replacing_original(tmp_path: Path) -> None:
    db_path = tmp_path / "events.sqlite3"
    original_bytes = b"not-a-sqlite-ledger"
    db_path.write_bytes(original_bytes)

    with pytest.raises(LedgerCorruptError):
        EventIngress.open(db_path, tmp_path / "output")

    assert db_path.read_bytes() == original_bytes


def test_read_only_ledger_is_rejected_before_source_writes(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    db_path.chmod(0o444)

    with pytest.raises(LedgerNotWritableError):
        EventIngress.open(db_path, tmp_path / "output")


def test_concurrent_observations_keep_one_persistent_event(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"
    with EventIngress.open(db_path, output) as ingress:
        ingress.accept("source-a:news", [], baseline=True)

    def observe():
        with EventIngress.open(db_path, output) as ingress:
            return ingress.accept("source-a:news", [_candidate()])

    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = list(pool.map(lambda _: observe(), range(2)))

    assert sum(report.new_events for report in reports) == 1
    assert len(list(output.glob("*.json"))) == 1


def test_future_write_rejects_any_fourteenth_cleaned_key(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    payload = {**_payload(), "source_channels": ["forex"]}

    with EventIngress.open(db_path, tmp_path / "output") as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        with pytest.raises(InvalidCleanedDataError):
            ingress.accept(
                "source-a:news",
                [_candidate(payload=payload)],
            )


def test_repeated_baseline_call_is_idempotent_not_a_normal_poll(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"
    second = _candidate(event_id="2", payload=_payload(article_id="2"))

    with EventIngress.open(db_path, output) as ingress:
        first = ingress.accept("source-a:news", [_candidate()], baseline=True)
        repeated = ingress.accept("source-a:news", [second], baseline=True)
        normal = ingress.accept("source-a:news", [second])

    assert first.baseline_established is True
    assert repeated.baseline_established is False
    assert repeated.stream_observations == 0
    assert repeated.new_events == 0
    assert repeated.written_paths == ()
    assert normal.new_events == 1


def test_concurrent_first_baselines_are_idempotent(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"

    def establish():
        with EventIngress.open(db_path, output) as ingress:
            return ingress.accept(
                "source-a:news",
                [_candidate()],
                baseline=True,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = list(pool.map(lambda _: establish(), range(2)))

    assert sum(report.baseline_established for report in reports) == 1
    assert all(report.new_events == 0 for report in reports)
    assert list(output.glob("*.json")) == []


def test_same_process_retry_counts_first_materialization_once(tmp_path: Path) -> None:
    class ToggleWriter:
        failing = True

        def write(self, path: Path, payload: dict) -> None:
            if self.failing:
                raise OSError("disk unavailable")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    writer = ToggleWriter()

    with EventIngress.open(db_path, tmp_path / "output", writer=writer) as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        failed = ingress.accept("source-a:news", [_candidate()])
        writer.failing = False
        recovered = ingress.accept("source-a:news", [_candidate()])
        repeated = ingress.accept("source-a:news", [_candidate()])

    assert failed.new_events == 0
    assert recovered.new_events == 1
    assert recovered.committable is True
    assert repeated.new_events == 0


def test_reconcile_rejects_tampered_pending_payload_digest(tmp_path: Path) -> None:
    class FailingWriter:
        def write(self, path: Path, payload: dict) -> None:
            raise OSError("disk unavailable")

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"
    with EventIngress.open(db_path, output, writer=FailingWriter()) as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        failed = ingress.accept("source-a:news", [_candidate()])

    spool = failed.pending_paths[0]
    envelope = json.loads(spool.read_text(encoding="utf-8"))
    envelope["cleaned_data"] = _payload(body="被篡改的正文")
    spool.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")

    with EventIngress.open(db_path, output) as ingress:
        report = ingress.reconcile()

    assert report.committable is False
    assert report.pending_materializations == 1
    assert report.written_paths == ()
    assert report.errors == ("pending 载荷缺失或不匹配: source-a/1",)


def test_reconcile_can_be_scoped_to_one_source_namespace(tmp_path: Path) -> None:
    class FailingWriter:
        def write(self, path: Path, payload: dict) -> None:
            raise OSError("disk unavailable")

    history = tmp_path / "history"
    history.mkdir()
    db_path = tmp_path / "events.sqlite3"
    EventIngress.bootstrap(db_path, history)
    output = tmp_path / "output"
    with EventIngress.open(db_path, output, writer=FailingWriter()) as ingress:
        ingress.accept("source-a:news", [], baseline=True)
        ingress.accept("source-b:news", [], baseline=True)
        ingress.accept("source-a:news", [_candidate()])
        ingress.accept(
            "source-b:news",
            [
                _candidate(
                    source_namespace="source-b",
                    event_id="2",
                    payload=_payload(article_id="2"),
                )
            ],
        )

    with EventIngress.open(db_path, output) as ingress:
        recovered = ingress.reconcile(source_namespace="source-a")
        remaining = ingress.reconcile(source_namespace="source-b")

    assert recovered.new_events == 1
    assert len(recovered.written_paths) == 1
    assert remaining.new_events == 1
    assert len(remaining.written_paths) == 1
