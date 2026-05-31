"""
生意社新闻爬虫

从 100ppi.com 品种列表页发现全品种新闻，支持动态品种发现和ID去重
"""

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import requests

try:
    import cloudscraper as _cloudscraper_mod
except ImportError:
    _cloudscraper_mod = None

logger = logging.getLogger(__name__)

BASE_URL = "https://www.100ppi.com"
LIST_URL = "https://www.100ppi.com/news/list-1.html"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
    "Referer": "https://www.100ppi.com/",
}

DEFAULT_INCLUDE_CATS = (11, 12, 13, 14, 15, 16, 18)
DEFAULT_MAX_WORKERS = 10

VARIETY_CACHE_FILE = Path(__file__).resolve().parent.parent / ".cache" / "ppi100_varieties.json"
VARIETY_CACHE_TTL = 7  # 天

# cat 14 (化工) 中有期货对应的品种名
FUTURES_CHEMICALS = frozenset({
    "甲醇", "纯碱", "尿素", "碳酸锂", "苯乙烯", "乙二醇", "PVC",
    "烧碱", "纯苯", "PX", "醋酸", "苯酚", "丙酮", "丙烯腈",
    "双酚A", "环氧丙烷", "己内酰胺", "MDI", "TDI", "丁二烯",
    "苯酐", "顺酐", "DOP", "DBP", "异辛醇", "正丁醇", "液氨",
    "硫酸", "硝酸", "磷酸", "萤石", "氢氟酸", "丙烯酸",
})

# 自动生成的低质量文章标题关键词
EXCLUDED_TITLE_KW = frozenset({
    "报价动态", "均差", "均线", "基准价",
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
        max_workers: int = DEFAULT_MAX_WORKERS,
    ):
        self.include_cats = set(include_cats)
        self.pages_per_variety = pages_per_variety
        self.delay = delay
        self.max_workers = max_workers
        self._seen_ids: Set[str] = set()
        self._varieties: Dict[int, Dict[int, str]] = {}
        self._discovered = False
        self.total_fetched: int = 0
        self._lock = threading.Lock()

        if _cloudscraper_mod is not None:
            self._session = _cloudscraper_mod.create_scraper()
        else:
            self._session = requests.Session()
        self._session.headers.update(HEADERS)

    def _bypass_hw_check(self) -> bool:
        """绕过 HW_CHECK 反爬

        策略:
        1. 先访问首页建立 session 指纹
        2. 如果被拦截（636字节JS挑战），提取hex设置cookie后重试
        3. cloudscraper 模式下此方法几乎不需要，但作为安全网保留
        """
        # 先访问首页，模拟正常浏览器行为
        try:
            r = self._session.get(BASE_URL + "/", timeout=15)
            if len(r.text) > 5000:
                r = self._session.get(LIST_URL, timeout=15)
                if len(r.text) > 5000 and 'list-11--' in r.text:
                    return True
        except Exception:
            pass

        r = self._session.get(LIST_URL, timeout=15)
        if len(r.text) > 5000 and 'list-11--' in r.text:
            return True

        m = JS_CHALLENGE_RE.search(r.text)
        if m:
            hex_val = m.group(1)
            logger.info("检测到 HW_CHECK 挑战，hex=%s，设置cookie后重试", hex_val)
            self._session.cookies.set(
                'HW_CHECK', hex_val, domain='.100ppi.com', path='/')
            time.sleep(1.5)
            r = self._session.get(LIST_URL, timeout=15)
            ok = len(r.text) > 5000
            if ok:
                logger.info("HW_CHECK 绕过成功")
            else:
                logger.warning("HW_CHECK 绕过失败，响应长度=%d", len(r.text))
            return ok

        logger.warning("未识别的拦截页面，长度=%d，前200字符: %s",
                       len(r.text), r.text[:200])
        return False

    def _ensure_session_valid(self):
        """每轮前检查 session 是否有效，过期则重新 bypass。失败抛异常避免退避"""
        r = self._session.get(LIST_URL, timeout=15)
        if len(r.text) > 5000 and 'list-11--' in r.text:
            return
        logger.warning("生意社 session 已过期，重新绕过 HW_CHECK")
        if not self._bypass_hw_check():
            raise RuntimeError("生意社 HW_CHECK 绕过失败，session 不可用")

    def _ensure_discovered(self):
        """确保已执行品种发现（优先从缓存加载）"""
        if self._discovered:
            return
        if self._load_varieties_from_cache():
            self._discovered = True
            return
        self._discover_varieties()
        self._discovered = True
        if self._varieties:
            self._save_varieties_to_cache()

    def _load_varieties_from_cache(self) -> bool:
        try:
            with open(VARIETY_CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            cached_at = datetime.fromisoformat(data.get("cached_at", ""))
            if datetime.now() - cached_at > timedelta(days=VARIETY_CACHE_TTL):
                return False
            varieties = data.get("varieties", {})
            self._varieties = {
                int(cat_id): {int(prod_id): name for prod_id, name in subs.items()}
                for cat_id, subs in varieties.items()
            }
            total = sum(len(v) for v in self._varieties.values())
            logger.info("从缓存加载 %d 个品种 (%d 个分类)", total, len(self._varieties))
            return True
        except Exception:
            return False

    def _save_varieties_to_cache(self):
        try:
            VARIETY_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "version": 1,
                "cached_at": datetime.now().isoformat(),
                "varieties": {
                    str(cat_id): {str(prod_id): name for prod_id, name in subs.items()}
                    for cat_id, subs in self._varieties.items()
                },
            }
            with open(VARIETY_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            logger.info("品种缓存已保存到 %s", VARIETY_CACHE_FILE)
        except Exception as e:
            logger.warning("保存品种缓存失败: %s", e)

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
            if cat_id == 14 and name not in FUTURES_CHEMICALS:
                continue
            if cat_id not in all_varieties:
                all_varieties[cat_id] = {}
            all_varieties[cat_id][prod_id] = name

        self._varieties = all_varieties

        total = sum(len(subs) for subs in all_varieties.values())
        logger.info("生意社品种发现完成: %d 个品种 (%d 个分类)", total, len(all_varieties))

    def init_baseline(self) -> List[Dict]:
        """初始化基线：填充 _seen_ids 并返回发现的所有条目"""
        self._ensure_discovered()
        return self._fetch_all_concurrent()

    def fetch_latest(self) -> List[Dict]:
        """遍历所有品种列表页，提取新详情链接"""
        self._ensure_discovered()
        entries = self._fetch_all_concurrent()
        self.total_fetched += len(entries)
        return entries

    def _fetch_all_concurrent(self) -> List[Dict]:
        """并发遍历所有品种列表页"""
        self._ensure_session_valid()
        tasks = [
            (cat_id, prod_id, name)
            for cat_id, subs in self._varieties.items()
            for prod_id, name in subs.items()
        ]
        all_entries: List[Dict] = []

        def _fetch_one(cat_id, prod_id, name):
            try:
                return self._fetch_variety_entries(cat_id, prod_id, name)
            except Exception:
                return []

        with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
            futures = {ex.submit(_fetch_one, c, p, n): n for c, p, n in tasks}
            for f in as_completed(futures):
                all_entries.extend(f.result())

        return all_entries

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
                raw_title = m.group(2).strip()
                if not raw_title:
                    continue
                if any(kw in raw_title for kw in EXCLUDED_TITLE_KW):
                    continue

                href = m.group(1)
                article_id = href.split('-')[-1]

                with self._lock:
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

    @property
    def variety_count(self) -> int:
        return sum(len(subs) for subs in self._varieties.values())

    @property
    def seen_count(self) -> int:
        return len(self._seen_ids)
