"""
通用 RSS 辅助工具

为 OilPrice.com 与 WSJ RSS 源提供公共解析、
详情页抓取、分类推断函数。
使用标准库 xml.etree.ElementTree 解析 RSS，无需额外依赖。
"""

import hashlib
import logging
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# 命名空间映射，用于 dc:creator 等
_NAMESPACES = {
    "dc": "http://purl.org/dc/elements/1.1/",
    "content": "http://purl.org/rss/1.0/modules/content/",
    "media": "http://search.yahoo.com/mrss/",
}

# 分类关键词映射（key 小写，value 为输出分类）
CATEGORY_RULES: List[Tuple[List[str], str]] = [
    # 能源化工
    (
        [
            "oil",
            "crude",
            "opec",
            "gas",
            "energy",
            "petrol",
            "diesel",
            "refinery",
            "shale",
            "原油",
            "石油",
            "天然气",
            "能源",
            "化工",
        ],
        "能源化工",
    ),
    # 贵金属
    (
        ["gold", "silver", "precious metal", "bullion", "黄金", "白银", "贵金属"],
        "贵金属",
    ),
    # 有色金属 / 工业金属
    (
        [
            "copper",
            "aluminum",
            "aluminium",
            "nickel",
            "zinc",
            "lead",
            "tin",
            "rare earth",
            "lithium",
            "cobalt",
            "铜",
            "铝",
            "镍",
            "锌",
            "铅",
            "锡",
            "稀土",
            "锂",
            "钴",
        ],
        "有色金属",
    ),
    # 农产品
    (
        [
            "wheat",
            "corn",
            "soy",
            "soybean",
            "grain",
            "agriculture",
            "palm oil",
            "sugar",
            "coffee",
            "cocoa",
            "cotton",
            "rice",
            "cattle",
            "hog",
            "农产品",
            "粮食",
            "大豆",
            "玉米",
            "小麦",
            "棉花",
            "白糖",
            "棕榈油",
        ],
        "农产品",
    ),
    # 地缘政治
    (
        [
            "middle east",
            "gaza",
            "ukraine",
            "russia",
            "iran",
            "israel",
            "yemen",
            "houthi",
            "red sea",
            "taiwan",
            "conflict",
            "war",
            "tension",
            "sanction",
            "embargo",
            "中东",
            "乌克兰",
            "俄罗斯",
            "伊朗",
            "以色列",
            "也门",
            "红海",
            "冲突",
            "战争",
            "制裁",
            "禁运",
            "地缘政治",
        ],
        "地缘政治",
    ),
    # 宏观
    (
        [
            "fed",
            "federal reserve",
            "ecb",
            "boe",
            "pboc",
            "interest rate",
            "inflation",
            "gdp",
            "tariff",
            "trade war",
            "dollar",
            "yuan",
            "macro",
            "economy",
            "recession",
            "央行",
            "美联储",
            "加息",
            "降息",
            "通胀",
            "关税",
            "贸易战",
            "美元",
            "人民币",
            "宏观",
            "经济",
        ],
        "宏观",
    ),
]

DEFAULT_CATEGORY = "资讯"


def create_session(proxy: Optional[str] = None) -> requests.Session:
    """创建带通用请求头的 requests.Session"""
    session = requests.Session()
    session.trust_env = False
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
        }
    )
    if proxy:
        session.proxies = {"http": proxy, "https": proxy}
    return session


def _text(element: Optional[ET.Element], default: str = "") -> str:
    """安全获取元素文本"""
    if element is None:
        return default
    return (element.text or "").strip()


def parse_rss_items(
    feed_text: str,
    max_items: int = 200,
) -> List[Dict[str, Any]]:
    """
    使用标准库 xml.etree 解析 RSS 2.0 feed，返回统一字段列表。

    输出字段：title, link, guid, pub_date, description, author, categories
    """
    try:
        root = ET.fromstring(feed_text)
    except ET.ParseError as e:
        logger.error("RSS 解析失败: %s", e)
        return []

    # RSS 2.0 根为 <rss>，子为 <channel>；Atom 根为 <feed>
    channel = root.find("channel") if root.tag == "rss" else root
    if channel is None:
        return []

    items: List[Dict[str, Any]] = []
    for item in channel.findall("item")[:max_items]:
        link = _text(item.find("link"))
        guid = _text(item.find("guid")) or link

        # 发布时间
        pub_date = _text(item.find("pubDate")) or _text(item.find("updated"))

        # 摘要：summary / description
        description = _text(item.find("summary")) or _text(item.find("description"))

        # 作者：优先 dc:creator，否则 author
        author_elem = item.find("dc:creator", _NAMESPACES)
        if author_elem is None:
            author_elem = item.find("author")
        author = _text(author_elem)

        # 分类
        categories = [_text(c) for c in item.findall("category") if _text(c)]

        items.append(
            {
                "title": _text(item.find("title")),
                "link": link,
                "guid": guid,
                "pub_date": pub_date,
                "description": description,
                "author": author,
                "categories": categories,
            }
        )
    return items


def fetch_detail(
    session: requests.Session,
    url: str,
    selectors: List[str],
    timeout: int = 20,
    max_retries: int = 2,
) -> Optional[str]:
    """
    抓取详情页并按候选 CSS 选择器提取正文文本。

    Args:
        session: requests.Session
        url: 详情页 URL
        selectors: CSS 选择器候选列表，按顺序尝试
        timeout: 请求超时
        max_retries: 最大重试次数

    Returns:
        正文纯文本，失败返回 None
    """
    last_exc: Optional[Exception] = None
    for attempt in range(max_retries + 1):
        try:
            resp = session.get(url, timeout=timeout)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            for selector in selectors:
                body = soup.select_one(selector)
                if body:
                    # 去除 script/style/nav/footer 等噪声
                    for tag in body.find_all(["script", "style", "nav", "footer"]):
                        tag.decompose()
                    text = body.get_text("\n", strip=True)
                    if len(text) > 80:
                        return text
            logger.warning("详情页未匹配到正文选择器: %s", url)
            return None
        except Exception as e:
            last_exc = e
            logger.warning(
                "详情页抓取失败(尝试 %d/%d): %s - %s",
                attempt + 1,
                max_retries + 1,
                url,
                e,
            )
    logger.error("详情页抓取最终失败: %s - %s", url, last_exc)
    return None


def _contains_word(text: str, keyword: str) -> bool:
    """判断 keyword 是否以完整单词形式出现在 text 中（中英文分别处理）"""
    kw = keyword.lower()
    # 中文关键词直接包含判断
    if any("\u4e00" <= ch <= "\u9fff" for ch in kw):
        return kw in text.lower()
    # 英文关键词使用单词边界，避免 investing 匹配 tin
    pattern = r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])"
    return bool(re.search(pattern, text, re.IGNORECASE))


def infer_category(
    title: str, url: str, rss_categories: Optional[List[str]] = None
) -> str:
    """
    根据标题、URL、RSS 分类推断商品/宏观分类。
    """
    text = f"{title} {url}"

    # 先按关键词规则匹配
    for keywords, category in CATEGORY_RULES:
        if any(_contains_word(text, kw) for kw in keywords):
            return category

    # RSS 分类兜底（部分源 category 是商品相关）
    if rss_categories:
        cat_text = " ".join(rss_categories)
        for keywords, category in CATEGORY_RULES:
            if any(_contains_word(cat_text, kw) for kw in keywords):
                return category

    return DEFAULT_CATEGORY


def parse_pub_date(pub_date: str) -> Tuple[str, str]:
    """
    解析 RSS 发布时间字符串为 (date, publish_time)。

    支持 RFC-822 等常见 RSS 日期格式。
    """
    if not pub_date:
        now = datetime.now(timezone.utc)
        return now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d %H:%M:%S")

    try:
        dt = parsedate_to_datetime(pub_date)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        pass

    # 兜底：尝试常见格式
    formats = [
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(pub_date, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue

    # 最终兜底
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d %H:%M:%S")


def make_content_digest(text: str) -> str:
    """生成内容 SHA1 摘要"""
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def extract_article_id_from_url(url: str, guid: str = "") -> str:
    """
    从 URL 或 guid 中提取 article_id。
    兜底使用 URL 末段或 guid 哈希。
    """
    if guid and not guid.startswith("http"):
        # 类似 oilprice-article-12345 或 WP-WSJ-0003762977
        return re.sub(r"[^a-zA-Z0-9_-]", "_", guid)[:64]

    # 如果 guid 是 URL，优先从 guid 提取末段
    if guid and guid.startswith("http"):
        cleaned = guid.rstrip("/").split("?")[0].split("/")[-1]
        if cleaned:
            return re.sub(r"[^a-zA-Z0-9_-]", "_", cleaned)[:64]

    # 从 URL 末段提取
    cleaned = url.rstrip("/").split("?")[0].split("/")[-1]
    if cleaned:
        return re.sub(r"[^a-zA-Z0-9_-]", "_", cleaned)[:64]

    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
