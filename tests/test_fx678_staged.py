"""FX678 crawler staged fetch/ack contract tests."""

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crawl.fx678_crawler import Fx678Crawler


LIST_HTML = """
<html><body>
<ul>
  <li class="kx-news-item">
    <i>10:49:45</i>
    <a href="/kx/202607251049452286.html">
      【外汇市场消息】<br/>美元指数窄幅震荡，市场等待央行讲话。
    </a>
  </li>
</ul>
</body></html>
"""

DETAIL_HTML = """
<html><body>
<div class="main-html">美元指数窄幅震荡，市场等待央行讲话。公开正文可供事件入口处理。</div>
</body></html>
"""


def _response(text: str) -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.text = text
    response.raise_for_status = MagicMock()
    return response


def _crawler() -> Fx678Crawler:
    crawler = Fx678Crawler()

    def fake_get(url: str, **kwargs):
        del kwargs
        if "futures.fx678.com/kx" in url and "/kx/" not in url:
            return _response(LIST_HTML)
        return _response(DETAIL_HTML)

    crawler._session.get = MagicMock(side_effect=fake_get)
    return crawler


def test_staged_fetch_does_not_advance_seen_until_commit():
    crawler = _crawler()

    batch = crawler.fetch_latest(max_items=10)

    assert [item["article_id"] for item in batch] == ["202607251049452286"]
    assert crawler.seen_count == 0
    assert crawler.pending_count == 1

    crawler.ack(batch)

    assert crawler.seen_count == 1
    assert crawler.pending_count == 0
    assert crawler.fetch_latest(max_items=10) == []


def test_staged_batch_can_be_released_and_replayed_after_ledger_failure():
    crawler = _crawler()

    first_batch = crawler.fetch_latest(max_items=10)
    crawler.release(first_batch)

    retry_batch = crawler.fetch_latest(max_items=10)

    assert [item["article_id"] for item in retry_batch] == ["202607251049452286"]
    assert crawler.seen_count == 0
    crawler.ack(retry_batch)
    assert crawler.seen_count == 1


def test_multi_page_partial_fetch_is_marked_incomplete():
    crawler = Fx678Crawler(pages=2)
    crawler._fetch_list_page = MagicMock(
        side_effect=[
            [
                {
                    "article_id": "202607251049452286",
                    "source_url": "https://futures.fx678.com/kx/202607251049452286.html",
                }
            ],
            RuntimeError("page unavailable"),
        ]
    )

    batch = crawler.fetch_latest(max_items=10)

    assert len(batch) == 1
    assert crawler.last_poll_complete is False
