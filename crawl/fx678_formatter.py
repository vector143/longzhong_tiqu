"""
汇通网 FX678 格式化器

将汇通网期货快讯转换为标准 13 字段 cleaned JSON。
"""

from typing import Any, Dict, List

from crawl.rss_utils import make_content_digest


class Fx678Formatter:
    """汇通网 FX678 格式化器"""

    institution = "汇通网"

    def format_article(self, article: Dict[str, Any]) -> Dict[str, Any]:
        """单条快讯转标准格式"""
        title = article.get("title", "").strip()
        content = (
            article.get("content", "").strip() or article.get("summary", "").strip()
        )
        cleaned_text = f"# {title}\n\n{content}" if content else f"# {title}"

        return {
            "cleaned_text": cleaned_text,
            "date": article.get("date", ""),
            "institution": self.institution,
            "title": title,
            "period": "d",
            "category": article.get("category", "资讯"),
            "researchers": [],
            "content_type": "快讯",
            "source_json_path": "",
            "content_digest": make_content_digest(cleaned_text),
            "publish_time": article.get("publish_time", ""),
            "source_url": article.get("source_url", ""),
            "article_id": article.get("article_id", ""),
        }

    def format_forex_article(self, article: Dict[str, Any]) -> Dict[str, Any]:
        """外汇专栏正文转标准 13 字段格式。

        外汇专栏只接受 crawler 已验证的公开正文，不回退列表摘要；其
        ``category`` 与 ``content_type`` 也不沿用期货快讯的标签。
        """
        title = str(article.get("title") or "").strip()
        content = str(article.get("content") or "").strip()
        cleaned_text = f"# {title}\n\n{content}" if content else f"# {title}"

        return {
            "cleaned_text": cleaned_text,
            "date": article.get("date", ""),
            "institution": self.institution,
            "title": title,
            "period": "d",
            "category": "外汇",
            "researchers": [],
            "content_type": "正文",
            "source_json_path": "",
            "content_digest": make_content_digest(cleaned_text),
            "publish_time": article.get("publish_time", ""),
            "source_url": article.get("source_url", ""),
            "article_id": article.get("article_id", ""),
        }

    def format_batch(self, articles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """批量格式化"""
        return [self.format_article(a) for a in articles]
