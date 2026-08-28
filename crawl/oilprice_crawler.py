"""
OilPrice.com 爬虫

抓取 https://oilprice.com/rss/main，解析后按需抓取详情页正文。
"""

import logging
from typing import Dict, Iterable, List, Optional, Set

from crawl.rss_utils import (
    create_session,
    extract_article_id_from_url,
    fetch_detail,
    infer_category,
    parse_pub_date,
    parse_rss_items,
)

logger = logging.getLogger(__name__)

FEED_URL = "https://oilprice.com/rss/main"
OILPRICE_ENERGY_FEED_URL = "https://oilprice.com/rss/energy"
DETAIL_SELECTORS = ["div#article-content", "article", "div.wysiwyg"]


class OilPriceCrawler:
    """OilPrice.com RSS 爬虫"""

    FEED_URL = FEED_URL
    FEED_NAME = "main"
    INSTITUTION = "OilPrice.com"

    def __init__(self, proxy: Optional[str] = None, max_workers: int = 3):
        self.proxy = proxy
        self.max_workers = max_workers
        self._session = create_session(proxy)
        self._seen_guids: Set[str] = set()
        self._staged_guids: Set[str] = set()

    def fetch_latest(self, max_items: int = 200) -> List[Dict[str, str]]:
        """抓取 RSS；本方法不推进 seen，成功入账后须调用 ack。"""
        logger.info("%s: fetching RSS %s", self.INSTITUTION, self.FEED_URL)
        resp = self._session.get(self.FEED_URL, timeout=30)
        resp.raise_for_status()

        items = parse_rss_items(resp.text, max_items=max_items)
        results: List[Dict[str, str]] = []
        batch_guids: Set[str] = set()

        for item in items:
            guid = item["guid"].strip()
            if not guid:
                continue
            if (
                guid in self._seen_guids
                or guid in self._staged_guids
                or guid in batch_guids
            ):
                continue

            content = fetch_detail(
                self._session,
                item["link"],
                DETAIL_SELECTORS,
            )
            if not content:
                content = item["description"]

            category = infer_category(
                item["title"],
                item["link"],
                item["categories"],
            )
            date, publish_time = parse_pub_date(item["pub_date"])
            article_id = extract_article_id_from_url(item["link"], guid)

            results.append(
                {
                    "article_id": article_id,
                    "title": item["title"],
                    "content": content,
                    "description": item["description"],
                    "date": date,
                    "publish_time": publish_time,
                    "source_url": item["link"],
                    "category": category,
                    "author": item["author"],
                    "institution": self.INSTITUTION,
                    "feed": self.FEED_NAME,
                    "guid": guid,
                }
            )
            batch_guids.add(guid)
            self._staged_guids.add(guid)

        logger.info("%s: fetched %d new articles", self.INSTITUTION, len(results))
        return results

    def ack(self, articles: Iterable[Dict[str, str]]) -> None:
        """在下游事件账本确认成功后提交本批身份。"""
        guids = {self._identity(article) for article in articles}
        guids.discard("")
        guids.intersection_update(self._staged_guids)
        self._seen_guids.update(guids)
        self._staged_guids.difference_update(guids)

    def release(self, articles: Iterable[Dict[str, str]]) -> None:
        """释放入账失败的暂存身份，使其可在下一轮重放。"""
        guids = {self._identity(article) for article in articles}
        guids.discard("")
        self._staged_guids.difference_update(guids)

    @staticmethod
    def _identity(article: Dict[str, str]) -> str:
        """GUID 优先，规范来源 URL 作为缺失 GUID 时的回退。"""
        return str(
            article.get("guid")
            or article.get("source_url")
            or article.get("article_id")
            or ""
        ).strip()

    @property
    def seen_count(self) -> int:
        return len(self._seen_guids)


class OilPriceEnergyCrawler(OilPriceCrawler):
    """OilPrice.com Energy RSS 爬虫。"""

    FEED_URL = OILPRICE_ENERGY_FEED_URL
    FEED_NAME = "energy"
    INSTITUTION = "OilPrice.com Energy"
