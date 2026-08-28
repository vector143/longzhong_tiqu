from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from convert.cleaned_converter import CLEANED_JSON_KEYS, CleanedConverter
from crawl import pipeline, worker


def test_incremental_crawl_passes_explicit_cleaned_converter_to_worker(
    monkeypatch,
) -> None:
    cleaned_converter = object()
    captured = {}

    monkeypatch.setattr(
        pipeline,
        "get_article_list",
        lambda *args, **kwargs: {
            "response": {
                "list": [
                    {
                        "articleId": "1",
                        "title": "原油日报",
                        "url": "https://example.test/1",
                    }
                ]
            }
        },
    )

    def fake_worker(
        article_data,
        session,
        output_formats,
        converter,
        delay,
        injected_cleaned_converter,
    ):
        del article_data, session, output_formats, converter, delay
        captured["cleaned_converter"] = injected_cleaned_converter
        return {"articleId": "1"}

    monkeypatch.setattr(pipeline, "crawl_article_worker_async", fake_worker)

    result = pipeline.incremental_crawl(
        keyword="原油",
        existing_ids=set(),
        converter=object(),
        cleaned_converter=cleaned_converter,
        output_formats=["json"],
        max_pages=1,
        delay=0,
    )

    assert result.success_count == 1
    assert captured["cleaned_converter"] is cleaned_converter


def test_worker_uses_explicit_cleaned_converter_without_global_fallback(
    monkeypatch,
    tmp_path: Path,
) -> None:
    class DummyFormatConverter:
        def save_as_json(self, *args, **kwargs):
            del args, kwargs
            return {"local_saved": False, "local_path": None}

    monkeypatch.setattr(
        worker,
        "extract_article_content",
        lambda *args, **kwargs: {
            "html_content": "<p>正文</p>",
            "images_data": [],
        },
    )
    monkeypatch.setattr(
        worker,
        "_get_cleaned_converter",
        lambda: (_ for _ in ()).throw(AssertionError("不应读取全局 converter")),
    )
    monkeypatch.setattr(worker.time, "sleep", lambda _seconds: None)

    result = worker.crawl_article_worker_async(
        {
            "article": {
                "articleId": "1",
                "title": "原油日报",
                "publishTime": "2026-08-28 10:00:00",
                "url": "https://example.test/1",
                "columnName": "原油",
            },
            "index": 1,
            "total": 1,
        },
        session=None,
        output_formats=["json"],
        converter=DummyFormatConverter(),
        delay=0,
        cleaned_converter=CleanedConverter(output_dir=str(tmp_path / "cleaned")),
    )

    assert result is not None
    cleaned_path = Path(result["local_files"]["cleaned"])
    assert cleaned_path.parent == tmp_path / "cleaned"
    payload = json.loads(cleaned_path.read_text(encoding="utf-8"))
    assert tuple(payload) == CLEANED_JSON_KEYS
