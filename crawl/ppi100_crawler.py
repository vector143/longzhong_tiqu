"""
生意社新闻爬虫

从 100ppi.com 品种列表页发现全品种新闻，支持动态品种发现和ID去重
"""

import logging
import re
import time
from typing import Dict, List, Optional, Set, Tuple

import requests

logger = logging.getLogger(__name__)

BASE_URL = "https://www.100ppi.com"
LIST_URL = "https://www.100ppi.com/news/list-1.html"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.100ppi.com/",
}
DEFAULT_COOKIES = {"HW_CHECK": "1", "HW_CHECK_BROWSER_FLAG": "1"}
MAX_RETRIES = 3
RETRY_BACKOFF = 2.0

DEFAULT_INCLUDE_CATS = (11, 12, 13, 14, 15, 16, 18)

# cat 14 (化工) 中有期货对应的品种名
FUTURES_CHEMICALS = frozenset({
    "甲醇", "纯碱", "尿素", "碳酸锂", "苯乙烯", "乙二醇", "PVC",
    "烧碱", "纯苯", "PX", "醋酸", "苯酚", "丙酮", "丙烯腈",
    "双酚A", "环氧丙烷", "己内酰胺", "MDI", "TDI", "丁二烯",
    "苯酐", "顺酐", "DOP", "DBP", "异辛醇", "正丁醇", "液氨",
    "硫酸", "硝酸", "磷酸", "萤石", "氢氟酸", "丙烯酸",
})

DETAIL_LINK_RE = re.compile(
    r'<a[^>]*href="(detail-\d{8}-\d+)\.html"[^>]*>([^<]+)</a>'
)
VARIETY_LINK_RE = re.compile(
    r'list-(\d+)--(\d+)-1\.html"[^>]*>([^<]+)</a>'
)
JS_CHALLENGE_RE = re.compile(r'var _0x2 = "([a-f0-9]+)"')


class PPI100Crawler:
    """生意社新闻爬虫"""

    def __init__(
        self,
        include_cats: Tuple[int, ...] = DEFAULT_INCLUDE_CATS,
        pages_per_variety: int = 1,
        delay: float = 1.0,
    ):
        self.include_cats = set(include_cats)
        self.pages_per_variety = pages_per_variety
        self.delay = delay
        self._seen_ids: Set[str] = set()
        self._varieties: Dict[int, Dict[int, str]] = {}
        self._discovered = False
        self.total_fetched: int = 0

        self._session = requests.Session()
        self._session.headers.update(HEADERS)
        self._session.cookies.update(DEFAULT_COOKIES)

    def _bypass_hw_check(self) -> bool:
        """绕过 HW_CHECK 反爬"""
        # 先尝试固定cookie
        r = self._session.get(LIST_URL, timeout=15)
        if len(r.text) > 5000 and 'list-11--' in r.text:
            return True

        # 解析JS挑战
        m = JS_CHALLENGE_RE.search(r.text)
        if m:
            self._session.cookies.set(
                'HW_CHECK', m.group(1), domain='.100ppi.com', path='/')
            time.sleep(1.5)
            r = self._session.get(LIST_URL, timeout=15)
            return len(r.text) > 5000

        return False

    def _ensure_discovered(self):
        """确保已执行品种发现"""
        if self._discovered:
            return
        self._discover_varieties()
        self._discovered = True

    def _discover_varieties(self):
        """从 list-1.html 动态发现所有品种"""
        try:
            r = self._session.get(LIST_URL, timeout=15)
            html = r.text
        except Exception:
            logger.warning("品种发现失败")
            return

        all_varieties: Dict[int, Dict[int, str]] = {}

        for m in VARIETY_LINK_RE.finditer(html):
            cat_id = int(m.group(1))
            prod_id = int(m.group(2))
            name = m.group(3).strip()
            if not name or len(name) > 30:
                continue
            if cat_id not in self.include_cats:
                continue
            # cat 14 只取期货相关品种
            if cat_id == 14 and name not in FUTURES_CHEMICALS:
                continue
            if cat_id not in all_varieties:
                all_varieties[cat_id] = {}
            all_varieties[cat_id][prod_id] = name

        self._varieties = all_varieties

        total = sum(len(subs) for subs in all_varieties.values())
        logger.info("生意社品种发现完成: %d 个品种 (%d 个分类)", total, len(all_varieties))

    def fetch_latest(self) -> List[Dict]:
        """遍历所有品种列表页，提取新详情链接"""
        self._ensure_discovered()
        new_entries = []

        for cat_id, subs in self._varieties.items():
            for prod_id, variety_name in subs.items():
                try:
                    entries = self._fetch_variety_entries(cat_id, prod_id, variety_name)
                    new_entries.extend(entries)
                    time.sleep(self.delay)
                except Exception as e:
                    logger.warning("品种[%d-%d] %s 抓取失败: %s",
                                   cat_id, prod_id, variety_name, e)

        self.total_fetched += len(new_entries)
        return new_entries

    def _fetch_variety_entries(
        self, cat_id: int, prod_id: int, variety_name: str
    ) -> List[Dict]:
        """抓取单个品种的新闻列表"""
        new_entries = []

        for page in range(1, self.pages_per_variety + 1):
            url = f"{BASE_URL}/news/list-{cat_id}--{prod_id}-{page}.html"
            try:
                r = self._session.get(url, timeout=15)
                if len(r.text) < 5000:
                    continue
            except Exception:
                continue

            for m in DETAIL_LINK_RE.finditer(r.text):
                href = m.group(1)
                raw_title = m.group(2).strip()
                if not raw_title:
                    continue
                article_id = href.split('-')[-1]

                if article_id in self._seen_ids:
                    continue
                self._seen_ids.add(article_id)

                detail_url = f"{BASE_URL}/news/{href}.html"
                new_entries.append({
                    "variety": variety_name,
                    "url": detail_url,
                    "article_id": article_id,
                    "title": raw_title,
                })

        return new_entries

    def init_baseline(self) -> List[Dict]:
        """初始化基线: 预填充所有可见ID，不返回数据"""
        self._ensure_discovered()
        for cat_id, subs in self._varieties.items():
            for prod_id, _variety_name in subs.items():
                try:
                    url = f"{BASE_URL}/news/list-{cat_id}--{prod_id}-1.html"
                    r = self._session.get(url, timeout=15)
                    if len(r.text) < 5000:
                        continue
                    for m in DETAIL_LINK_RE.finditer(r.text):
                        article_id = m.group(1).split('-')[-1]
                        self._seen_ids.add(article_id)
                    time.sleep(self.delay * 0.5)
                except Exception:
                    continue
        return []

    @property
    def variety_count(self) -> int:
        return sum(len(subs) for subs in self._varieties.values())

    @property
    def seen_count(self) -> int:
        return len(self._seen_ids)
