"""
WSJ Markets 格式化器

将 WSJ Markets RSS 条目转换为标准 13 字段 cleaned JSON。
因 WSJ 详情页被付费墙拦截，content 使用 RSS 摘要。
"""

from typing import Any, Dict, List

from crawl.rss_utils import make_content_digest


class WSJFormatter:
    """WSJ Markets 格式化器"""

    institution = "WSJ Markets"

    def format_article(self, article: Dict[str, Any]) -> Dict[str, Any]:
        """单篇文章转标准格式"""
        title = article.get("title", "").strip()
        content = article.get("content", "").strip()
        cleaned_text = f"# {title}\n\n{content}" if content else f"# {title}"
        article_id = str(
            article.get("guid")
            or article.get("article_id")
            or article.get("source_url")
            or ""
        ).strip()

        return {
            "cleaned_text": cleaned_text,
            "date": article.get("date", ""),
            "institution": self.institution,
            "title": title,
            "period": "d",
            "category": article.get("category", "资讯"),
            "researchers": [article["author"]] if article.get("author") else [],
            "content_type": "资讯",
            "source_json_path": "",
            "content_digest": make_content_digest(cleaned_text),
            "publish_time": article.get("publish_time", ""),
            "source_url": article.get("source_url", ""),
            "article_id": article_id,
        }

    def format_batch(self, articles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """批量格式化"""
        return [self.format_article(a) for a in articles]


class WSJEconomyFormatter(WSJFormatter):
    """WSJ Economy RSS 格式化器。"""

    institution = "WSJ Economy"
