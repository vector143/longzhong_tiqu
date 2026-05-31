#!/usr/bin/env python3
"""
生意社新闻详情页抓取 & finreport 兼容性测试

策略：搜索 → 筛选含品种关键词标题的文章（排除均差/均线自动生成类）→ 抓取详情
"""

import sys
import json
import hashlib
import re
from pathlib import Path
from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple

import requests

try:
    import cloudscraper as _cloudscraper_mod
except ImportError:
    _cloudscraper_mod = None

sys.path.insert(0, str(Path(__file__).parent.parent))

HTML_TAG_RE = re.compile(r'<[^>]+>')
WS_RE = re.compile(r'\s+')

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
    "Referer": "https://www.100ppi.com/",
}

# (品种, 搜索关键词, 标题匹配词列表)
COMMODITIES = [
    ("原油", "原油", ["原油"]),
    ("铜", "铜", ["铜", "铜价", "Codelco", "LME铜", "沪铜"]),
    ("甲醇", "甲醇", ["甲醇"]),
    ("PTA", "PTA", ["PTA"]),
    ("橡胶", "橡胶", ["橡胶"]),
]

AUTO_GENERATED_KW = ["均差", "均线", "基准价", "商品报价动态"]

if _cloudscraper_mod is not None:
    session = _cloudscraper_mod.create_scraper()
else:
    session = requests.Session()
session.headers.update(HEADERS)


def fetch_html(url: str, timeout: int = 15) -> Optional[str]:
    try:
        resp = session.get(url, timeout=timeout)
        resp.encoding = "utf-8"
        if resp.status_code != 200:
            print(f"    HTTP {resp.status_code}")
            return None
        return resp.text
    except Exception as e:
        print(f"    请求失败: {e}")
        return None


def search_commodity_articles(keyword: str, match_words: List[str], max_pages: int = 3) -> List[Tuple[str, str, str]]:
    """
    搜索品种文章，过滤均差/基准价等自动生成内容
    返回 [(url, title, date_str), ...]
    """
    results = []
    seen = set()

    for page in range(1, max_pages + 1):
        search_url = f"https://www.100ppi.com/news/search-{keyword}-{page}.html"
        html = fetch_html(search_url)
        if not html:
            continue

        pattern = re.compile(
            r'<a[^>]*href="(detail-\d{8}-\d+\.html)"[^>]*>(.*?)</a>',
            re.S,
        )
        for m in pattern.finditer(html):
            href = m.group(1)
            raw_title = re.sub(r'<[^>]+>', '', m.group(2)).strip()
            if not raw_title:
                continue

            # 提取日期和ID
            parts = href.split('-')
            date_str = parts[1]  # YYYYMMDD
            art_id = parts[2].replace('.html', '')

            # 去重
            if art_id in seen:
                continue

            # 过滤均差/基准价/报价动态
            is_auto = any(kw in raw_title for kw in AUTO_GENERATED_KW)
            if is_auto:
                seen.add(art_id)
                continue

            # 必须匹配品种关键词
            matches_kw = any(w in raw_title for w in match_words)
            if not matches_kw:
                seen.add(art_id)
                continue

            seen.add(art_id)
            url = f"https://www.100ppi.com/news/{href}"
            results.append((url, raw_title, date_str))

    return results


def parse_detail(html: str, url: str) -> Dict[str, Any]:
    """解析生意社新闻详情页"""
    result = {
        "source_url": url,
        "title": "",
        "date": "",
        "publish_time": "",
        "body": "",
        "body_length": 0,
    }

    # 标题: h1 标签
    h1_m = re.search(r'<h1>(.*?)</h1>', html, re.S)
    if h1_m:
        title = HTML_TAG_RE.sub('', h1_m.group(1)).strip()
    else:
        title_m = re.search(r'<title>(.*?)</title>', html, re.S)
        title = title_m.group(1).strip() if title_m else ""
        title = re.sub(r'\s*[-_|]\s*生意社.*$', '', title).strip()
    result["title"] = title

    # 日期: 从 nd-info 或 meta 提取
    date_pat = r'(\d{4})年(\d{2})月(\d{2})日\s+(\d{2}:\d{2})'
    dm = re.search(date_pat, html)
    if dm:
        date_str = f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}"
        time_str = dm.group(4) + ":00"
        result["date"] = date_str
        result["publish_time"] = f"{date_str} {time_str}"
    else:
        dm = re.search(r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})', html)
        if dm:
            raw = dm.group(1)
            result["date"] = raw[:10]
            result["publish_time"] = raw
        else:
            # fallback: URL 日期
            url_m = re.search(r'detail-(\d{8})-', url)
            if url_m:
                ds = url_m.group(1)
                result["date"] = f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}"
                result["publish_time"] = result["date"] + " 00:00:00"

    # 正文: class="nd-c" 的 div
    body_html = ""
    ndc_m = re.search(
        r'<div[^>]*class="nd-c[^"]*"[^>]*>(.*?)</div>\s*<p[^>]*>.*?文章来源',
        html, re.S,
    )
    if ndc_m:
        body_html = ndc_m.group(1)
    else:
        ndc_m = re.search(
            r'<div[^>]*class="nd-c[^"]*"[^>]*>(.*?)</div>\s*<div[^>]*class="related-news"',
            html, re.S,
        )
        if ndc_m:
            body_html = ndc_m.group(1)
        else:
            ndc_m = re.search(
                r'<div[^>]*class="nd-c[^"]*"[^>]*>(.*?)</div>',
                html, re.S,
            )
            if ndc_m:
                body_html = ndc_m.group(1)

    if body_html:
        # 去除 desbk 广告框
        body_html = re.sub(
            r'<div[^>]*class="desbk"[^>]*>.*?</div>', '', body_html, flags=re.S,
        )
        body = HTML_TAG_RE.sub(' ', body_html)
        body = body.replace('&nbsp;', ' ').replace('&lt;', '<').replace('&gt;', '>')
        body = body.replace('&amp;', '&').replace('&quot;', '"').replace('&#39;', "'")
        body = WS_RE.sub(' ', body).strip()
        result["body"] = body
        result["body_length"] = len(body)

    return result


def build_cleaned_json(article: Dict[str, Any], category: str) -> Dict[str, Any]:
    """构建 13 字段标准格式"""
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
        "institution": "生意社",
        "title": title,
        "period": "d",
        "category": category,
        "researchers": [],
        "content_type": "资讯",
        "source_json_path": "",
        "content_digest": content_digest,
        "publish_time": publish_time,
        "source_url": url,
        "article_id": article_id,
    }


def assess_finreport_compat(article: Dict[str, Any]) -> List[Tuple[str, str]]:
    """finreport 兼容性评估"""
    checks = []
    body_len = article.get("body_length", 0)
    body = article.get("body", "")
    title = article.get("title", "")
    date = article.get("date", "")

    # Stage1
    if body_len > 50:
        checks.append(("PASS", f"正文字数 {body_len} > 50 (Stage1 OK)"))
    else:
        checks.append(("FAIL", f"正文字数 {body_len} <= 50"))

    # 标题
    if len(title) >= 10:
        checks.append(("PASS", f"标题清晰 ({len(title)}字)"))
    elif len(title) >= 5:
        checks.append(("WARN", f"标题偏短 ({len(title)}字)"))
    else:
        checks.append(("FAIL", f"标题过短 ({len(title)}字)"))

    # 日期
    if re.match(r'\d{4}-\d{2}-\d{2}', date):
        checks.append(("PASS", f"日期规范 ({date})"))
    else:
        checks.append(("FAIL", f"日期不规范 ({date})"))

    # 内容质量
    has_chinese = bool(re.search(r'[一-鿿]{20,}', body))
    has_numbers = bool(re.search(r'\d+', body))
    has_analysis = bool(re.search(
        r'(上涨|下跌|涨|跌|环比|同比|增加|减少|利好|利空|支撑|压力|趋势|预期|需求|供给|库存)',
        body,
    ))
    if has_chinese and has_analysis:
        checks.append(("PASS", "含实质性分析内容"))
    elif has_chinese and has_numbers:
        checks.append(("PASS", "含中文和数据"))
    elif has_chinese:
        checks.append(("WARN", "有中文但缺分析关键词"))
    else:
        checks.append(("WARN", "内容质量待确认"))

    return checks


def main():
    print("=" * 70)
    print("生意社新闻详情页抓取 & finreport 兼容性验证")
    print(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 70)

    all_results = []

    for category, keyword, match_words in COMMODITIES:
        print(f"\n{'─' * 60}")
        print(f"[{category}] 搜索: '{keyword}', 匹配词: {match_words}")

        articles = search_commodity_articles(keyword, match_words, max_pages=3)
        print(f"  搜索到 {len(articles)} 篇匹配文章")

        if not articles:
            print(f"  [{category}] 无匹配文章，跳过")
            continue

        # 取第一篇抓取详情
        success = False
        for detail_url, search_title, date_str in articles[:3]:
            art_id_short = detail_url.split('-')[-1].replace('.html', '')
            print(f"  尝试: {detail_url}")
            print(f"    标题: {search_title[:80]}")

            detail_html = fetch_html(detail_url)
            if not detail_html:
                continue

            article = parse_detail(detail_html, detail_url)
            article["category"] = category
            article["keyword"] = keyword

            # 验证详情页正文是否匹配品种
            body_has_kw = any(w in article.get("body", "") for w in match_words)
            title_has_kw = any(w in article["title"] for w in match_words)
            if not title_has_kw and not body_has_kw:
                print(f"    跳过: 详情页内容与品种无关")
                continue

            print(f"    解析成功: {article['date']} | 正文字数: {article['body_length']}")
            if article["body"]:
                print(f"    正文预览: {article['body'][:150]}...")

            all_results.append(article)
            success = True
            break

        if not success:
            print(f"  [{category}] 详情页抓取全部失败")

    # ── 汇总表 ──
    print(f"\n\n{'=' * 70}")
    print(f"{'品种':<8} {'日期':<12} {'字数':<8} {'标题':<50}")
    print("-" * 70)
    for r in all_results:
        t = r['title'][:48] + '..' if len(r['title']) > 50 else r['title']
        print(f"{r['category']:<8} {r['date']:<12} {r['body_length']:<8} {t:<50}")

    # ── finreport 兼容性 ──
    print(f"\n{'=' * 70}")
    print("finreport 兼容性评估")
    print("=" * 70)
    for r in all_results:
        print(f"\n── [{r['category']}] {r['title'][:50]} ──")
        for status, desc in assess_finreport_compat(r):
            icon = {"PASS": "  [通过]", "WARN": "  [警告]", "FAIL": "  [失败]"}[status]
            print(f"{icon} {desc}")

    # ── JSON 样本 ──
    if all_results:
        best = max(all_results, key=lambda r: r["body_length"])
        print(f"\n\n{'=' * 70}")
        print(f"JSON 样本 (品种: {best['category']})")
        print("=" * 70)
        sample = build_cleaned_json(best, best["category"])
        print(json.dumps(sample, ensure_ascii=False, indent=2))

        # 保存
        out_dir = Path(__file__).parent.parent / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        sample_path = out_dir / "100ppi_sample.json"
        with open(sample_path, "w", encoding="utf-8") as f:
            json.dump(sample, f, ensure_ascii=False, indent=2)
        print(f"\n样本已保存: {sample_path}")

        all_path = out_dir / "100ppi_all_results.json"
        all_samples = [build_cleaned_json(r, r["category"]) for r in all_results]
        with open(all_path, "w", encoding="utf-8") as f:
            json.dump(all_samples, f, ensure_ascii=False, indent=2)
        print(f"全部结果已保存: {all_path}")

    passed = sum(1 for r in all_results if r["body_length"] > 50)
    print(f"\n总计: {len(all_results)}/{len(COMMODITIES)} 品种, {passed} 通过 Stage1")


if __name__ == "__main__":
    main()
