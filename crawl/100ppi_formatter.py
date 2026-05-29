"""
生意社数据格式转换器

将生意社新闻详情页HTML转换为统一的标准JSON格式（13字段cleaned JSON）
"""

import hashlib
import re
from typing import Dict, Any

HTML_TAG_RE = re.compile(r'<[^>]+>')
WS_RE = re.compile(r'\s+')
BUSINESS_PREFIX_RE = re.compile(r'^生意社\d{2}月\d{2}日讯\s*')
TAIL_TEMPLATE_RE = re.compile(r'【大宗商品公式定价原理】.*$', re.S)
SOURCE_TAIL_RE = re.compile(r'\(文章来源[：:]\s*生意社\s*\)', re.S)


class PPI100Formatter:
    """生意社格式化器"""

    def __init__(self):
        self.institution = "生意社"

    def format_to_standard(self, html: str, url: str, variety: str) -> Dict[str, Any]:
        """
        解析生意社详情页HTML → 13字段标准 cleaned JSON

        Args:
            html: 详情页HTML
            url: 详情页URL
            variety: 品种名（如"原油"）

        Returns:
            13字段标准 cleaned JSON
        """
        parsed = self._parse_detail(html, url)
        return self._build_cleaned_json(parsed, variety)

    def _parse_detail(self, html: str, url: str) -> Dict[str, Any]:
        result = {"source_url": url, "title": "", "date": "",
                  "publish_time": "", "body": "", "body_length": 0}

        # 标题: h1
        h1_m = re.search(r'<h1>(.*?)</h1>', html, re.S)
        if h1_m:
            result["title"] = HTML_TAG_RE.sub('', h1_m.group(1)).strip()

        # 日期: "2026年05月29日 09:34"
        dm = re.search(r'(\d{4})年(\d{2})月(\d{2})日\s+(\d{2}:\d{2})', html)
        if dm:
            date_str = f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}"
            time_str = dm.group(4) + ":00"
            result["date"] = date_str
            result["publish_time"] = f"{date_str} {time_str}"
        else:
            # fallback: URL中的日期
            url_m = re.search(r'detail-(\d{8})-', url)
            if url_m:
                ds = url_m.group(1)
                result["date"] = f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}"
                result["publish_time"] = result["date"] + " 00:00:00"

        # 正文: class="nd-c" 的 div
        body_html = self._extract_body(html)
        if body_html:
            body_html = re.sub(
                r'<div[^>]*class="desbk"[^>]*>.*?</div>', '', body_html, flags=re.S)
            body = HTML_TAG_RE.sub(' ', body_html)
            body = body.replace('&nbsp;', ' ').replace('&lt;', '<').replace('&gt;', '>')
            body = body.replace('&amp;', '&').replace('&quot;', '"')
            body = WS_RE.sub(' ', body).strip()
            body = BUSINESS_PREFIX_RE.sub('', body)
            body = TAIL_TEMPLATE_RE.sub('', body)
            body = SOURCE_TAIL_RE.sub('', body).strip()
            result["body"] = body
            result["body_length"] = len(body)

        return result

    def _extract_body(self, html: str) -> str:
        for pattern in [
            r'<div[^>]*class="nd-c[^"]*"[^>]*>(.*?)</div>\s*<p[^>]*>.*?文章来源',
            r'<div[^>]*class="nd-c[^"]*"[^>]*>(.*?)</div>\s*<div[^>]*class="related-news"',
            r'<div[^>]*class="nd-c[^"]*"[^>]*>(.*?)</div>',
        ]:
            m = re.search(pattern, html, re.S)
            if m:
                return m.group(1)
        return ""

    def _build_cleaned_json(self, article: Dict[str, Any], variety: str) -> Dict[str, Any]:
        title = article["title"]
        body = article["body"]
        date = article["date"]
        url = article["source_url"]
        publish_time = article.get("publish_time") or (date + " 00:00:00")

        cleaned_text = f"# {title}\n\n{body}"
        content_digest = hashlib.sha1((body or title).encode("utf-8")).hexdigest()

        id_m = re.search(r'detail-\d{8}-(\d+)\.html', url)
        article_id = id_m.group(1) if id_m else ""

        return {
            "cleaned_text": cleaned_text,
            "date": date,
            "institution": self.institution,
            "title": title,
            "period": "d",
            "category": variety,
            "researchers": [],
            "content_type": "资讯",
            "source_json_path": "",
            "content_digest": content_digest,
            "publish_time": publish_time,
            "source_url": url,
            "article_id": article_id,
        }
