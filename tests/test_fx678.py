"""
汇通网 FX678 期货快讯爬虫测试
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crawl.fx678_crawler import Fx678Crawler, Fx678ForexCrawler
from crawl.fx678_formatter import Fx678Formatter


# ---------------------------------------------------------------------------
# Formatter 单元测试
# ---------------------------------------------------------------------------
class TestFx678Formatter:
    def test_format_article_basic(self):
        article = {
            "article_id": "202607251049452286",
            "title": "【中方呼吁国际社会合力推动全球能源转型】",
            "content": "中国常驻联合国代表团临时代办孙磊24日在联大...",
            "date": "2026-07-25",
            "publish_time": "2026-07-25 10:49:45",
            "source_url": "https://futures.fx678.com/kx/202607251049452286.html",
            "category": "能源化工",
        }
        fmt = Fx678Formatter()
        result = fmt.format_article(article)
        assert result["article_id"] == "202607251049452286"
        assert result["institution"] == "汇通网"
        assert result["date"] == "2026-07-25"
        assert result["category"] == "能源化工"
        assert result["content_type"] == "快讯"
        assert "中方呼吁" in result["title"]
        assert len(result["content_digest"]) == 40

    def test_format_article_fallback_summary(self):
        article = {
            "article_id": "202607251049452286",
            "title": "【标题】",
            "content": "",
            "summary": "摘要内容",
            "date": "2026-07-25",
            "publish_time": "",
            "source_url": "",
            "category": "资讯",
        }
        fmt = Fx678Formatter()
        result = fmt.format_article(article)
        assert "摘要内容" in result["cleaned_text"]


# ---------------------------------------------------------------------------
# Crawler 单元测试（mock 网络）
# ---------------------------------------------------------------------------
class TestFx678Crawler:
    LIST_HTML = """
    <html><body>
    <ul>
      <li class="kx-news-item">
        <i>10:49:45</i>
        <div class="item3-cont">
          <a href="/kx/202607251049452286.html">
            【中方呼吁国际社会合力推动全球能源转型】
            <br/>
            中国常驻联合国代表团临时代办孙磊24日表示...
          </a>
        </div>
      </li>
      <li class="kx-news-item">
        <i>10:50:00</i>
        <div class="item3-cont">
          <a href="https://rl.fx678.com/id/102022032110000472.html">数据条目</a>
        </div>
      </li>
    </ul>
    </body></html>
    """

    DETAIL_HTML = """
    <html><body>
    <div class="main-html">【中方呼吁国际社会合力推动全球能源转型】
中国常驻联合国代表团临时代办孙磊24日在联大“加速全球能源转型”对话会上表示，能源转型是应对气候变化的核心问题。</div>
    </body></html>
    """

    def _mock_response(self, text: str, status: int = 200):
        resp = MagicMock()
        resp.status_code = status
        resp.text = text
        resp.raise_for_status = MagicMock()
        return resp

    def test_fetch_latest_parses_list_and_detail(self):
        crawler = Fx678Crawler()

        def fake_get(url, **kwargs):
            if "futures.fx678.com/kx" in url and "/kx/" not in url:
                return self._mock_response(self.LIST_HTML)
            return self._mock_response(self.DETAIL_HTML)

        with patch.object(crawler._session, "get", side_effect=fake_get):
            items = crawler.fetch_latest(max_items=10)

        assert len(items) == 1
        item = items[0]
        assert item["article_id"] == "202607251049452286"
        assert "能源转型" in item["title"]
        assert "应对气候变化" in item["content"]
        assert item["publish_time"] == "2026-07-25 10:49:45"
        assert (
            item["source_url"] == "https://futures.fx678.com/kx/202607251049452286.html"
        )
        assert item["institution"] == "汇通网"

    def test_fetch_latest_skips_duplicates(self):
        crawler = Fx678Crawler()
        crawler._seen_ids.add("202607251049452286")

        with patch.object(
            crawler._session, "get", return_value=self._mock_response(self.LIST_HTML)
        ):
            items = crawler.fetch_latest(max_items=10)

        assert len(items) == 0

    def test_build_pub_date_from_article_id(self):
        crawler = Fx678Crawler()
        assert (
            crawler._build_pub_date("202607251049452286", "10:49:45")
            == "2026-07-25 10:49:45"
        )
        assert (
            crawler._build_pub_date("202607251049452286", "") == "2026-07-25 10:49:45"
        )


# ---------------------------------------------------------------------------
# 外汇专栏 crawler 单元测试（mock 网络）
# ---------------------------------------------------------------------------
class TestFx678ForexCrawler:
    LIST_HTML = """
    <html><body>
    <ul class="news-list">
      <li class="news-item">
        <a class="news-link" href="/forex/202608280900001234.html">
          <h3>美元指数等待联储信号</h3>
          <p class="summary">市场关注最新货币政策表态。</p>
        </a>
        <span class="time">2026-08-28 09:00:00</span>
      </li>
      <li class="news-item">
        <a class="news-link" href="/forex/market-outlook.html">
          <h3>欧元区数据发布前瞻</h3>
          <p class="summary">公开 URL 但列表没有原站 ID。</p>
        </a>
        <span class="time">2026-08-28 08:55:00</span>
      </li>
      <li class="news-item vip locked">
        <a class="news-link" href="/forex/202608280800009999.html">
          <h3>VIP 专享外汇策略</h3><span class="vip">VIP</span>
        </a>
        <span class="time">2026-08-28 08:00:00</span>
      </li>
      <li class="news-item">
        <a class="news-link" href="/forex/202608280750008888.html">
          <h3>仅有标题的市场提示</h3>
        </a>
      </li>
      <li class="news-item">
        <a class="news-link" href="/forex/202608280700007777.html">
          <h3>正文为空的文章</h3><p class="summary"></p>
        </a>
      </li>
    </ul>
    </body></html>
    """

    DETAIL_HTML = {
        "https://news.fx678.com/forex/202608280900001234.html": """
        <html><body><article class="article-content">
        <p>美元指数等待联储信号，公开正文包含货币政策和汇率信息。</p>
        </article></body></html>
        """,
        "https://news.fx678.com/forex/market-outlook.html": """
        <html><body><article class="article-content">
        <p>欧元区数据发布前瞻，公开 URL 文章正文可正常读取。</p>
        </article></body></html>
        """,
        "https://news.fx678.com/forex/202608280800009999.html": """
        <html><body><article class="article-content locked">
        <p>登录后查看 VIP 专享内容</p>
        </article></body></html>
        """,
        "https://news.fx678.com/forex/202608280750008888.html": """
        <html><body><article class="article-content"></article></body></html>
        """,
        "https://news.fx678.com/forex/202608280700007777.html": """
        <html><body><article class="article-content"><p></p></article></body></html>
        """,
    }

    def _mock_response(self, text: str, status: int = 200):
        resp = MagicMock()
        resp.status_code = status
        resp.text = text
        resp.raise_for_status = MagicMock()
        return resp

    def test_fetch_latest_only_returns_public_articles(self):
        crawler = Fx678ForexCrawler()

        def fake_get(url, **kwargs):
            del kwargs
            if url == "https://news.fx678.com/column/forex":
                return self._mock_response(self.LIST_HTML)
            return self._mock_response(self.DETAIL_HTML[url])

        with patch.object(crawler._session, "get", side_effect=fake_get):
            items = crawler.fetch_latest(max_items=10)

        assert len(items) == 2
        assert items[0]["article_id"] == "202608280900001234"
        assert items[0]["source_url"] == (
            "https://news.fx678.com/forex/202608280900001234.html"
        )
        assert "货币政策" in items[0]["content"]
        assert items[1]["article_id"] == ""
        assert items[1]["source_url"] == (
            "https://news.fx678.com/forex/market-outlook.html"
        )
        assert "公开 URL" in items[1]["content"]

    def test_fetch_latest_skips_vip_locked_title_only_and_empty(self):
        crawler = Fx678ForexCrawler()

        def fake_get(url, **kwargs):
            del kwargs
            if url == "https://news.fx678.com/column/forex":
                return self._mock_response(self.LIST_HTML)
            return self._mock_response(self.DETAIL_HTML[url])

        with patch.object(crawler._session, "get", side_effect=fake_get):
            items = crawler.fetch_latest(max_items=10)

        titles = [item["title"] for item in items]
        assert "VIP 专享外汇策略" not in titles
        assert "仅有标题的市场提示" not in titles
        assert "正文为空的文章" not in titles
        assert crawler.skipped_counts == {
            "restricted": 1,
            "invalid_identity": 0,
            "invalid_content": 2,
        }

    def test_forex_staged_batch_releases_and_replays_url_fallback(self):
        crawler = Fx678ForexCrawler()

        def fake_get(url, **kwargs):
            del kwargs
            if url == "https://news.fx678.com/column/forex":
                return self._mock_response(self.LIST_HTML)
            return self._mock_response(self.DETAIL_HTML[url])

        with patch.object(crawler._session, "get", side_effect=fake_get):
            first_batch = crawler.fetch_latest(max_items=10)
            assert crawler.seen_count == 0
            assert crawler.pending_count == 2
            crawler.release(first_batch)
            retry_batch = crawler.fetch_latest(max_items=10)
            crawler.ack(retry_batch)

        assert len(retry_batch) == 2
        assert crawler.seen_count == 2
        assert crawler.pending_count == 0

    def test_forex_formatter_uses_forex_category_and_exact_contract(self):
        result = Fx678Formatter().format_forex_article(
            {
                "article_id": "202608280900001234",
                "title": "美元指数等待联储信号",
                "content": "公开正文",
                "date": "2026-08-28",
                "publish_time": "2026-08-28 09:00:00",
                "source_url": "https://news.fx678.com/forex/202608280900001234.html",
            }
        )

        assert set(result) == {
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
        assert result["category"] == "外汇"
        assert result["content_type"] in {"正文", "资讯"}


# ---------------------------------------------------------------------------
# 集成测试（轻量，访问真实网站）
# ---------------------------------------------------------------------------
@pytest.mark.integration
class TestFx678Integration:
    def test_fetch_latest_integration(self):
        crawler = Fx678Crawler()
        items = crawler.fetch_latest(max_items=5)
        assert isinstance(items, list)
        if items:
            assert "article_id" in items[0]
            assert "title" in items[0]
            assert "汇通网" in items[0]["institution"]
