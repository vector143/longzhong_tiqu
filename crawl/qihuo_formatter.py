"""
金十期货数据格式转换器

将 qihuo.jin10.com 的快讯、日历、基差、动态表数据转换为仓库统一的 13 字段标准 JSON。
"""

import hashlib
import re
from typing import Any, Dict, List

from crawl.qihuo_crawler import CHANNEL_MAP, extract_media_refs

HTML_RE = re.compile(r"<[^>]+>")


class QihuoFormatter:
    """金十期货格式化器"""

    DYNAMIC_TB_MAP = {
        "_vir_20": "仓单日报",
        "_vir_21": "品种价格与持仓",
        "_vir_22": "基差数据",
        "_vir_23": "资金流TOP10",
        "_vir_24": "品种强弱",
        "_vir_26": "手续费",
    }

    def __init__(self, institution: str = "金十期货"):
        self.institution = institution

    # ------------------------------------------------------------------
    # 快讯
    # ------------------------------------------------------------------
    def format_flash(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """将 qihuo 快讯转换为标准格式"""
        article_id = str(item.get("id", ""))
        data = item.get("data", {})
        if not isinstance(data, dict):
            data = {}
        content = HTML_RE.sub("", data.get("content") or "").strip()
        title_en = HTML_RE.sub("", data.get("title") or "").strip()
        publish_time = item.get("time", "")
        channels = item.get("channel", [])
        important = item.get("important", 0)

        title = content[:50] if content else title_en[:50] or f"快讯_{article_id}"
        body = content or title_en or ""
        cleaned_lines = [f"# {title}"]
        if body:
            cleaned_lines.extend(("", body))

        # 32 热图及部分快讯会把可读跳转入口放在 remark/media_refs 中。
        # 只把引用写入可读文本；媒体本身由事件账本单独保存，绝不下载。
        media_refs = item.get("media_refs") or extract_media_refs(item)
        for ref in media_refs if isinstance(media_refs, list) else []:
            if not isinstance(ref, dict):
                continue
            media_type = str(ref.get("media_type") or "").strip()
            public_url = str(ref.get("public_url") or "").strip()
            remark = HTML_RE.sub("", str(ref.get("remark") or "")).strip()
            if not (media_type or public_url or remark):
                continue
            parts = []
            if remark:
                parts.append(f"备注：{remark}")
            if media_type:
                parts.append(f"媒体类型：{media_type}")
            if public_url:
                parts.append(f"公开 URL：{public_url}")
            cleaned_lines.append("；".join(parts))

        cleaned_text = "\n".join(cleaned_lines)

        date = publish_time.split(" ")[0] if publish_time else ""
        category = self._format_channels(channels)
        content_type = "快讯" if important >= 1 else "资讯"
        source_url = (
            f"https://qihuo.jin10.com/flashDetail.html?id={article_id}"
            if article_id
            else ""
        )

        return self._build_standard(
            cleaned_text=cleaned_text,
            date=date,
            title=title,
            category=category,
            content_type=content_type,
            publish_time=publish_time,
            source_url=source_url,
            article_id=article_id,
        )

    # ------------------------------------------------------------------
    # 日历
    # ------------------------------------------------------------------
    def format_calendar(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """将 qihuo 期货日历事件转换为标准格式"""
        article_id = str(item.get("dataId") or item.get("id", ""))
        title = (item.get("title") or item.get("name") or f"日历_{article_id}").strip()
        country = item.get("country", "")
        actual = item.get("actual")
        consensus = item.get("consensus")
        previous = item.get("previous")
        revised = item.get("revised")
        unit = item.get("unit", "")
        star = item.get("star", 0)
        affect = item.get("qh_affect_text", "")
        status_name = item.get("status_name", "")
        datename = item.get("datename", "")
        publish_time = item.get("publictime", "")
        date = publish_time.split(" ")[0] if publish_time else item.get("_date", "")

        body_lines = [f"{title}。"]
        if datename:
            body_lines.append(f"数据周期：{datename}。")
        if actual is not None:
            body_lines.append(f"公布值：{actual} {unit}。".strip())
        if consensus is not None:
            body_lines.append(f"预期值：{consensus} {unit}。".strip())
        if previous is not None:
            body_lines.append(f"前值：{previous} {unit}。".strip())
        if revised is not None:
            body_lines.append(f"修正值：{revised} {unit}。".strip())
        if star:
            body_lines.append(f"重要性：{'⭐' * star}。")
        if status_name:
            body_lines.append(f"影响：{status_name}。")
        if affect:
            body_lines.append(f"影响品种：{affect}。")

        cleaned_text = f"# {title}\n\n" + "\n".join(body_lines)
        category = affect or country or "宏观"
        content_type = "数据"
        source_url = "https://qihuo.jin10.com/"

        return self._build_standard(
            cleaned_text=cleaned_text,
            date=date,
            title=title,
            category=category,
            content_type=content_type,
            publish_time=publish_time,
            source_url=source_url,
            article_id=article_id,
        )

    # ------------------------------------------------------------------
    # 期现基差
    # ------------------------------------------------------------------
    def format_basis(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """将期现基差条目转换为标准格式"""
        article_id = str(item.get("id", ""))
        category = (item.get("category") or "未知品种").strip()
        city = (item.get("city") or "").strip()
        spec = (item.get("spec") or "").strip()
        spot = item.get("spot_data")
        futures = item.get("futures_data")
        jicha = item.get("jicha")
        jicha_rate = item.get("jicha_rate")
        futures_code = item.get("futures_code", "")
        unit = item.get("unit", "")
        date = item.get("_date", "")

        title_parts = [category]
        if city:
            title_parts.append(city)
        if spec:
            title_parts.append(spec)
        title = "_".join(title_parts) or f"基差_{article_id}"

        body_lines = [f"品种：{category}。"]
        if city:
            body_lines.append(f"地区：{city}。")
        if spec:
            body_lines.append(f"规格：{spec}。")
        if spot is not None:
            body_lines.append(f"现货价：{spot} {unit}。".strip())
        if futures is not None:
            body_lines.append(f"期货价：{futures} {unit}。".strip())
        if jicha is not None:
            body_lines.append(f"基差：{jicha}。")
        if jicha_rate is not None:
            body_lines.append(f"基差率：{jicha_rate}%。")
        if futures_code:
            body_lines.append(f"合约：{futures_code}。")

        cleaned_text = f"# {title}\n\n" + "\n".join(body_lines)
        source_url = "https://qihuo.jin10.com/"

        return self._build_standard(
            cleaned_text=cleaned_text,
            date=date,
            title=title,
            category=category,
            content_type="基差",
            publish_time=f"{date} 00:00:00" if date else "",
            source_url=source_url,
            article_id=article_id,
        )

    # ------------------------------------------------------------------
    # 动态数据卡片
    # ------------------------------------------------------------------
    def format_dynamic(
        self,
        item: Dict[str, Any],
        tb_name: str = "",
    ) -> Dict[str, Any]:
        """将 mp-api 动态表条目转换为标准格式"""
        article_id = str(item.get("id", ""))
        date = item.get("date", "")
        category = item.get("c_2", "未知品种")
        data_type = self.DYNAMIC_TB_MAP.get(tb_name, "期货数据")

        # 收集所有 c_* 字段，按数字顺序
        data_fields = []
        for key in sorted(item.keys()):
            if key.startswith("c_") and key != "c_2":
                label = self._dynamic_field_label(tb_name, key)
                value = item[key]
                if value is not None:
                    data_fields.append(f"{label}：{value}")

        title = f"{category}_{data_type}"
        body_lines = [f"品种：{category}。", f"数据类型：{data_type}。"]
        body_lines.extend(data_fields)
        cleaned_text = f"# {title}\n\n" + "\n".join(body_lines)

        return self._build_standard(
            cleaned_text=cleaned_text,
            date=date,
            title=title,
            category=category,
            content_type=data_type,
            publish_time=f"{date} 00:00:00" if date else "",
            source_url="https://qihuo.jin10.com/",
            article_id=article_id,
        )

    # ------------------------------------------------------------------
    # 公共构造
    # ------------------------------------------------------------------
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
            "researchers": [],
            "content_type": content_type,
            "source_json_path": "",
            "content_digest": content_digest,
            "publish_time": publish_time,
            "source_url": source_url,
            "article_id": article_id,
        }

    @staticmethod
    def _format_channels(channels: List[int]) -> str:
        names = [CHANNEL_MAP.get(ch, str(ch)) for ch in channels if ch != 60]
        return ",".join(names) if names else "综合"

    @staticmethod
    def _dynamic_field_label(tb_name: str, field: str) -> str:
        labels = {
            "c_4": "当前值",
            "c_5": "变动值",
            "c_6": "变动率",
            "c_7": "主力基差",
            "c_8": "基差率",
        }
        return labels.get(field, field)

    # ------------------------------------------------------------------
    # 批量接口
    # ------------------------------------------------------------------
    def format_flash_batch(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [self.format_flash(item) for item in items]

    def format_calendar_batch(
        self, items: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        return [self.format_calendar(item) for item in items]

    def format_basis_batch(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [self.format_basis(item) for item in items]

    def format_dynamic_batch(
        self,
        items: List[Dict[str, Any]],
        tb_name: str = "",
    ) -> List[Dict[str, Any]]:
        return [self.format_dynamic(item, tb_name=tb_name) for item in items]
