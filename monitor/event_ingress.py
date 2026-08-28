"""持久化资讯事件的深模块 seam。

本模块把来源内事件身份、频道/媒体关系、启动基线和 cleaned 文件写入
收敛到一个公开接口。SQLite 账本只保存轻量元数据；正文在文件系统中以
pending outbox 暂存，以便在进程中断后协调未完成写入。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from convert import CLEANED_JSON_KEYS, validate_cleaned_payload

SCHEMA_VERSION = "1"
_INVALID_ID_VALUES = {"", "unknown", "none", "null", "nan"}


class EventIngressError(RuntimeError):
    """EventIngress 的基类异常。"""


class LedgerNotInitializedError(EventIngressError):
    """账本不存在、未完成 bootstrap 或 schema 不完整。"""


class LedgerCorruptError(EventIngressError):
    """SQLite 完整性检查失败。"""


class LedgerNotWritableError(EventIngressError):
    """账本无法以读写模式打开。"""


class LedgerAlreadyExistsError(EventIngressError):
    """bootstrap 默认不覆盖既有账本。"""


class BootstrapError(EventIngressError):
    """历史文件 bootstrap 失败。"""


class StreamBaselineRequiredError(EventIngressError):
    """采集流尚未建立启动基线。"""


class InvalidEventIdentityError(EventIngressError):
    """事件没有稳定 ID/GUID 或可规范化 URL。"""


class InvalidCleanedDataError(EventIngressError):
    """cleaned payload 不是严格 13 键。"""


class ContentPathConflictError(EventIngressError):
    """未由账本确认的既有路径不能被覆盖。"""


class CleanedWriter(Protocol):
    """cleaned 文件 writer 的公开接口。"""

    def write(self, path: Path, payload: Mapping[str, Any]) -> None:
        """将 payload 原子写到 path。"""


class AtomicJsonWriter:
    """默认的同目录暂存、fsync、replace writer。"""

    def write(self, path: Path, payload: Mapping[str, Any]) -> None:
        _write_json_atomically(path, payload)


@dataclass(frozen=True)
class EventMedia:
    """来源媒体的轻量公开引用。"""

    media_type: str
    public_url: str = ""
    remark: str = ""


@dataclass(frozen=True)
class EventIdentity:
    """来源命名空间内的稳定事件身份。"""

    source_namespace: str
    event_id: str


@dataclass(frozen=True)
class EventCandidate:
    """adapter 送入 EventIngress 的一次事件观察。"""

    source_namespace: str
    event_id: Optional[str]
    cleaned_data: Mapping[str, Any]
    source_channels: Sequence[Any] = ()
    media: Sequence[Any] = ()
    source_url: Optional[str] = None
    file_prefix: Optional[str] = None

    @classmethod
    def from_source(
        cls,
        source_namespace: str,
        cleaned_data: Mapping[str, Any],
        *,
        stable_id: Optional[Any] = None,
        source_url: Optional[str] = None,
        source_channels: Sequence[Any] = (),
        media: Sequence[Any] = (),
        file_prefix: Optional[str] = None,
    ) -> "EventCandidate":
        """从来源 raw identity 创建候选；缺 ID 时保留 URL fallback 机会。"""

        return cls(
            source_namespace=source_namespace,
            event_id=None if stable_id is None else str(stable_id),
            cleaned_data=cleaned_data,
            source_channels=source_channels,
            media=media,
            source_url=source_url,
            file_prefix=file_prefix,
        )


@dataclass(frozen=True)
class EventResult:
    """单个候选在本次 accept 中的结果。"""

    identity: EventIdentity
    path: Path
    new_event: bool = False
    revision: bool = False
    materialized: bool = False
    pending: bool = False
    added_channels: tuple[str, ...] = ()
    added_media: tuple[EventMedia, ...] = ()


@dataclass(frozen=True)
class BatchReport:
    """accept/reconcile 的可观察结果。"""

    stream_observations: int = 0
    new_events: int = 0
    added_channels: int = 0
    added_media: int = 0
    revisions: int = 0
    duplicates: int = 0
    skipped_invalid_identity: int = 0
    skipped_invalid_content: int = 0
    pending_materializations: int = 0
    baseline_established: bool = False
    baseline_events_seeded: int = 0
    written_paths: tuple[Path, ...] = ()
    pending_paths: tuple[Path, ...] = ()
    events: tuple[EventResult, ...] = ()
    errors: tuple[str, ...] = ()
    committable: bool = True


@dataclass(frozen=True)
class BootstrapReport:
    """显式历史 bootstrap 的结果。"""

    files_scanned: int
    events_seeded: int
    duplicates: int = 0
    skipped_files: int = 0
    skipped_invalid_identity: int = 0
    ledger_path: Optional[Path] = None


_SCHEMA = """
CREATE TABLE metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE events (
    source_namespace TEXT NOT NULL,
    event_id TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    payload_digest TEXT NOT NULL,
    materialized_payload_digest TEXT,
    content_path TEXT NOT NULL,
    pending_path TEXT,
    baseline_seeded INTEGER NOT NULL DEFAULT 0 CHECK (baseline_seeded IN (0, 1)),
    materialization_state TEXT NOT NULL CHECK (
        materialization_state IN ('pending', 'materialized')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source_namespace, event_id)
);

CREATE TABLE event_channels (
    source_namespace TEXT NOT NULL,
    event_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    PRIMARY KEY (source_namespace, event_id, channel),
    FOREIGN KEY (source_namespace, event_id)
        REFERENCES events(source_namespace, event_id)
);

CREATE TABLE event_media (
    source_namespace TEXT NOT NULL,
    event_id TEXT NOT NULL,
    media_type TEXT NOT NULL,
    public_url TEXT NOT NULL DEFAULT '',
    remark TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (source_namespace, event_id, media_type, public_url, remark),
    FOREIGN KEY (source_namespace, event_id)
        REFERENCES events(source_namespace, event_id)
);

CREATE TABLE streams (
    stream_id TEXT PRIMARY KEY,
    established_at TEXT NOT NULL
);

CREATE INDEX events_pending_idx
    ON events(materialization_state, pending_path);
"""


def canonicalize_url(url: Optional[str]) -> Optional[str]:
    """规范化可用于事件身份 fallback 的 HTTP(S) URL。"""

    if url is None:
        return None
    value = str(url).strip()
    if not value:
        return None
    parsed = urlsplit(value)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        return None
    try:
        hostname = parsed.hostname.lower()
        port = parsed.port
    except ValueError:
        return None
    netloc = hostname
    if ":" in hostname and not hostname.startswith("["):
        netloc = f"[{hostname}]"
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        netloc = f"{netloc}:{port}"
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    query_pairs = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.casefold() not in {"spm", "from", "source"}
        and not key.casefold().startswith("utm_")
    ]
    query = urlencode(sorted(query_pairs), doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def resolve_event_id(
    stable_id: Optional[Any], source_url: Optional[str]
) -> Optional[str]:
    """优先返回原站稳定 ID，缺失时返回 canonical URL。"""

    if stable_id is not None:
        value = str(stable_id).strip()
        if value.casefold() not in _INVALID_ID_VALUES:
            return value
    return canonicalize_url(source_url)


class EventIngress:
    """封装事件账本、持久 baseline、原子文件和 pending 协调。"""

    def __init__(
        self,
        connection: sqlite3.Connection,
        db_path: Path,
        output_dir: Path,
        writer: CleanedWriter,
    ) -> None:
        self._connection = connection
        self.db_path = db_path
        self.output_dir = output_dir
        self.writer = writer
        self._lock = threading.RLock()
        self._closed = False

    @classmethod
    def bootstrap(
        cls,
        db_path: os.PathLike[str] | str,
        cleaned_root: os.PathLike[str] | str,
        source_mapping: Optional[
            Mapping[str, str] | Callable[[Path, Mapping[str, Any]], Optional[str]]
        ] = None,
    ) -> BootstrapReport:
        """只读扫描历史 cleaned，并原子创建一个 initialized ledger。"""

        target = Path(db_path).expanduser().resolve()
        root = Path(cleaned_root).expanduser().resolve()
        if not root.is_dir():
            raise BootstrapError(f"历史 cleaned 目录不存在: {root}")
        if target.exists():
            raise LedgerAlreadyExistsError(f"账本已存在: {target}")
        _check_parent_writable(target)

        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
        )
        os.close(fd)
        temp_path = Path(temp_name)
        files_scanned = 0
        seeded = 0
        duplicates = 0
        skipped_files = 0
        skipped_identity = 0
        connection: Optional[sqlite3.Connection] = None
        try:
            connection = sqlite3.connect(str(temp_path), timeout=5)
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA synchronous = FULL")
            connection.executescript(_SCHEMA)
            connection.executemany(
                "INSERT INTO metadata(key, value) VALUES (?, ?)",
                (("schema_version", SCHEMA_VERSION), ("initialized", "1")),
            )
            connection.commit()

            for path in sorted(root.rglob("*.json")):
                files_scanned += 1
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(payload, Mapping):
                        raise ValueError("JSON 顶层不是对象")
                except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
                    skipped_files += 1
                    continue

                namespace = _historical_namespace(path, payload, source_mapping)
                if not namespace:
                    skipped_identity += 1
                    continue
                source_url = str(payload.get("source_url") or "").strip()
                event_id = resolve_event_id(payload.get("article_id"), source_url)
                if not event_id:
                    skipped_identity += 1
                    continue
                payload_digest = _payload_digest(payload)
                now = _now()
                try:
                    cursor = connection.execute(
                        """
                        INSERT INTO events(
                            source_namespace, event_id, source_url,
                            payload_digest, materialized_payload_digest,
                            content_path, pending_path, baseline_seeded,
                            materialization_state, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, NULL, 1, 'materialized', ?, ?)
                        ON CONFLICT(source_namespace, event_id) DO NOTHING
                        """,
                        (
                            namespace,
                            event_id,
                            source_url,
                            payload_digest,
                            payload_digest,
                            str(path.resolve()),
                            now,
                            now,
                        ),
                    )
                    if cursor.rowcount == 0:
                        duplicates += 1
                    else:
                        seeded += 1
                except sqlite3.DatabaseError as exc:
                    raise BootstrapError(f"写入 bootstrap 账本失败: {exc}") from exc
            connection.commit()
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise BootstrapError(f"新账本完整性检查失败: {integrity}")
            connection.close()
            connection = None
            with open(temp_path, "rb") as temp_file:
                os.fsync(temp_file.fileno())
            try:
                os.link(temp_path, target)
            except FileExistsError as exc:
                raise LedgerAlreadyExistsError(f"账本已存在: {target}") from exc
            temp_path.unlink()
            _fsync_directory(target.parent)
            return BootstrapReport(
                files_scanned=files_scanned,
                events_seeded=seeded,
                duplicates=duplicates,
                skipped_files=skipped_files,
                skipped_invalid_identity=skipped_identity,
                ledger_path=target,
            )
        except EventIngressError:
            raise
        except (OSError, sqlite3.DatabaseError) as exc:
            raise BootstrapError(f"bootstrap 失败: {exc}") from exc
        finally:
            if connection is not None:
                connection.close()
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass

    @classmethod
    def open(
        cls,
        db_path: os.PathLike[str] | str,
        output_dir: Optional[os.PathLike[str] | str] = None,
        writer: Optional[CleanedWriter] = None,
        *,
        require_initialized: bool = True,
    ) -> "EventIngress":
        """严格读写打开账本；不会隐式创建或扫描历史目录。"""

        path = Path(db_path).expanduser().resolve()
        if not path.exists():
            raise LedgerNotInitializedError(f"账本不存在，请先显式 bootstrap: {path}")
        if path.is_dir():
            raise LedgerNotWritableError(f"账本路径是目录: {path}")
        if not _mode_has_write_bit(path):
            raise LedgerNotWritableError(f"账本文件不可写: {path}")

        connection: Optional[sqlite3.Connection] = None
        try:
            connection = sqlite3.connect(
                f"file:{path.as_posix()}?mode=rw",
                uri=True,
                timeout=5,
                check_same_thread=False,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise LedgerCorruptError(f"账本完整性检查失败: {integrity}")
            if require_initialized:
                _assert_initialized(connection)
            _probe_writable(connection)
        except LedgerCorruptError:
            if connection is not None:
                connection.close()
            raise
        except LedgerNotInitializedError:
            if connection is not None:
                connection.close()
            raise
        except sqlite3.DatabaseError as exc:
            try:
                connection.close()
            except Exception:
                pass
            if "not a database" in str(exc).lower() or "malformed" in str(exc).lower():
                raise LedgerCorruptError(f"账本损坏: {path}") from exc
            raise LedgerNotWritableError(f"账本无法读写: {path}: {exc}") from exc

        root = Path(output_dir).expanduser().resolve() if output_dir else path.parent
        root.mkdir(parents=True, exist_ok=True)
        return cls(connection, path, root, writer or AtomicJsonWriter())

    def accept(
        self,
        stream_id: str,
        candidates: Iterable[EventCandidate],
        *,
        baseline: bool = False,
        poll_complete: bool = True,
    ) -> BatchReport:
        """接收一个采集流批次，并在需要时原子物化 cleaned。"""

        self._ensure_open()
        normalized_stream = str(stream_id).strip()
        if not normalized_stream:
            raise ValueError("stream_id 不能为空")
        items = list(candidates)
        if baseline and not poll_complete:
            return BatchReport(committable=False)
        with self._lock:
            if baseline:
                if self._stream_exists(normalized_stream):
                    return BatchReport()
                return self._seed_baseline(normalized_stream, items)
            if not self._stream_exists(normalized_stream):
                raise StreamBaselineRequiredError(
                    f"采集流尚未建立启动基线: {normalized_stream}"
                )

            valid: list[EventCandidate] = []
            skipped_identity = 0
            skipped_content = 0
            for candidate in items:
                normalized = self._normalize_candidate(candidate)
                if normalized is None:
                    skipped_identity += 1
                elif not _has_public_content(normalized):
                    skipped_content += 1
                else:
                    valid.append(normalized)
            coalesced = self._coalesce(valid)
            reserved = self._reserve(coalesced)

            report = BatchReport(
                stream_observations=len(items),
                skipped_invalid_identity=skipped_identity,
                skipped_invalid_content=skipped_content,
                duplicates=max(0, len(valid) - len(coalesced)),
                committable=poll_complete,
            )
            return self._materialize_reserved(reserved, report)

    def reconcile(self, *, source_namespace: Optional[str] = None) -> BatchReport:
        """协调 ledger 中 pending 事件，可限制在单一来源命名空间。"""

        self._ensure_open()
        namespace = None
        if source_namespace is not None:
            namespace = str(source_namespace).strip()
            if not namespace:
                raise ValueError("source_namespace 不能为空")
        with self._lock:
            query = """
                    SELECT source_namespace, event_id, payload_digest,
                           materialized_payload_digest, content_path, pending_path,
                           baseline_seeded
                    FROM events
                    WHERE materialization_state = 'pending'
                    """
            parameters: tuple[str, ...] = ()
            if namespace is not None:
                query += " AND source_namespace = ?"
                parameters = (namespace,)
            query += " ORDER BY source_namespace, event_id"
            rows = self._connection.execute(query, parameters).fetchall()
            events: list[EventResult] = []
            written: list[Path] = []
            pending: list[Path] = []
            errors: list[str] = []
            new_events = 0
            revisions = 0
            for row in rows:
                identity = EventIdentity(row["source_namespace"], row["event_id"])
                target = Path(row["content_path"])
                spool = Path(row["pending_path"]) if row["pending_path"] else None
                payload = self._load_pending_payload(
                    spool,
                    identity,
                    expected_digest=row["payload_digest"],
                    expected_content_path=target,
                )
                if payload is None and target.exists():
                    try:
                        target_payload = json.loads(target.read_text(encoding="utf-8"))
                        if not isinstance(target_payload, Mapping):
                            raise ValueError("pending target 顶层不是对象")
                        _validate_cleaned_data(target_payload)
                        if _payload_digest(target_payload) == row["payload_digest"]:
                            payload = target_payload
                    except (
                        OSError,
                        UnicodeError,
                        json.JSONDecodeError,
                        ValueError,
                        InvalidCleanedDataError,
                    ):
                        payload = None
                if payload is None:
                    message = (
                        "pending 载荷缺失或不匹配: "
                        f"{identity.source_namespace}/{identity.event_id}"
                    )
                    errors.append(message)
                    if spool:
                        pending.append(spool)
                    continue
                try:
                    self._call_writer(target, payload)
                    first_materialization = row["materialized_payload_digest"] is None
                    mark_state = self._mark_materialized(
                        identity, row["payload_digest"]
                    )
                    if mark_state == "conflict":
                        raise EventIngressError("pending 版本已被更新，保留待协调状态")
                    if spool:
                        _unlink_quietly(spool)
                    written.append(target)
                    if (
                        mark_state == "transitioned"
                        and first_materialization
                        and not row["baseline_seeded"]
                    ):
                        new_events += 1
                    elif mark_state == "transitioned" and not first_materialization:
                        revisions += 1
                    events.append(
                        EventResult(
                            identity=identity,
                            path=target,
                            new_event=(
                                first_materialization
                                and not row["baseline_seeded"]
                                and mark_state == "transitioned"
                            ),
                            revision=(
                                not first_materialization
                                and mark_state == "transitioned"
                            ),
                            materialized=True,
                        )
                    )
                except Exception as exc:
                    errors.append(
                        f"{identity.source_namespace}/{identity.event_id}: {exc}"
                    )
                    if spool:
                        pending.append(spool)

            remaining = self._pending_count(source_namespace=namespace)
            return BatchReport(
                new_events=new_events,
                revisions=revisions,
                pending_materializations=remaining,
                written_paths=tuple(written),
                pending_paths=tuple(pending),
                events=tuple(events),
                errors=tuple(errors),
                committable=remaining == 0 and not errors,
            )

    def close(self) -> None:
        """关闭当前连接。"""

        if not self._closed:
            self._connection.close()
            self._closed = True

    def __enter__(self) -> "EventIngress":
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb
        self.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise EventIngressError("EventIngress 已关闭")

    def _stream_exists(self, stream_id: str) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM streams WHERE stream_id = ?", (stream_id,)
        ).fetchone()
        return row is not None

    def stream_requires_baseline(self, stream_id: str) -> bool:
        """返回采集流是否尚未完成持久启动基线。"""

        self._ensure_open()
        normalized = str(stream_id).strip()
        if not normalized:
            raise ValueError("stream_id 不能为空")
        with self._lock:
            return not self._stream_exists(normalized)

    def _seed_baseline(
        self, stream_id: str, candidates: Sequence[EventCandidate]
    ) -> BatchReport:
        """首次 stream 快照只登记身份/关系，不生成正文或会话新增数。"""

        skipped_identity = 0
        skipped_content = 0
        normalized: list[EventCandidate] = []
        for candidate in candidates:
            normalized_candidate = self._normalize_candidate(candidate)
            if normalized_candidate is None:
                skipped_identity += 1
                continue
            if not _has_public_content(normalized_candidate):
                skipped_content += 1
                continue
            normalized.append(normalized_candidate)

        self._connection.execute("BEGIN IMMEDIATE")
        seeded = 0
        try:
            stream_insert = self._connection.execute(
                "INSERT OR IGNORE INTO streams(stream_id, established_at) VALUES (?, ?)",
                (stream_id, _now()),
            )
            if stream_insert.rowcount == 0:
                self._connection.commit()
                return BatchReport()
            for candidate in self._coalesce(normalized):
                identity = EventIdentity(
                    candidate.source_namespace, candidate.event_id or ""
                )
                row = self._connection.execute(
                    """
                    SELECT content_path, materialization_state
                    FROM events
                    WHERE source_namespace = ? AND event_id = ?
                    """,
                    (identity.source_namespace, identity.event_id),
                ).fetchone()
                if row is None:
                    path = self._content_path(
                        identity, candidate.cleaned_data, candidate.file_prefix
                    )
                    self._connection.execute(
                        """
                        INSERT INTO events(
                            source_namespace, event_id, source_url,
                            payload_digest, materialized_payload_digest,
                            content_path, pending_path, baseline_seeded,
                            materialization_state, created_at, updated_at
                        ) VALUES (?, ?, ?, '', NULL, ?, NULL, 1, 'materialized', ?, ?)
                        """,
                        (
                            identity.source_namespace,
                            identity.event_id,
                            candidate.source_url or "",
                            str(path),
                            _now(),
                            _now(),
                        ),
                    )
                    seeded += 1
                self._insert_channels(identity, candidate.source_channels)
                self._insert_media(identity, candidate.media)
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        return BatchReport(
            skipped_invalid_identity=skipped_identity,
            skipped_invalid_content=skipped_content,
            baseline_established=True,
            # These are deliberately informational; baseline does not count as
            # current-session content or routing increments.
            baseline_events_seeded=seeded,
        )

    def _normalize_candidate(
        self, candidate: EventCandidate
    ) -> Optional[EventCandidate]:
        if not isinstance(candidate, EventCandidate):
            raise TypeError("candidates 必须是 EventCandidate")
        namespace = str(candidate.source_namespace or "").strip()
        data = candidate.cleaned_data
        source_url = candidate.source_url or (
            data.get("source_url") if isinstance(data, Mapping) else None
        )
        event_id = resolve_event_id(candidate.event_id, source_url)
        if not namespace or not event_id:
            return None
        _validate_cleaned_data(data)
        channels = _normalize_channels(candidate.source_channels)
        media = _normalize_media(candidate.media)
        return EventCandidate(
            source_namespace=namespace,
            event_id=event_id,
            cleaned_data=dict(data),
            source_channels=channels,
            media=media,
            source_url=str(source_url or "").strip(),
            file_prefix=str(candidate.file_prefix or "").strip() or None,
        )

    @staticmethod
    def _coalesce(candidates: Sequence[EventCandidate]) -> list[EventCandidate]:
        by_identity: dict[tuple[str, str], EventCandidate] = {}
        for candidate in candidates:
            assert candidate.event_id is not None
            key = (candidate.source_namespace, candidate.event_id)
            previous = by_identity.get(key)
            if previous is None:
                by_identity[key] = candidate
                continue
            channels = tuple(
                sorted(set(previous.source_channels) | set(candidate.source_channels))
            )
            media = _normalize_media(tuple(previous.media) + tuple(candidate.media))
            by_identity[key] = EventCandidate(
                source_namespace=candidate.source_namespace,
                event_id=candidate.event_id,
                cleaned_data=dict(candidate.cleaned_data),
                source_channels=channels,
                media=media,
                source_url=candidate.source_url or previous.source_url,
                file_prefix=candidate.file_prefix or previous.file_prefix,
            )
        return list(by_identity.values())

    def _reserve(self, candidates: Sequence[EventCandidate]) -> list[dict[str, Any]]:
        if not candidates:
            return []
        self._connection.execute("BEGIN IMMEDIATE")
        reserved: list[dict[str, Any]] = []
        try:
            for candidate in candidates:
                identity = EventIdentity(
                    candidate.source_namespace, candidate.event_id or ""
                )
                payload_digest = _payload_digest(candidate.cleaned_data)
                source_url = (
                    candidate.source_url
                    or str(candidate.cleaned_data.get("source_url") or "").strip()
                )
                row = self._connection.execute(
                    """
                    SELECT payload_digest, materialized_payload_digest,
                           content_path, pending_path, materialization_state,
                           baseline_seeded
                    FROM events
                    WHERE source_namespace = ? AND event_id = ?
                    """,
                    (identity.source_namespace, identity.event_id),
                ).fetchone()
                now = _now()
                pending_path = self._pending_path(identity)
                if row is None:
                    path = self._content_path(
                        identity, candidate.cleaned_data, candidate.file_prefix
                    )
                    if path.exists():
                        raise ContentPathConflictError(
                            f"路径已存在但账本无记录: {path}"
                        )
                    self._connection.execute(
                        """
                        INSERT INTO events(
                            source_namespace, event_id, source_url,
                            payload_digest, materialized_payload_digest,
                            content_path, pending_path, materialization_state,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, NULL, ?, ?, 'pending', ?, ?)
                        """,
                        (
                            identity.source_namespace,
                            identity.event_id,
                            source_url,
                            payload_digest,
                            str(path),
                            str(pending_path),
                            now,
                            now,
                        ),
                    )
                    needs_write = True
                    is_new = True
                    is_revision = False
                else:
                    path = Path(row["content_path"])
                    immutable_seed = bool(row["baseline_seeded"])
                    is_new = (
                        not immutable_seed
                        and row["materialized_payload_digest"] is None
                    )
                    is_revision = not immutable_seed and (
                        row["materialized_payload_digest"] is not None
                        and row["materialized_payload_digest"] != payload_digest
                    )
                    needs_write = not immutable_seed and (
                        row["materialized_payload_digest"] != payload_digest
                        or row["materialization_state"] == "pending"
                        or not path.exists()
                    )
                    if needs_write:
                        self._connection.execute(
                            """
                            UPDATE events
                            SET source_url = ?, payload_digest = ?,
                                pending_path = ?,
                                materialization_state = 'pending',
                                updated_at = ?
                            WHERE source_namespace = ? AND event_id = ?
                            """,
                            (
                                source_url,
                                payload_digest,
                                str(pending_path),
                                now,
                                identity.source_namespace,
                                identity.event_id,
                            ),
                        )
                if needs_write:
                    _write_json_atomically(
                        pending_path,
                        {
                            "source_namespace": identity.source_namespace,
                            "event_id": identity.event_id,
                            "content_path": str(path),
                            "payload_digest": payload_digest,
                            "cleaned_data": dict(candidate.cleaned_data),
                        },
                    )
                added_channels = self._insert_channels(
                    identity, candidate.source_channels
                )
                added_media = self._insert_media(identity, candidate.media)
                reserved.append(
                    {
                        "candidate": candidate,
                        "identity": identity,
                        "path": path,
                        "payload_digest": payload_digest,
                        "needs_write": needs_write,
                        "new_event": is_new,
                        "revision": is_revision,
                        "added_channels": added_channels,
                        "added_media": added_media,
                    }
                )
            self._connection.commit()
            return reserved
        except Exception:
            self._connection.rollback()
            raise

    def _insert_channels(
        self, identity: EventIdentity, channels: Sequence[str]
    ) -> tuple[str, ...]:
        added: list[str] = []
        for channel in channels:
            cursor = self._connection.execute(
                """
                INSERT OR IGNORE INTO event_channels(
                    source_namespace, event_id, channel
                ) VALUES (?, ?, ?)
                """,
                (identity.source_namespace, identity.event_id, channel),
            )
            if cursor.rowcount == 1:
                added.append(channel)
        return tuple(added)

    def _insert_media(
        self, identity: EventIdentity, media: Sequence[EventMedia]
    ) -> tuple[EventMedia, ...]:
        added: list[EventMedia] = []
        for ref in media:
            cursor = self._connection.execute(
                """
                INSERT OR IGNORE INTO event_media(
                    source_namespace, event_id, media_type, public_url, remark
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    identity.source_namespace,
                    identity.event_id,
                    ref.media_type,
                    ref.public_url,
                    ref.remark,
                ),
            )
            if cursor.rowcount == 1:
                added.append(ref)
        return tuple(added)

    def _materialize_reserved(
        self, reserved: Sequence[dict[str, Any]], report: BatchReport
    ) -> BatchReport:
        events: list[EventResult] = []
        written: list[Path] = []
        pending: list[Path] = []
        errors: list[str] = list(report.errors)
        new_events = 0
        revisions = 0
        for item in reserved:
            identity: EventIdentity = item["identity"]
            path: Path = item["path"]
            candidate: EventCandidate = item["candidate"]
            if not item["needs_write"]:
                events.append(
                    EventResult(
                        identity=identity,
                        path=path,
                        added_channels=item["added_channels"],
                        added_media=item["added_media"],
                    )
                )
                continue
            spool = self._pending_path(identity)
            try:
                self._call_writer(path, candidate.cleaned_data)
                mark_state = self._mark_materialized(identity, item["payload_digest"])
                if mark_state == "conflict":
                    raise EventIngressError("事件版本已被其他写入更新，保留 pending")
                _unlink_quietly(spool)
                written.append(path)
                first = bool(item["new_event"]) and mark_state == "transitioned"
                revision = bool(item["revision"]) and mark_state == "transitioned"
                if first:
                    new_events += 1
                elif revision:
                    revisions += 1
                events.append(
                    EventResult(
                        identity=identity,
                        path=path,
                        new_event=first,
                        revision=revision,
                        materialized=True,
                        added_channels=item["added_channels"],
                        added_media=item["added_media"],
                    )
                )
            except Exception as exc:
                pending.append(spool)
                errors.append(f"{identity.source_namespace}/{identity.event_id}: {exc}")
                events.append(
                    EventResult(
                        identity=identity,
                        path=path,
                        new_event=bool(item["new_event"]),
                        revision=bool(item["revision"]),
                        pending=True,
                        added_channels=item["added_channels"],
                        added_media=item["added_media"],
                    )
                )

        source_namespaces = {item["identity"].source_namespace for item in reserved}
        remaining = sum(
            self._pending_count(source_namespace=namespace)
            for namespace in source_namespaces
        )
        return BatchReport(
            stream_observations=report.stream_observations,
            new_events=new_events,
            added_channels=sum(len(event.added_channels) for event in events),
            added_media=sum(len(event.added_media) for event in events),
            revisions=revisions,
            duplicates=report.duplicates,
            skipped_invalid_identity=report.skipped_invalid_identity,
            skipped_invalid_content=report.skipped_invalid_content,
            pending_materializations=remaining,
            baseline_established=report.baseline_established,
            baseline_events_seeded=report.baseline_events_seeded,
            written_paths=tuple(written),
            pending_paths=tuple(pending),
            events=tuple(events),
            errors=tuple(errors),
            committable=report.committable and not pending and not errors,
        )

    def _content_path(
        self,
        identity: EventIdentity,
        payload: Mapping[str, Any],
        file_prefix: Optional[str] = None,
    ) -> Path:
        source = _safe_component(file_prefix or identity.source_namespace).rstrip("_")
        raw_date = str(payload.get("date") or "")
        compact_date = re.sub(r"[^0-9]", "", raw_date)
        date = compact_date if len(compact_date) == 8 else _safe_component(raw_date)
        event_id = _event_path_component(identity.event_id)
        return self.output_dir / f"{source}_{date}_{event_id}.json"

    def _pending_path(self, identity: EventIdentity) -> Path:
        token = hashlib.sha256(
            f"{identity.source_namespace}\0{identity.event_id}".encode("utf-8")
        ).hexdigest()
        return self.output_dir / ".event_ingress_pending" / f"{token}.json"

    def _mark_materialized(self, identity: EventIdentity, digest: str) -> str:
        """提交一个 pending 版本，并区分并发下的三种结果。

        ``transitioned`` 表示本次调用完成了 pending -> materialized；
        ``already`` 表示另一个调用已经提交了完全相同的版本；
        ``conflict`` 表示账本中的当前版本已经变化。显式区分 ``already``
        很重要：重试应保持幂等，而并发报告不能把同一事件统计两次。
        """
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = self._connection.execute(
                """
                SELECT payload_digest, materialized_payload_digest,
                       materialization_state
                FROM events
                WHERE source_namespace = ? AND event_id = ?
                """,
                (identity.source_namespace, identity.event_id),
            ).fetchone()
            if row is None or row["payload_digest"] != digest:
                self._connection.rollback()
                return "conflict"
            if (
                row["materialization_state"] == "materialized"
                and row["materialized_payload_digest"] == digest
            ):
                self._connection.rollback()
                return "already"

            self._connection.execute(
                """
                UPDATE events
                SET materialized_payload_digest = ?,
                    materialization_state = 'materialized',
                    pending_path = NULL,
                    updated_at = ?
                WHERE source_namespace = ? AND event_id = ?
                  AND payload_digest = ?
                """,
                (
                    digest,
                    _now(),
                    identity.source_namespace,
                    identity.event_id,
                    digest,
                ),
            )
            self._connection.commit()
            return "transitioned"
        except Exception:
            self._connection.rollback()
            raise

    def _pending_count(self, *, source_namespace: Optional[str] = None) -> int:
        query = "SELECT COUNT(*) FROM events WHERE materialization_state = 'pending'"
        parameters: tuple[str, ...] = ()
        if source_namespace is not None:
            query += " AND source_namespace = ?"
            parameters = (source_namespace,)
        return int(self._connection.execute(query, parameters).fetchone()[0])

    def _load_pending_payload(
        self,
        spool: Optional[Path],
        identity: EventIdentity,
        *,
        expected_digest: Optional[str] = None,
        expected_content_path: Optional[Path] = None,
    ) -> Optional[Mapping[str, Any]]:
        if spool is None or not spool.exists():
            return None
        try:
            envelope = json.loads(spool.read_text(encoding="utf-8"))
            if (
                envelope.get("source_namespace") != identity.source_namespace
                or envelope.get("event_id") != identity.event_id
            ):
                return None
            envelope_digest = str(envelope.get("payload_digest") or "").strip()
            if expected_digest is not None and envelope_digest != expected_digest:
                return None
            if expected_content_path is not None:
                envelope_path = str(envelope.get("content_path") or "")
                if envelope_path != str(expected_content_path):
                    return None
            payload = envelope.get("cleaned_data")
            if not isinstance(payload, Mapping):
                return None
            _validate_cleaned_data(payload)
            if (
                expected_digest is not None
                and _payload_digest(payload) != expected_digest
            ):
                return None
            return payload
        except (
            OSError,
            UnicodeError,
            json.JSONDecodeError,
            AttributeError,
            InvalidCleanedDataError,
        ):
            return None

    def _call_writer(self, path: Path, payload: Mapping[str, Any]) -> None:
        writer = self.writer
        if hasattr(writer, "write"):
            writer.write(path, payload)
        elif callable(writer):
            writer(path, payload)  # type: ignore[misc]
        else:
            raise TypeError("writer 必须实现 write(path, payload)")


def _historical_namespace(
    path: Path,
    payload: Mapping[str, Any],
    source_mapping: Optional[
        Mapping[str, str] | Callable[[Path, Mapping[str, Any]], Optional[str]]
    ],
) -> Optional[str]:
    if callable(source_mapping):
        value = source_mapping(path, payload)
        return str(value).strip() if value else None
    if not source_mapping:
        return None
    institution = str(payload.get("institution") or "").strip()
    value = source_mapping.get(institution)
    return str(value).strip() if value else None


def _validate_cleaned_data(payload: Mapping[str, Any]) -> None:
    if not isinstance(payload, Mapping):
        raise InvalidCleanedDataError("cleaned payload 必须是对象")
    materialized = dict(payload)
    try:
        validate_cleaned_payload(materialized)
    except ValueError as exc:
        raise InvalidCleanedDataError(str(exc)) from exc
    try:
        json.dumps(materialized, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise InvalidCleanedDataError(
            f"cleaned payload 不可 JSON 序列化: {exc}"
        ) from exc


def _payload_digest(payload: Mapping[str, Any]) -> str:
    subset = {key: payload[key] for key in sorted(CLEANED_JSON_KEYS) if key in payload}
    encoded = json.dumps(
        subset,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _normalize_channels(values: Sequence[Any]) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, (str, bytes)):
        values = (values,)
    return tuple(sorted({str(value).strip() for value in values if str(value).strip()}))


def _normalize_media(values: Sequence[Any]) -> tuple[EventMedia, ...]:
    normalized: set[tuple[str, str, str]] = set()
    for value in values or ():
        if isinstance(value, EventMedia):
            media = value
        elif isinstance(value, Mapping):
            media = EventMedia(
                media_type=str(value.get("media_type") or "").strip(),
                public_url=str(value.get("public_url") or "").strip(),
                remark=str(value.get("remark") or "").strip(),
            )
        else:
            raise TypeError("media 必须是 EventMedia 或 mapping")
        media_type = str(media.media_type or "").strip()
        public_url = _public_http_url(media.public_url)
        remark = str(media.remark or "").strip()
        if not media_type or not (public_url or remark):
            continue
        normalized.add((media_type, public_url, remark))
    return tuple(EventMedia(*entry) for entry in sorted(normalized))


def _public_http_url(value: Any) -> str:
    """只保留无需本地文件或凭据即可访问的 HTTP(S) 媒体引用。"""

    url = str(value or "").strip()
    if not url:
        return ""
    parsed = urlsplit(url)
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return ""
    try:
        parsed.port
    except ValueError:
        return ""
    return url


def _has_public_content(candidate: EventCandidate) -> bool:
    for media in candidate.media:
        if isinstance(media, EventMedia) and (media.public_url or media.remark):
            return True

    text = str(candidate.cleaned_data.get("cleaned_text") or "").strip()
    if not text:
        return False
    title = str(candidate.cleaned_data.get("title") or "").strip()
    lines = text.splitlines()
    first = lines[0].strip().lstrip("#").strip() if lines else ""
    if lines and (lines[0].lstrip().startswith("#") or (title and first == title)):
        return bool("\n".join(lines[1:]).strip())
    return not title or text != title


def _safe_component(value: str) -> str:
    component = re.sub(r"[^0-9A-Za-z._-]+", "-", str(value).strip())
    component = component.strip(".-")
    return component or "unknown"


def _event_path_component(value: str) -> str:
    """保留简单原站 ID；任何有损清洗都改用完整摘要避免路径碰撞。"""

    original = str(value).strip()
    component = _safe_component(original)
    if component != original or len(component) > 96:
        return hashlib.sha256(original.encode("utf-8")).hexdigest()
    return component


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _mode_has_write_bit(path: Path) -> bool:
    try:
        return bool(stat.S_IMODE(path.stat().st_mode) & 0o222)
    except OSError:
        return False


def _check_parent_writable(path: Path) -> None:
    parent = path.parent
    if parent.exists() and not _mode_has_write_bit(parent):
        raise LedgerNotWritableError(f"账本目录不可写: {parent}")


def _assert_initialized(connection: sqlite3.Connection) -> None:
    try:
        required_columns = {
            "metadata": {"key", "value"},
            "events": {
                "source_namespace",
                "event_id",
                "source_url",
                "payload_digest",
                "materialized_payload_digest",
                "content_path",
                "pending_path",
                "baseline_seeded",
                "materialization_state",
                "created_at",
                "updated_at",
            },
            "event_channels": {"source_namespace", "event_id", "channel"},
            "event_media": {
                "source_namespace",
                "event_id",
                "media_type",
                "public_url",
                "remark",
            },
            "streams": {"stream_id", "established_at"},
        }
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        tables = {row[0] for row in rows}
        if not set(required_columns).issubset(tables):
            raise LedgerNotInitializedError("账本未完成 bootstrap")
        for table, columns in required_columns.items():
            actual_columns = {
                row[1] for row in connection.execute(f"PRAGMA table_info({table})")
            }
            if not columns.issubset(actual_columns):
                missing = ", ".join(sorted(columns - actual_columns))
                raise LedgerNotInitializedError(f"账本表 {table} 缺少列: {missing}")
        values = dict(connection.execute("SELECT key, value FROM metadata"))
        if (
            values.get("initialized") != "1"
            or values.get("schema_version") != SCHEMA_VERSION
        ):
            raise LedgerNotInitializedError("账本初始化标记或 schema 版本无效")
    except sqlite3.DatabaseError as exc:
        raise LedgerCorruptError(f"账本 schema 无法读取: {exc}") from exc


def _probe_writable(connection: sqlite3.Connection) -> None:
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.rollback()
    except sqlite3.DatabaseError as exc:
        raise LedgerNotWritableError(f"账本不可写: {exc}") from exc


def _write_json_atomically(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp_path, path)
        _fsync_directory(path.parent)
    except Exception:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
        raise


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
