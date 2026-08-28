from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crawl.rss_utils import infer_category, parse_pub_date
from crawl.oilprice_crawler import (
    OILPRICE_ENERGY_FEED_URL,
    OilPriceCrawler,
    OilPriceEnergyCrawler,
)
from crawl.oilprice_formatter import OilPriceEnergyFormatter, OilPriceFormatter
from crawl.wsj_crawler import WSJCrawler, WSJ_ECONOMY_FEED_URL, WSJEconomyCrawler
from crawl.wsj_formatter import WSJFormatter, WSJEconomyFormatter


class _FakeResponse:
    def __init__(self, text: str, status_code: int = 200):
        self.text = text
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")



SAMPLE_OILPRICE_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0">
<channel>
  <item>
    <title>Crude Oil Inventories Drop</title>
    <link>https://oilprice.com/Energy/Crude-Oil/article-1</link>
    <guid>oilprice-article-1</guid>
    <pubDate>Fri, 24 Jul 2026 12:00:00 -0500</pubDate>
    <description>Summary here.</description>
  </item>
</channel>
</rss>
"""

SAMPLE_OILPRICE_ENERGY_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0">
<channel>
  <item>
    <title>LNG storage falls ahead of winter</title>
    <link>https://oilprice.com/Latest-Energy-News/World-News/lng-storage.html</link>
    <guid>oilprice-news-energy-0001</guid>
    <pubDate>Fri, 28 Aug 2026 01:00:00 -0500</pubDate>
    <description>LNG summary.</description>
  </item>
</channel>
</rss>
"""

SAMPLE_WSJ_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0">
<channel>
  <item>
    <title>Gold Prices Move Higher</title>
    <link>https://www.wsj.com/finance/commodities-futures/gold</link>
    <guid>WP-WSJ-0001</guid>
    <pubDate>Fri, 24 Jul 2026 22:35:00 GMT</pubDate>
    <description>Gold summary.</description>
    <dc:creator xmlns:dc="http://purl.org/dc/elements/1.1/">John Doe</dc:creator>
  </item>
</channel>
</rss>
"""

SAMPLE_WSJ_ECONOMY_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0">
<channel>
  <item>
    <title>Fed official sees rates staying higher</title>
    <link>https://www.wsj.com/economy/rates/fed-official</link>
    <guid>WP-WSJ-ECONOMY-0001</guid>
    <pubDate>Fri, 28 Aug 2026 00:01:00 GMT</pubDate>
    <description>Economy summary.</description>
  </item>
</channel>
</rss>
"""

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


def test_infer_category_energy():
    assert infer_category("OPEC cuts oil output", "") == "能源化工"
    assert infer_category("Crude prices spike", "") == "能源化工"


def test_infer_category_metals():
    assert infer_category("Gold rises on inflation fears", "") == "贵金属"
    assert infer_category("Copper demand in China", "") == "有色金属"


def test_infer_category_agriculture():
    assert infer_category("Wheat exports from Ukraine", "") == "农产品"


def test_infer_category_geopolitics():
    assert infer_category("Middle East tensions escalate", "") == "地缘政治"


def test_parse_pub_date():
    date, time = parse_pub_date("Fri, 24 Jul 2026 22:35:00 GMT")
    assert date == "2026-07-24"
    assert "2026-07-24" in time



def test_oilprice_crawler_fetch_latest(monkeypatch):
    calls = []

    def fake_get(url, timeout=10):
        calls.append(url)
        if "rss" in url:
            return _FakeResponse(SAMPLE_OILPRICE_RSS)
        return _FakeResponse(
            '<html><div id="article-content" class="wysiwyg clear">Full body</div></html>'
        )

    crawler = OilPriceCrawler()
    monkeypatch.setattr(crawler._session, "get", fake_get)

    articles = crawler.fetch_latest()
    assert len(articles) == 1
    assert articles[0]["title"] == "Crude Oil Inventories Drop"
    assert articles[0]["category"] == "能源化工"
    assert articles[0]["article_id"] == "oilprice-article-1"
    assert crawler.seen_count == 0
    crawler.release(articles)
    replay = crawler.fetch_latest()
    assert replay[0]["guid"] == articles[0]["guid"]
    crawler.ack(replay)
    assert crawler.seen_count == 1


def test_oilprice_energy_crawler_stages_until_ack(monkeypatch):
    calls = []

    def fake_get(url, timeout=10):
        calls.append(url)
        if url == OILPRICE_ENERGY_FEED_URL:
            return _FakeResponse(SAMPLE_OILPRICE_ENERGY_RSS)
        return _FakeResponse(
            '<html><div id="article-content">'
            "Full LNG body with enough detail to represent a public article "
            "without needing any restricted or premium content."
            "</div></html>"
        )

    crawler = OilPriceEnergyCrawler()
    monkeypatch.setattr(crawler._session, "get", fake_get)

    first = crawler.fetch_latest()
    assert calls == [OILPRICE_ENERGY_FEED_URL, first[0]["source_url"]]
    assert crawler.seen_count == 0
    assert first[0]["guid"] == "oilprice-news-energy-0001"
    assert first[0]["feed"] == "energy"
    assert first[0]["content"].startswith("Full LNG body")
    assert crawler.fetch_latest() == []

    crawler.release(first)
    replay = crawler.fetch_latest()
    assert replay[0]["guid"] == first[0]["guid"]
    crawler.ack(replay)
    assert crawler.seen_count == 1
    assert crawler.fetch_latest() == []


def test_oilprice_energy_formatter_uses_guid_and_exact_contract():
    article = {
        "article_id": "url-derived-id",
        "guid": "oilprice-news-energy-0001",
        "title": "LNG storage falls ahead of winter",
        "content": "LNG summary.",
        "date": "2026-08-28",
        "publish_time": "2026-08-28 06:00:00",
        "source_url": "https://oilprice.com/Latest-Energy-News/World-News/lng-storage.html",
        "category": "能源化工",
        "author": "",
    }
    std = OilPriceEnergyFormatter().format_article(article)
    assert set(std) == EXPECTED_CLEANED_KEYS
    assert std["institution"] == "OilPrice.com Energy"
    assert std["article_id"] == "oilprice-news-energy-0001"


def test_oilprice_formatter():
    article = {
        "article_id": "oilprice-article-1",
        "title": "Crude Oil Inventories Drop",
        "content": "Full body",
        "date": "2026-07-24",
        "publish_time": "2026-07-24 17:00:00",
        "source_url": "https://oilprice.com/Energy/Crude-Oil/article-1",
        "category": "能源化工",
        "author": "Author Name",
    }
    fmt = OilPriceFormatter()
    std = fmt.format_article(article)
    assert set(std) == EXPECTED_CLEANED_KEYS
    assert std["institution"] == "OilPrice.com"
    assert std["researchers"] == ["Author Name"]


def test_wsj_crawler_fetch_latest(monkeypatch):
    def fake_get(url, timeout=10):
        return _FakeResponse(SAMPLE_WSJ_RSS)

    crawler = WSJCrawler()
    monkeypatch.setattr(crawler._session, "get", fake_get)

    articles = crawler.fetch_latest()
    assert len(articles) == 1
    assert articles[0]["title"] == "Gold Prices Move Higher"
    assert articles[0]["category"] == "贵金属"
    assert articles[0]["author"] == "John Doe"
    assert crawler.seen_count == 0
    crawler.release(articles)
    replay = crawler.fetch_latest()
    assert replay[0]["guid"] == articles[0]["guid"]
    crawler.ack(replay)
    assert crawler.seen_count == 1


def test_wsj_economy_crawler_stages_until_ack(monkeypatch):
    calls = []

    def fake_get(url, timeout=10):
        calls.append(url)
        return _FakeResponse(SAMPLE_WSJ_ECONOMY_RSS)

    crawler = WSJEconomyCrawler()
    monkeypatch.setattr(crawler._session, "get", fake_get)

    first = crawler.fetch_latest()
    assert calls == [WSJ_ECONOMY_FEED_URL]
    assert crawler.seen_count == 0
    assert first[0]["guid"] == "WP-WSJ-ECONOMY-0001"
    assert first[0]["feed"] == "socialeconomyfeed"
    assert crawler.fetch_latest() == []

    crawler.release(first)
    replay = crawler.fetch_latest()
    assert replay[0]["guid"] == first[0]["guid"]
    crawler.ack(replay)
    assert crawler.seen_count == 1
    assert crawler.fetch_latest() == []


def test_wsj_economy_formatter_uses_guid_and_exact_contract():
    article = {
        "article_id": "url-derived-id",
        "guid": "WP-WSJ-ECONOMY-0001",
        "title": "Fed official sees rates staying higher",
        "content": "Economy summary.",
        "date": "2026-08-28",
        "publish_time": "2026-08-28 00:01:00",
        "source_url": "https://www.wsj.com/economy/rates/fed-official",
        "category": "宏观",
        "author": "",
    }
    std = WSJEconomyFormatter().format_article(article)
    assert set(std) == EXPECTED_CLEANED_KEYS
    assert std["institution"] == "WSJ Economy"
    assert std["article_id"] == "WP-WSJ-ECONOMY-0001"


def test_wsj_formatter():
    article = {
        "article_id": "WP-WSJ-0001",
        "title": "Gold Prices Move Higher",
        "content": "Gold summary.",
        "date": "2026-07-24",
        "publish_time": "2026-07-24 22:35:00",
        "source_url": "https://www.wsj.com/finance/commodities-futures/gold",
        "category": "贵金属",
        "author": "John Doe",
    }
    fmt = WSJFormatter()
    std = fmt.format_article(article)
    assert set(std) == EXPECTED_CLEANED_KEYS
    assert std["institution"] == "WSJ Markets"
    assert std["category"] == "贵金属"
