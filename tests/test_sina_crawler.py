"""
新浪财经期货爬虫测试
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crawl.sina_crawler import SinaCrawler
from crawl.sina_formatter import SinaFormatter


STANDARD_KEYS = {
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


# ---------------------------------------------------------------------------
# Formatter 单元测试
# ---------------------------------------------------------------------------
class TestSinaFormatter:
    def test_format_article_basic(self):
        article = {
            "article_id": "iniiwzsm1604222",
            "title": "国际分析 | 巴西供给压力叠加政策扰动，原糖重回区间震荡",
            "content": "　　沐甜科技\n　　近期原糖整体维持区间震荡运行。",
            "publish_time": "2026年07月24日 17:41",
            "source": "市场资讯",
            "url": "https://finance.sina.com.cn/money/future/2026-07-24/doc-iniiwzsm1604222.shtml",
            "channel_cid": "56995",
        }
        fmt = SinaFormatter()
        result = fmt.format_article(article)
        assert result["article_id"] == "iniiwzsm1604222"
        assert result["institution"] == "新浪财经"
        assert result["date"] == "2026-07-24"
        assert result["category"] == "期市要闻"
        assert result["content_type"] == "资讯"
        assert "沐甜科技" in result["cleaned_text"]
        assert len(result["content_digest"]) == 40

    def test_format_article_fmnews(self):
        article = {
            "article_id": "abc123",
            "title": "收评|国内期货主力合约涨跌不一",
            "content": "今日收盘...",
            "publish_time": "2026年07月24日 15:11",
            "source": "市场资讯",
            "url": "https://finance.sina.com.cn/money/future/fmnews/2026-07-24/doc-abc123.shtml",
            "channel_cid": "56995",
        }
        fmt = SinaFormatter()
        result = fmt.format_article(article)
        assert result["category"] == "快讯"
        assert result["content_type"] == "快讯"

    def test_format_article_strips_html(self):
        article = {
            "article_id": "x1",
            "title": "<b>标题</b>",
            "content": "<p>正文</p>",
            "publish_time": "",
            "source": "",
            "url": "https://finance.sina.com.cn/money/future/2026-07-24/doc-x1.shtml",
            "channel_cid": "56995",
        }
        fmt = SinaFormatter()
        result = fmt.format_article(article)
        assert "<b>" not in result["title"]
        assert "<p>" not in result["cleaned_text"]

    def test_format_article_forex_channel_has_explicit_category_and_identity(self):
        source_url = (
            "https://finance.sina.com.cn/money/forex/hbfx/2026-08-28/"
            "doc-iniforex1234567.shtml"
        )
        article = {
            "article_id": "iniforex1234567",
            "title": "美元走软，人民币汇率保持稳定",
            "content": "美元指数回落，市场关注美联储政策路径。",
            "publish_time": "2026年08月28日 07:29",
            "source": "新浪财经",
            "url": source_url,
            "channel_cid": "56982",
        }

        result = SinaFormatter().format_article(article)

        assert result["category"] == "外汇"
        assert result["article_id"] == "iniforex1234567"
        assert result["source_url"] == source_url
        assert set(result) == STANDARD_KEYS


# ---------------------------------------------------------------------------
# Crawler 单元测试（mock 网络）
# ---------------------------------------------------------------------------
class TestSinaCrawler:
    LIST_HTML = """
    <html><body>
    <ul class="list_009">
        <li><a href="https://finance.sina.com.cn/money/future/2026-07-24/doc-good1.shtml" target="_blank">好文章1</a><span>(07月24日 17:41)</span></li>
        <li><a href="https://finance.sina.com.cn/money/future/roll/2026-07-24/doc-ad1.shtml" target="_blank">广告1</a><span>(07月24日 17:40)</span></li>
        <li><a href="https://finance.sina.com.cn/money/future/qhhz/2026-07-24/doc-ad2.shtml" target="_blank">广告2</a><span>(07月24日 17:39)</span></li>
        <li><a href="https://finance.sina.com.cn/money/future/2026-07-24/doc-good2.shtml" target="_blank">好文章2</a><span>(07月24日 17:38)</span></li>
    </ul>
    </body></html>
    """

    DETAIL_HTML = """
    <html><body>
    <h1 class="main-title">测试标题</h1>
    <div class="date-source">
        <span class="date">2026年07月24日 17:41</span>
        <span class="source ent-source">市场资讯</span>
    </div>
    <div class="article" id="artibody">
        <p>测试正文第一段。</p>
        <script>alert(1)</script>
        <p>测试正文第二段。</p>
    </div>
    </body></html>
    """

    def _mock_response(self, text: str, status: int = 200):
        resp = MagicMock()
        resp.status_code = status
        resp.content = text.encode("utf-8")
        resp.raise_for_status = MagicMock()
        return resp

    def test_fetch_list_filters_ads_and_seen(self):
        crawler = SinaCrawler()
        mock_resp = self._mock_response(self.LIST_HTML)
        with patch.object(crawler._session, "get", return_value=mock_resp):
            items = crawler.fetch_list(56995, seen_ids={"good2"})

        ids = [i["article_id"] for i in items]
        assert "good1" in ids
        assert "good2" not in ids  # 已存在
        assert "ad1" not in ids
        assert "ad2" not in ids
        assert len(items) == 1

    def test_fetch_detail_parses_content(self):
        crawler = SinaCrawler()
        mock_resp = self._mock_response(self.DETAIL_HTML)
        with patch.object(crawler._session, "get", return_value=mock_resp):
            detail = crawler.fetch_detail(
                "https://finance.sina.com.cn/money/future/2026-07-24/doc-good1.shtml"
            )

        assert detail["title"] == "测试标题"
        assert detail["publish_time"] == "2026年07月24日 17:41"
        assert detail["source"] == "市场资讯"
        assert "测试正文第一段" in detail["content"]
        assert "alert(1)" not in detail["content"]

    def test_fetch_channel_respects_seen_ids(self):
        crawler = SinaCrawler(max_workers=1)

        def fake_get(url, **kwargs):
            if "roll/c/56995" in url:
                return self._mock_response(self.LIST_HTML)
            return self._mock_response(self.DETAIL_HTML)

        with patch.object(crawler._session, "get", side_effect=fake_get):
            articles = crawler.fetch_channel(56995, seen_ids={"good2"})

        ids = [a["article_id"] for a in articles]
        assert "good1" in ids
        assert "good2" not in ids
        assert "ad1" not in ids
        assert "ad2" not in ids

    def test_fetch_forex_channel_keeps_doc_id_channel_and_source_url(self):
        source_url = (
            "https://finance.sina.com.cn/money/forex/hbfx/2026-08-28/"
            "doc-iniforex1234567.shtml"
        )
        list_html = f"""
        <html><body>
        <ul class="list_009">
            <li><a href="{source_url}" target="_blank">美元走软</a><span>(08月28日 07:29)</span></li>
        </ul>
        </body></html>
        """

        crawler = SinaCrawler(max_workers=1)

        def fake_get(url, **kwargs):
            if "roll/c/56982.shtml" in url:
                return self._mock_response(list_html)
            return self._mock_response(self.DETAIL_HTML)

        with patch.object(crawler._session, "get", side_effect=fake_get):
            articles = crawler.fetch_channel(56982)

        assert len(articles) == 1
        article = articles[0]
        assert article["article_id"] == "iniforex1234567"
        assert article["channel_cid"] == "56982"
        assert article["url"] == source_url

        formatted = SinaFormatter().format_article(article)
        assert formatted["source_url"] == source_url

    def test_fetch_channel_marks_detail_failure_incomplete(self):
        crawler = SinaCrawler(max_workers=1)
        list_items = [
            {
                "article_id": "good1",
                "title": "文章1",
                "url": "https://finance.sina.com.cn/doc-good1.shtml",
                "display_time": "08月28日 10:00",
                "channel_cid": "56982",
            },
            {
                "article_id": "good2",
                "title": "文章2",
                "url": "https://finance.sina.com.cn/doc-good2.shtml",
                "display_time": "08月28日 10:01",
                "channel_cid": "56982",
            },
        ]

        with patch.object(
            crawler,
            "fetch_detail",
            side_effect=[
                {"title": "文章1", "content": "正文", "publish_time": "", "source": ""},
                RuntimeError("detail unavailable"),
            ],
        ):
            articles = crawler.fetch_channel(56982, list_items=list_items)

        assert len(articles) == 1
        assert crawler.last_fetch_complete is False
