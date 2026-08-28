"""CleanedConverter 的严格 13 键契约测试。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from convert.cleaned_converter import (
    CLEANED_JSON_KEYS,
    CleanedConverter,
    validate_cleaned_payload,
)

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


def _article(*, tables=None):
    article = {
        "articleId": "33094861",
        "title": "[原油]：聚焦石化行业稳增长方向",
        "publishTime": "2025-12-19 11:22:45",
        "url": "https://www.oilchem.net/example.html",
        "columnName": "相关产品-原油",
        "source": "隆众资讯",
        "content": "导语：国家工信部今年发布的行业数据。",
    }
    if tables is not None:
        article["tables"] = tables
    return article


def _read_result(result):
    assert result.success
    assert result.cleaned_path is not None
    return json.loads(result.cleaned_path.read_text(encoding="utf-8"))


def test_convert_without_tables_emits_exactly_the_13_cleaned_keys(tmp_path):
    converter = CleanedConverter(output_dir=str(tmp_path))

    payload = _read_result(converter.convert(_article()))

    assert set(CLEANED_JSON_KEYS) == EXPECTED_CLEANED_KEYS
    assert set(payload) == EXPECTED_CLEANED_KEYS


def test_convert_with_tables_keeps_markdown_but_not_a_top_level_tables_key(tmp_path):
    tables = [
        [
            ["品种", "价格"],
            ["原油", "80"],
        ]
    ]
    source_path = tmp_path / "raw.json"
    source_path.write_text(
        json.dumps(_article(tables=tables), ensure_ascii=False), encoding="utf-8"
    )
    converter = CleanedConverter(output_dir=str(tmp_path / "cleaned"))

    payload = _read_result(
        converter.convert(_article(tables=tables), source_path=str(source_path))
    )

    assert set(payload) == EXPECTED_CLEANED_KEYS
    assert "tables" not in payload
    assert "## 表格 1" in payload["cleaned_text"]
    assert "【原油】行情如下" in payload["cleaned_text"]
    assert json.loads(source_path.read_text(encoding="utf-8"))["tables"] == tables


def test_validate_cleaned_payload_rejects_extra_top_level_keys():
    payload = {key: None for key in CLEANED_JSON_KEYS}

    with pytest.raises(ValueError, match="额外键.*tables"):
        validate_cleaned_payload({**payload, "tables": []})


def test_validate_cleaned_payload_rejects_missing_top_level_keys():
    payload = {key: None for key in CLEANED_JSON_KEYS}
    payload.pop("article_id")

    with pytest.raises(ValueError, match="缺少键.*article_id"):
        validate_cleaned_payload(payload)
