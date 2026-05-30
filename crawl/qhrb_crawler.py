"""
期货日报爬虫

从 qhrb.com.cn 列表页发现文章，支持多频道和ID去重
"""

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Set, Tuple

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

BASE_URL = "http://www.qhrb.com.cn"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9",
}


class QHRBCrawler:
    """期货日报爬虫"""

    CHANNEL_MAP = {
        27: "快讯", 28: "业界", 36: "品种", 37: "理论",
        29: "期权", 30: "场外", 31: "境外", 32: "数据", 33: "专题",
    }

    DEFAULT_CHANNELS = (36, 27, 28, 29, 32, 30, 31, 33, 37)

    def __init__(
        self,
        channels: Tuple[int, ...] = DEFAULT_CHANNELS,
        pages_per_channel: int = 1,
        delay: float = 5.0,
        proxy: str = None,
    ):
        self.channels = channels
        self.pages_per_channel = pages_per_channel
        self.delay = delay
        self.proxy = proxy
        self._seen_ids: Set[str] = set()
        self._session = requests.Session()
        self._session.headers.update(HEADERS)
        if proxy:
            self._session.proxies = {"http": proxy, "https": proxy}
        self.total_fetched: int = 0

    def _ensure_session_warm(self):
        """预热session"""
        try:
            self._session.get(BASE_URL + "/", timeout=15)
        except Exception:
            pass

    def init_baseline(self) -> List[Dict]:
        """初始化基线：填充 _seen_ids 并返回首批数据"""
        self._ensure_session_warm()
        return self._fetch_all_channels()

    def fetch_latest(self) -> List[Dict]:
        """遍历所有频道列表页，提取新详情链接"""
        entries = self._fetch_all_channels()
        self.total_fetched += len(entries)
        return entries

    def _fetch_all_channels(self) -> List[Dict]:
        """并发遍历所有频道"""
        all_entries: List[Dict] = []
        lock = threading.Lock()

        def _fetch_one(ch_id):
            ch_name = self.CHANNEL_MAP.get(ch_id, str(ch_id))
            # 每个线程独立 session（requests.Session 非线程安全）
            local_session = requests.Session()
            local_session.headers.update(HEADERS)
            if self.proxy:
                local_session.proxies = {"http": self.proxy, "https": self.proxy}
            local_session.get(BASE_URL + "/", timeout=15)  # 预热
            try:
                entries = self._fetch_channel(ch_id, ch_name, session=local_session)
                with lock:
                    all_entries.extend(entries)
            except Exception as e:
                logger.warning("期货日报频道[%d] %s 抓取失败: %s", ch_id, ch_name, e)
            finally:
                local_session.close()

        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(_fetch_one, self.channels))

        time.sleep(self.delay)
        return all_entries

    def _fetch_channel(self, ch_id: int, ch_name: str, session=None) -> List[Dict]:
        """抓取单个频道的列表页"""
        sess = session or self._session
        new_entries = []

        for page in range(1, self.pages_per_channel + 1):
            url = f"{BASE_URL}/contents/{ch_id}"
            if page > 1:
                url += f"?page={page}"

            try:
                r = sess.get(url, timeout=15)
                if r.status_code != 200:
                    continue
            except Exception:
                continue

            soup = BeautifulSoup(r.text, 'html.parser')
            for a in soup.find_all('a', href=re.compile(r'/articles/\d+')):
                href = a['href']
                title = a.get_text(strip=True)
                if not title or len(title) < 3:
                    continue

                article_id = href.rstrip('/').split('/')[-1]

                if article_id in self._seen_ids:
                    continue
                self._seen_ids.add(article_id)

                detail_url = href if href.startswith('http') else BASE_URL + href
                new_entries.append({
                    "channel_name": ch_name,
                    "url": detail_url,
                    "article_id": article_id,
                    "title": title,
                })

        return new_entries

    @property
    def seen_count(self) -> int:
        return len(self._seen_ids)
