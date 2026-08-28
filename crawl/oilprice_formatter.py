"""
OilPrice.com 格式化器

将 OilPrice.com 文章转换为标准 13 字段 cleaned JSON。
"""

from typing import Any, Dict, List

from crawl.rss_utils import make_content_digest


class OilPriceFormatter:
    """OilPrice.com 格式化器"""

    institution = "OilPrice.com"

    def format_article(self, article: Dict[str, Any]) -> Dict[str, Any]:
        """单篇文章转标准格式"""
        title = article.get("title", "").strip()
        content = (
            article.get("content", "").strip() or article.get("description", "").strip()
        )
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
            "category": article.get("category", "能源化工"),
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


class OilPriceEnergyFormatter(OilPriceFormatter):
    """OilPrice.com Energy RSS 格式化器。"""

    institution = "OilPrice.com Energy"
