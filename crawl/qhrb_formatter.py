"""
期货日报格式转换器

将期货日报详情页HTML转换为统一的标准JSON格式（13字段cleaned JSON）
"""

import hashlib
import re
from typing import Dict, Any

HTML_TAG_RE = re.compile(r'<[^>]+>')
WS_RE = re.compile(r'\s+')
EDITOR_RE = re.compile(r'责任编辑[：:]\s*\S+\s*$', re.M)
TITLE_SUFFIX_RE = re.compile(r'_期货日报网$')


class QHRBFormatter:
    """期货日报格式化器"""

    def __init__(self):
        self.institution = "期货日报"

    def format_to_standard(self, html: str, url: str, channel_name: str) -> Dict[str, Any]:
        """解析详情页HTML → 13字段标准 cleaned JSON"""
        parsed = self._parse_detail(html, url)
        return self._build_cleaned_json(parsed, channel_name)

    def _parse_detail(self, html: str, url: str) -> Dict[str, Any]:
        result = {"source_url": url, "title": "", "date": "",
                  "publish_time": "", "body": "", "body_length": 0}

        # 标题: <title> 去掉 _期货日报网 后缀
        title_m = re.search(r'<title>(.*?)</title>', html, re.S)
        if title_m:
            title = TITLE_SUFFIX_RE.sub('', title_m.group(1)).strip()
            result["title"] = title

        # 日期: "2026-05-29 21:54:21"
        dm = re.search(r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})', html)
        if dm:
            publish_time = dm.group(1)
            result["publish_time"] = publish_time
            result["date"] = publish_time[:10]

        # 正文: <div class="txt_con">
        body_m = re.search(
            r'<div[^>]*class="txt_con"[^>]*>(.*?)</div>\s*(?:<div|</div)', html, re.S)
        if body_m:
            body_html = body_m.group(1)
            body = HTML_TAG_RE.sub(' ', body_html)
            body = body.replace('&nbsp;', ' ').replace('&lt;', '<').replace('&gt;', '>')
            body = body.replace('&amp;', '&').replace('&quot;', '"')
            body = WS_RE.sub(' ', body).strip()
            body = EDITOR_RE.sub('', body).strip()
            result["body"] = body
            result["body_length"] = len(body)

        return result

    def _build_cleaned_json(self, article: Dict[str, Any], channel_name: str) -> Dict[str, Any]:
        title = article["title"]
        body = article["body"]
        date = article["date"]
        url = article["source_url"]
        publish_time = article.get("publish_time") or (date + " 00:00:00")

        cleaned_text = f"# {title}\n\n{body}"
        content_digest = hashlib.sha1((body or title).encode("utf-8")).hexdigest()

        id_m = re.search(r'/articles/(\d+)', url)
        article_id = id_m.group(1) if id_m else ""

        return {
            "cleaned_text": cleaned_text,
            "date": date,
            "institution": self.institution,
            "title": title,
            "period": "d",
            "category": channel_name,
            "researchers": [],
            "content_type": "资讯",
            "source_json_path": "",
            "content_digest": content_digest,
            "publish_time": publish_time,
            "source_url": url,
            "article_id": article_id,
        }
