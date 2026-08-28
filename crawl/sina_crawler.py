"""
新浪财经期货频道爬虫

抓取 `roll/c/{cid}.shtml` 列表及文章详情页，输出标准字段。
"""

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional, Set

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

ROLL_LIST_URL = "https://finance.sina.com.cn/roll/c/{cid}.shtml"
LIST_ITEM_RE = re.compile(
    r'<li><a href="([^"]+)"[^>]*>([^<]+)</a><span>\(([^)]+)\)</span></li>'
)
DOC_ID_RE = re.compile(r"doc-([a-zA-Z0-9]+)\.shtml")
DATE_RE = re.compile(r"/(\d{4}-\d{2}-\d{2})/")

# 明确过滤掉的广告/软文目录
AD_PATHS = ("/future/roll/", "/future/qhhz/")

MAX_RETRIES = 3
RETRY_BACKOFF = 1.0


class SinaCrawler:
    """新浪财经期货频道爬虫"""

    def __init__(
        self,
        max_workers: int = 5,
        detail_delay: float = 0.0,
    ):
        self.max_workers = max_workers
        self.detail_delay = detail_delay
        self.last_fetch_complete = True
        self._session = requests.Session()
        self._session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": "https://finance.sina.com.cn/",
            }
        )

    # ------------------------------------------------------------------
    # 通用请求
    # ------------------------------------------------------------------
    def _request(self, url: str) -> str:
        """发送 GET 请求并返回解码后的 HTML"""
        last_exc: Optional[Exception] = None
        for attempt in range(MAX_RETRIES):
            try:
                resp = self._session.get(url, timeout=30)
                resp.raise_for_status()
                return _decode_html(resp.content)
            except requests.HTTPError as e:
                # 404 等客户端错误不需要重试
                if e.response is not None and e.response.status_code == 404:
                    raise
                last_exc = e
                if attempt < MAX_RETRIES - 1:
                    wait = RETRY_BACKOFF * (2**attempt)
                    logger.warning(
                        "新浪请求失败(尝试 %d/%d)，%ss 后重试: %s",
                        attempt + 1,
                        MAX_RETRIES,
                        wait,
                        e,
                    )
                    time.sleep(wait)
            except (requests.RequestException, UnicodeDecodeError) as e:
                last_exc = e
                if attempt < MAX_RETRIES - 1:
                    wait = RETRY_BACKOFF * (2**attempt)
                    logger.warning(
                        "新浪请求失败(尝试 %d/%d)，%ss 后重试: %s",
                        attempt + 1,
                        MAX_RETRIES,
                        wait,
                        e,
                    )
                    time.sleep(wait)
        raise last_exc

    # ------------------------------------------------------------------
    # 列表页
    # ------------------------------------------------------------------
    def fetch_list(
        self,
        cid: int,
        max_articles: int = 200,
        seen_ids: Optional[Set[str]] = None,
    ) -> List[Dict[str, str]]:
        """
        获取指定 roll 频道的文章列表（不含正文）

        Args:
            cid: roll 频道 ID，如 56995（期市要闻）
            max_articles: 最大列表条数
            seen_ids: 已处理的 article_id 集合，用于增量过滤

        Returns:
            列表项字典，包含 url/title/display_time/article_id 等字段
        """
        if seen_ids is None:
            seen_ids = set()

        url = ROLL_LIST_URL.format(cid=cid)
        html = self._request(url)
        items = []
        for raw_url, title, display_time in LIST_ITEM_RE.findall(html):
            # 过滤广告/软文
            if any(ad in raw_url for ad in AD_PATHS):
                continue

            article_id = _extract_doc_id(raw_url)
            if not article_id:
                continue
            if article_id in seen_ids:
                continue

            items.append(
                {
                    "article_id": article_id,
                    "title": title.strip(),
                    "url": raw_url,
                    "display_time": display_time.strip(),
                    "channel_cid": str(cid),
                }
            )
            if len(items) >= max_articles:
                break

        return items

    # ------------------------------------------------------------------
    # 详情页
    # ------------------------------------------------------------------
    def fetch_detail(self, url: str) -> Dict[str, str]:
        """抓取单篇文章详情"""
        html = self._request(url)
        return _parse_article(html, url)

    def fetch_channel(
        self,
        cid: int,
        max_articles: int = 200,
        seen_ids: Optional[Set[str]] = None,
        list_items: Optional[List[Dict[str, str]]] = None,
    ) -> List[Dict[str, str]]:
        """
        获取频道列表并抓取新增文章详情

        Args:
            list_items: 如果已调用 fetch_list 获取到列表，可直接传入避免重复请求

        Returns:
            包含正文字段的完整文章字典列表
        """
        self.last_fetch_complete = True
        if seen_ids is None:
            seen_ids = set()

        if list_items is None:
            list_items = self.fetch_list(
                cid, max_articles=max_articles, seen_ids=seen_ids
            )
        if not list_items:
            return []

        results: List[Dict[str, str]] = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            future_to_item = {
                executor.submit(self.fetch_detail, item["url"]): item
                for item in list_items
            }
            for future in as_completed(future_to_item):
                item = future_to_item[future]
                try:
                    detail = future.result()
                    if self.detail_delay:
                        time.sleep(self.detail_delay)
                except Exception as e:
                    self.last_fetch_complete = False
                    logger.warning("新浪详情抓取失败 %s: %s", item["url"], e)
                    continue

                # 列表里的标题/时间更可靠时保留，否则使用详情页
                article = {
                    "article_id": item["article_id"],
                    "url": item["url"],
                    "title": (detail.get("title") or item["title"]).strip(),
                    "content": detail.get("content", ""),
                    "publish_time": detail.get("publish_time") or "",
                    "source": detail.get("source", ""),
                    "channel_cid": item["channel_cid"],
                }
                results.append(article)

        return results


# ------------------------------------------------------------------
# 内部工具函数
# ------------------------------------------------------------------
def _decode_html(content: bytes) -> str:
    """优先按 UTF-8 解码，失败则回退到 GB18030"""
    for enc in ("utf-8", "gb18030", "gbk", "gb2312"):
        try:
            return content.decode(enc)
        except UnicodeDecodeError:
            pass
    return content.decode("utf-8", "ignore")


def _extract_doc_id(url: str) -> str:
    m = DOC_ID_RE.search(url)
    return m.group(1) if m else ""


def _extract_date_from_url(url: str) -> str:
    m = DATE_RE.search(url)
    return m.group(1) if m else ""


def _parse_article(html: str, url: str) -> Dict[str, str]:
    """解析文章详情页"""
    soup = BeautifulSoup(html, "lxml")

    title = ""
    title_tag = soup.find("h1", class_="main-title")
    if title_tag:
        title = title_tag.get_text(strip=True)

    publish_time = ""
    source = ""
    date_source = soup.find("div", class_="date-source")
    if date_source:
        date_span = date_source.find("span", class_="date")
        if date_span:
            publish_time = date_span.get_text(strip=True)
        source_span = date_source.find("span", class_=re.compile(r"source"))
        if source_span:
            source = source_span.get_text(strip=True)

    # 如果 date-source 没有，尝试从 URL 补日期
    date = _extract_date_from_url(url)
    if not publish_time and date:
        publish_time = date

    content = ""
    artibody = soup.find("div", id="artibody")
    if artibody:
        # 移除 script/style/广告/导航等噪音元素后再取文本
        for selector in [
            "script",
            "style",
            "ins",
            ".hqimg_related",
            ".ct_hqimg",
            ".finance_web_article_v17_futurestg",
            ".app-kaihu-qr",
            ".sinaads",
        ]:
            for tag in artibody.select(selector):
                tag.decompose()
        content = artibody.get_text(separator="\n", strip=True)

    return {
        "title": title,
        "publish_time": publish_time,
        "source": source,
        "content": content,
    }
