"""
汇通网 FX678 期货快讯爬虫

抓取 https://futures.fx678.com/kx 列表页，解析每条快讯的详情页正文。
"""

import logging
import re
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Set, Tuple, Union
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup

from crawl.rss_utils import (
    create_session,
    infer_category,
    parse_pub_date,
)

logger = logging.getLogger(__name__)

LIST_URL = "https://futures.fx678.com/kx"
FOREX_LIST_URL = "https://news.fx678.com/column/forex"
FOREX_BASE_URL = "https://news.fx678.com/"


StagedItem = Union[Dict[str, str], str]
Identity = Tuple[str, str]


class _StagedSeen:
    """可回滚的事件身份账本，避免抓取阶段永久推进 seen 水位。"""

    def __init__(self) -> None:
        # Keep the ID set for compatibility with existing callers that seed it
        # directly.  URL identities are kept separately for feeds without an
        # origin ID (for example, the forex column).
        self._seen_ids: Set[str] = set()
        self._seen_urls: Set[str] = set()
        self._pending_ids: Set[str] = set()
        self._pending_urls: Set[str] = set()
        self.last_poll_complete = True

    @staticmethod
    def _identity(item: StagedItem) -> Optional[Identity]:
        if isinstance(item, dict):
            article_id = str(item.get("article_id") or "").strip()
            if article_id:
                return ("id", article_id)
            source_url = str(item.get("source_url") or "").strip()
            if source_url:
                return ("url", source_url)
            return None

        value = str(item or "").strip()
        return ("id", value) if value else None

    def _is_known(self, identity: Identity) -> bool:
        kind, value = identity
        if kind == "id":
            return value in self._seen_ids or value in self._pending_ids
        return value in self._seen_urls or value in self._pending_urls

    def _stage(self, items: Iterable[StagedItem]) -> None:
        for item in items:
            identity = self._identity(item)
            if not identity:
                continue
            kind, value = identity
            if kind == "id":
                self._pending_ids.add(value)
            else:
                self._pending_urls.add(value)

    def ack(self, items: Iterable[StagedItem]) -> None:
        """确认已被 EventIngress 接受的抓取批次。操作幂等。"""
        for item in items:
            identity = self._identity(item)
            if not identity:
                continue
            kind, value = identity
            if kind == "id":
                self._pending_ids.discard(value)
                self._seen_ids.add(value)
            else:
                self._pending_urls.discard(value)
                self._seen_urls.add(value)

    def release(self, items: Iterable[StagedItem]) -> None:
        """释放未被入口接受的暂存批次，使其可以在下一轮重放。"""
        for item in items:
            identity = self._identity(item)
            if not identity:
                continue
            kind, value = identity
            if kind == "id":
                self._pending_ids.discard(value)
            else:
                self._pending_urls.discard(value)

    @property
    def pending_count(self) -> int:
        return len(self._pending_ids) + len(self._pending_urls)

    @property
    def seen_count(self) -> int:
        return len(self._seen_ids) + len(self._seen_urls)


class Fx678Crawler(_StagedSeen):
    """汇通网 FX678 期货快讯爬虫"""

    stream_name = "fx678-futures-kx"
    source_namespace = "fx678-futures"

    def __init__(
        self,
        proxy: Optional[str] = None,
        pages: int = 1,
    ):
        super().__init__()
        self.proxy = proxy
        self.pages = pages
        self._session = create_session(proxy)

    def fetch_latest(self, max_items: int = 200) -> List[Dict[str, str]]:
        """拉取列表页，返回新增快讯。

        返回批次只暂存，不推进 ``seen_count``；调用方应在 EventIngress
        成功后调用 :meth:`ack`，失败时调用 :meth:`release`。
        """
        results: List[Dict[str, str]] = []
        reserved: Set[Identity] = set()
        self.last_poll_complete = True
        for page in range(1, self.pages + 1):
            try:
                items = self._fetch_list_page(
                    page, max_items=max_items, reserved=reserved
                )
                results.extend(items)
            except Exception as e:
                logger.warning("汇通网第 %d 页抓取失败: %s", page, e)
                self.last_poll_complete = False
            if len(results) >= max_items:
                break
        self._stage(results)
        logger.info("汇通网: 共 fetched %d 条新快讯", len(results))
        return results

    def _fetch_list_page(
        self,
        page: int,
        max_items: int = 200,
        reserved: Optional[Set[Identity]] = None,
    ) -> List[Dict[str, str]]:
        params = {"page": page} if page > 1 else {}
        resp = self._session.get(LIST_URL, params=params, timeout=30)
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        results: List[Dict[str, str]] = []

        for li in soup.find_all("li", class_="kx-news-item")[:max_items]:
            a_tag = li.find("a", href=True)
            if not a_tag:
                continue
            href = a_tag["href"].strip()
            if not href.startswith("/kx/"):
                continue

            article_id = self._extract_id(href)
            identity = ("id", article_id)
            if not article_id or self._is_known(identity):
                continue
            if reserved is not None and identity in reserved:
                continue

            time_str = (
                li.find("i").get_text(strip=True) if li.find("i") else ""
            ).strip()
            title, summary = self._split_title_summary(a_tag.get_text("\n", strip=True))

            detail_url = f"https://futures.fx678.com{href}"
            content = self._fetch_detail(detail_url)
            if not content:
                content = summary

            full_text = f"{title}\n{content}"
            category = infer_category(title, full_text, [])
            pub_date = self._build_pub_date(article_id, time_str)
            date, publish_time = parse_pub_date(pub_date)

            results.append(
                {
                    "article_id": article_id,
                    "title": title,
                    "content": content,
                    "summary": summary,
                    "date": date,
                    "publish_time": publish_time,
                    "source_url": detail_url,
                    "category": category,
                    "institution": "汇通网",
                }
            )
            if reserved is not None:
                reserved.add(identity)
            if len(results) >= max_items:
                return results

        return results

    def _fetch_detail(self, url: str) -> Optional[str]:
        """抓取详情页正文"""
        try:
            resp = self._session.get(url, timeout=20)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            body = soup.select_one("div.main-html")
            if body:
                for tag in body.find_all(["script", "style"]):
                    tag.decompose()
                text = body.get_text("\n", strip=True)
                if len(text) > 10:
                    return text
        except Exception as e:
            logger.warning("汇通网详情页抓取失败 %s: %s", url, e)
        return None

    @staticmethod
    def _extract_id(href: str) -> str:
        """从 /kx/202607251049452286.html 提取 ID"""
        m = re.search(r"/kx/(\d+)\.html", href)
        return m.group(1) if m else ""

    @staticmethod
    def _split_title_summary(text: str) -> tuple[str, str]:
        """汇通网列表 a 标签内第一行是标题（带【】），后面是摘要"""
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        if not lines:
            return "", ""
        title = lines[0]
        summary = "\n".join(lines[1:])
        return title, summary

    @staticmethod
    def _build_pub_date(article_id: str, time_str: str) -> str:
        """article_id 前 8 位是 yyyymmdd，后面是 hhmmss；time_str 是 hh:mm:ss"""
        if len(article_id) >= 14:
            date_part = f"{article_id[:4]}-{article_id[4:6]}-{article_id[6:8]}"
            time_part = f"{article_id[8:10]}:{article_id[10:12]}:{article_id[12:14]}"
            if time_str and re.match(r"\d{2}:\d{2}:\d{2}", time_str):
                time_part = time_str
            return f"{date_part} {time_part}"
        if re.match(r"\d{2}:\d{2}:\d{2}", time_str):
            today = datetime.now().strftime("%Y-%m-%d")
            return f"{today} {time_str}"
        return ""


class Fx678ForexCrawler(_StagedSeen):
    """汇通网外汇专栏正文爬虫。

    This is deliberately a separate stream from :class:`Fx678Crawler`: the
    futures quick-news host and the news column have different source
    namespaces even though both are operated by FX678.
    """

    stream_name = "fx678-news-forex"
    source_namespace = "fx678-news"
    channel = "forex"
    institution = "汇通网"

    def __init__(self, proxy: Optional[str] = None, pages: int = 1):
        super().__init__()
        self.proxy = proxy
        self.pages = pages
        self._session = create_session(proxy)
        self.skipped_counts = self._empty_skip_counts()

    @staticmethod
    def _empty_skip_counts() -> Dict[str, int]:
        return {
            "restricted": 0,
            "invalid_identity": 0,
            "invalid_content": 0,
        }

    def fetch_latest(self, max_items: int = 200) -> List[Dict[str, str]]:
        """拉取外汇专栏公开正文；返回批次只暂存，须由调用方显式 ack。"""
        results: List[Dict[str, str]] = []
        reserved: Set[Identity] = set()
        self.last_poll_complete = True
        self.skipped_counts = self._empty_skip_counts()

        for page in range(1, self.pages + 1):
            try:
                items = self._fetch_list_page(
                    page, max_items=max_items, reserved=reserved
                )
                results.extend(items)
            except Exception as exc:
                logger.warning("汇通网外汇专栏第 %d 页抓取失败: %s", page, exc)
                self.last_poll_complete = False
            if len(results) >= max_items:
                break

        self._stage(results)
        logger.info("汇通网外汇专栏: 共 fetched %d 条新正文", len(results))
        return results

    def _fetch_list_page(
        self,
        page: int,
        max_items: int = 200,
        reserved: Optional[Set[Identity]] = None,
    ) -> List[Dict[str, str]]:
        list_url = FOREX_LIST_URL if page == 1 else f"{FOREX_LIST_URL}/{page}"
        response = self._session.get(list_url, timeout=30)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")
        results: List[Dict[str, str]] = []
        local_reserved = reserved if reserved is not None else set()
        seen_urls: Set[str] = set()

        for anchor in soup.find_all("a", href=True):
            source_url = self._normalise_url(anchor.get("href", ""))
            if not source_url or source_url in seen_urls:
                continue
            if not self._looks_like_article_url(source_url):
                continue

            container = self._find_item_container(anchor)
            if self._is_restricted(container):
                self.skipped_counts["restricted"] += 1
                continue

            article_id = self._extract_article_id(source_url, container)
            identity = self._identity(
                {"article_id": article_id, "source_url": source_url}
            )
            if not identity:
                self.skipped_counts["invalid_identity"] += 1
                continue
            if self._is_known(identity) or identity in local_reserved:
                continue

            title = self._extract_title(anchor, container)
            if not title:
                self.skipped_counts["invalid_content"] += 1
                continue
            seen_urls.add(source_url)
            list_time = self._extract_list_time(container)

            content = self._fetch_detail(source_url, title)
            if not content:
                continue

            date, publish_time = self._parse_publication_time(list_time, article_id)
            results.append(
                {
                    "article_id": article_id,
                    "title": title,
                    "content": content,
                    "summary": "",
                    "date": date,
                    "publish_time": publish_time,
                    "source_url": source_url,
                    "category": "外汇",
                    "institution": self.institution,
                    "channel": self.channel,
                    "stream_name": self.stream_name,
                    "source_namespace": self.source_namespace,
                }
            )
            local_reserved.add(identity)
            if len(results) >= max_items:
                break

        return results

    def _fetch_detail(self, url: str, title: str) -> Optional[str]:
        """只返回公开正文；锁定页、标题页和空页均返回 ``None``。"""
        try:
            response = self._session.get(url, timeout=20)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")
            body = self._select_detail_body(soup)
            if body is None:
                self.skipped_counts["invalid_content"] += 1
                return None
            if self._is_restricted(body):
                self.skipped_counts["restricted"] += 1
                return None

            for tag in body.find_all(["script", "style", "noscript", "iframe"]):
                tag.decompose()
            title_text = self._normalise_text(title)
            for heading in body.find_all(["h1", "h2"]):
                if (
                    self._normalise_text(heading.get_text(" ", strip=True))
                    == title_text
                ):
                    heading.decompose()

            lines = [
                line.strip() for line in body.get_text("\n", strip=True).splitlines()
            ]
            lines = [
                line
                for line in lines
                if line and self._normalise_text(line) != title_text
            ]
            content = "\n".join(lines).strip()
            if not content:
                self.skipped_counts["invalid_content"] += 1
                return None
            return content
        except Exception as exc:
            self.skipped_counts["invalid_content"] += 1
            logger.warning("汇通网外汇详情页抓取失败 %s: %s", url, exc)
            return None

    @staticmethod
    def _normalise_url(href: str) -> str:
        href = str(href or "").strip()
        if not href:
            return ""
        url = urljoin(FOREX_BASE_URL, href)
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return ""
        if parsed.netloc.lower() != "news.fx678.com":
            return ""
        return url

    @staticmethod
    def _looks_like_article_url(url: str) -> bool:
        parsed = urlparse(url)
        path = parsed.path.rstrip("/")
        if not path or path == "/column/forex":
            return False
        if path.startswith("/column/"):
            return False
        basename = path.rsplit("/", 1)[-1]
        return bool(
            (basename.endswith(".shtml") and re.search(r"\d{6,}", basename))
            or re.search(r"\d{6,}", basename)
            or path.startswith(("/article/", "/news/", "/forex/"))
        )

    @staticmethod
    def _find_item_container(anchor):
        for parent in anchor.parents:
            classes = " ".join(parent.get("class", []))
            if parent.name in {"li", "article"}:
                return parent
            if any(
                token in classes.lower()
                for token in ("news-item", "article-item", "list-item")
            ):
                return parent
        return anchor.parent or anchor

    @staticmethod
    def _extract_title(anchor, container) -> str:
        for node in container.select(
            ".title, .news-title, .article-title, .item-title, h1, h2, h3"
        ):
            title = node.get_text(" ", strip=True)
            if title:
                return title

        lines = [
            line.strip() for line in anchor.get_text("\n", strip=True).splitlines()
        ]
        return lines[0] if lines else ""

    @staticmethod
    def _extract_list_time(container) -> str:
        for node in container.select(
            "time, .time, .date, .recent, .publish-time, [class*='time'], [class*='date']"
        ):
            value = node.get_text(" ", strip=True)
            if value:
                match = re.search(
                    r"\d{4}[年./-]\d{1,2}[月./-]\d{1,2}(?:日)?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?",
                    value,
                )
                if match:
                    return match.group(0)
                match = re.search(r"\d{1,2}:\d{2}(?::\d{2})?", value)
                if match:
                    return match.group(0)
        return ""

    @classmethod
    def _extract_article_id(cls, url: str, container) -> str:
        for attr in ("data-article-id", "data-news-id", "data-id"):
            value = str(container.get(attr) or "").strip()
            if value:
                return value

        parsed = urlparse(url)
        for key in ("article_id", "articleId", "news_id", "newsId", "id"):
            values = parse_qs(parsed.query).get(key)
            if values and values[0].strip():
                return values[0].strip()

        basename = parsed.path.rstrip("/").rsplit("/", 1)[-1]
        stem = basename.rsplit(".", 1)[0]
        if stem.isdigit() and len(stem) >= 6:
            return stem
        return ""

    @classmethod
    def _is_restricted(cls, node) -> bool:
        classes: List[str] = []
        elements = [node, *node.find_all(True)]
        for element in elements:
            classes.extend(str(value) for value in element.get("class", []))
            for attr in ("data-vip", "data-locked", "data-premium", "data-paywall"):
                if str(element.get(attr, "")).lower() in {
                    "1",
                    "true",
                    "yes",
                    "vip",
                    "locked",
                }:
                    return True
        class_text = " ".join(classes).lower()
        if re.search(
            r"(?:^|[-_ ])(?:vip|locked?|premium|paywall|member)(?:$|[-_ ])", class_text
        ):
            return True

        text = node.get_text(" ", strip=True)
        return bool(
            re.search(
                r"(?:登录后查看|购买后查看|订阅后查看|付费阅读|会员专享|vip专享|解锁全文|仅限会员)",
                text,
                re.IGNORECASE,
            )
        )

    @staticmethod
    def _select_detail_body(soup):
        for selector in (
            "div.main-html",
            ".article-content",
            ".article-body",
            ".detail-content",
            ".article-detail",
            ".content",
            "#content",
            ".main-content",
            ".news-content",
            "[class*='article-content']",
            "[class*='article-body']",
            "article",
            "main",
        ):
            node = soup.select_one(selector)
            if node is not None:
                return node
        return None

    @staticmethod
    def _normalise_text(value: str) -> str:
        return re.sub(r"\s+", "", str(value or "")).strip().lower()

    @classmethod
    def _parse_publication_time(cls, value: str, article_id: str) -> Tuple[str, str]:
        cleaned = str(value or "").strip()
        if cleaned:
            cleaned = (
                cleaned.replace("年", "-")
                .replace("月", "-")
                .replace("日", "")
                .replace("/", "-")
                .replace(".", "-")
            )
            if re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?", cleaned):
                if len(article_id) >= 8 and article_id[:8].isdigit():
                    cleaned = f"{article_id[:4]}-{article_id[4:6]}-{article_id[6:8]} {cleaned}"
                else:
                    return "", ""
            if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2}", cleaned):
                cleaned += ":00"
            date, publish_time = parse_pub_date(cleaned)
            return date, publish_time

        if len(article_id) >= 14 and article_id[:14].isdigit():
            raw = (
                f"{article_id[:4]}-{article_id[4:6]}-{article_id[6:8]} "
                f"{article_id[8:10]}:{article_id[10:12]}:{article_id[12:14]}"
            )
            return parse_pub_date(raw)
        return "", ""
