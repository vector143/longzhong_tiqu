"""
新浪财经期货数据格式转换器

将 SinaCrawler 抓取的列表+详情转换为仓库统一的 13 字段标准 JSON。
"""

import hashlib
import re
from typing import Any, Dict, List

HTML_RE = re.compile(r"<[^>]+>")

CATEGORY_MAP = {
    "fmnews": "快讯",
    "rese": "研究",
    "indu": "工业品",
    "agri": "农产品",
    "nyzx": "能源化工",
    "hfdata": "外盘数据",
    "usarg": "USDA报告",
    "qhjspl": "技术面",
    "wemedia": "自媒体",
    "hyxh": "行业协会",
    "gzqh": "股指期货",
    "nmetal": "贵金属",
    "bond": "债券",
    "wm": "宏观",
}

CHANNEL_CID_MAP = {
    "56982": "外汇",
    "56995": "期市要闻",
    "56988": "期货",
    "56990": "工业品资讯",
    "56996": "农产品资讯",
    "1001": "评论汇总",
    "1002": "能源石化资讯",
    "1003": "黄金资讯",
    "1005": "工业品汇总",
    "1006": "农产品汇总",
    "1007": "能源石化资讯",
    "1008": "深度研究",
}


class SinaFormatter:
    """新浪财经期货格式化器"""

    def __init__(self, institution: str = "新浪财经"):
        self.institution = institution

    def format_article(self, article: Dict[str, Any]) -> Dict[str, Any]:
        """将单篇文章转换为标准格式"""
        article_id = str(article.get("article_id", ""))
        title = (article.get("title") or "").strip()
        content = (article.get("content") or "").strip()
        publish_time = (article.get("publish_time") or "").strip()
        source = (article.get("source") or "").strip()
        url = (article.get("url") or "").strip()
        channel_cid = str(article.get("channel_cid", ""))

        # 清理 HTML 残留
        content = HTML_RE.sub("", content).strip()
        title = HTML_RE.sub("", title).strip()

        cleaned_text = f"# {title}\n\n{content}" if content else f"# {title}"

        date = _extract_date(publish_time, url)
        category = _guess_category(url, channel_cid, title)
        content_type = _guess_content_type(title, url)

        return self._build_standard(
            cleaned_text=cleaned_text,
            date=date,
            title=title or article_id,
            category=category,
            content_type=content_type,
            publish_time=publish_time,
            source_url=url,
            article_id=article_id,
            researchers=[source] if source else [],
        )

    def format_batch(self, articles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """批量格式化"""
        return [self.format_article(a) for a in articles]

    def _build_standard(
        self,
        cleaned_text: str,
        date: str,
        title: str,
        category: str,
        content_type: str,
        publish_time: str,
        source_url: str,
        article_id: str,
        researchers: List[str],
    ) -> Dict[str, Any]:
        dedup_text = cleaned_text or title or article_id
        content_digest = hashlib.sha1(dedup_text.encode("utf-8")).hexdigest()
        return {
            "cleaned_text": cleaned_text,
            "date": date,
            "institution": self.institution,
            "title": title,
            "period": "d",
            "category": category,
            "researchers": researchers,
            "content_type": content_type,
            "source_json_path": "",
            "content_digest": content_digest,
            "publish_time": publish_time,
            "source_url": source_url,
            "article_id": article_id,
        }


# ------------------------------------------------------------------
# 内部工具
# ------------------------------------------------------------------
def _extract_date(publish_time: str, url: str) -> str:
    """从发布时间或 URL 中提取 YYYY-MM-DD"""
    m = re.search(r"(\d{4})年(\d{2})月(\d{2})日", publish_time)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.search(r"/(\d{4}-\d{2}-\d{2})/", url)
    if m:
        return m.group(1)
    return ""


def _guess_category(url: str, channel_cid: str, title: str) -> str:
    """根据 URL 路径、频道 CID、标题推测分类"""
    # 优先按 URL 子目录
    for seg, name in CATEGORY_MAP.items():
        if f"/{seg}/" in url:
            return name

    # 按频道 CID
    if channel_cid:
        return CHANNEL_CID_MAP.get(channel_cid, f"频道{channel_cid}")

    # 标题关键字兜底
    if "股指" in title or "中证" in title or "IH" in title or "IC" in title:
        return "股指期货"
    if "黄金" in title or "白银" in title or "贵金属" in title:
        return "贵金属"
    if "原油" in title or "沥青" in title or "PTA" in title:
        return "能源化工"
    if " USDA" in title:
        return "USDA报告"

    return "资讯"


def _guess_content_type(title: str, url: str) -> str:
    """判断内容类型：快讯 / 数据 / 研究 / 资讯"""
    if "fmnews" in url:
        return "快讯"
    if any(k in title for k in ("收评", "快讯", "开盘|", "收盘")):
        return "快讯"
    if "rese" in url or "研究" in title or "周报" in title or "月报" in title:
        return "研究"
    if "usarg" in url or "USDA" in title:
        return "数据"
    if any(k in title for k in ("报价动态", "基准价", "均差")):
        return "数据"
    return "资讯"
