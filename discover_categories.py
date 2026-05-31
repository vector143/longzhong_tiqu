#!/usr/bin/env python3
"""发现生意社 (100ppi.com) 所有品种分类"""
import requests, re, time, json, sys
from bs4 import BeautifulSoup
from collections import defaultdict

try:
    import cloudscraper as _cloudscraper_mod
except ImportError:
    _cloudscraper_mod = None

if _cloudscraper_mod is not None:
    session = _cloudscraper_mod.create_scraper()
else:
    session = requests.Session()
session.headers.update({
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    'Cache-Control': 'no-cache',
    'Referer': 'https://www.100ppi.com/',
})

USER_PRODUCTS = {'PP', '短纤', 'LLDPE', '对二甲苯', '尿素', '干胶', '原油', '甲醇', 'PTA',
                 'PTA', '乙二醇', '铜', '白银', '橡胶', '天然橡胶'}

def bypass(session, max_retries=5):
    """绕过 HW_CHECK JS 挑战

    策略:
    1. 先访问首页建立浏览器指纹
    2. 若被拦截（636字节JS挑战），提取hex设置cookie重试
    3. cloudscraper 模式下通常无需此步骤
    """
    # 先访问首页建立正常浏览器行为痕迹
    try:
        r = session.get('https://www.100ppi.com/', timeout=15)
        if len(r.text) > 5000:
            # 首页正常，尝试列表页
            r = session.get('https://www.100ppi.com/news/list-1.html', timeout=15)
            if len(r.text) > 5000 and 'list-' in r.text[:2000]:
                print("[HW_CHECK] 无需绕过，页面正常加载")
                return True
    except Exception as e:
        print(f"[HW_CHECK] 首页访问失败: {e}")

    for attempt in range(max_retries):
        try:
            r = session.get('https://www.100ppi.com/news/list-1.html', timeout=15)
            if len(r.text) > 5000 and 'list-' in r.text:
                print("[HW_CHECK] 无需绕过，页面正常加载")
                return True

            m = re.search(r'var _0x2 = "([a-f0-9]+)"', r.text)
            if m:
                session.cookies.set('HW_CHECK', m.group(1), domain='.100ppi.com', path='/')
                time.sleep(1.5)
                r = session.get('https://www.100ppi.com/news/list-1.html', timeout=15)
                if len(r.text) > 5000:
                    print(f"[HW_CHECK] 绕过成功 (尝试 {attempt+1})")
                    return True
                print(f"[HW_CHECK] cookie设置后仍被拦截，响应长度={len(r.text)}")
            else:
                print(f"[HW_CHECK] 未识别的拦截页面，长度={len(r.text)}，前200字符: {r.text[:200]}")
            time.sleep(2)
        except Exception as e:
            print(f"[HW_CHECK] 尝试 {attempt+1} 失败: {e}")
            time.sleep(2)
    print("[HW_CHECK] 绕过失败")
    return False

def fetch_page(url, retries=3):
    """获取页面，带重试"""
    for i in range(retries):
        try:
            r = session.get(url, timeout=15)
            if r.status_code == 200:
                return r
            time.sleep(1)
        except Exception as e:
            if i < retries - 1:
                time.sleep(2)
    return None

def discover_categories_from_list_page(html):
    """从列表页提取主分类信息 — 从导航/筛选区域解析"""
    soup = BeautifulSoup(html, 'html.parser')
    categories = {}
    # 在页面中找所有 list-{cat_id} 的链接
    links = soup.find_all('a', href=True)
    for a in links:
        href = a['href']
        # 匹配 /news/list-{cat}-- 或 /news/list-{cat}.html
        m = re.search(r'/news/list-(\d+)(?:--(\d+))?', href)
        if m:
            cat_id = m.group(1)
            prod_id = m.group(2)
            name = a.get_text(strip=True)
            if name and not prod_id and cat_id not in categories:
                categories[cat_id] = name
    return categories

def discover_from_nav(soup):
    """从主导航提取分类"""
    categories = {}
    nav_containers = soup.select('.sec_nav, .nav, .menu, .category, .fenlei, .classify, .s_nav, [class*="nav"], [id*="nav"]')
    for nav in nav_containers:
        for a in nav.find_all('a', href=True):
            href = a['href']
            m = re.search(r'/news/list-(\d+)', href)
            if m:
                cid = m.group(1)
                name = a.get_text(strip=True)
                if name and cid not in categories and len(name) < 10:
                    categories[cid] = name
    return categories

def discover_products_for_category(cat_id, max_pages=5):
    """发现某个主分类下的所有子品种 — 爬取前几页从筛选下拉框中提取"""
    products = {}
    # 先获取该分类的列表首页
    url = f'https://www.100ppi.com/news/list-{cat_id}.html'
    r = fetch_page(url)
    if not r:
        print(f"  [WARN] 无法获取分类 {cat_id} 首页")
        return products

    # 方法1: 从 <select> 下拉框中提取品种
    soup = BeautifulSoup(r.text, 'html.parser')
    selects = soup.find_all('select')
    for sel in selects:
        options = sel.find_all('option')
        for opt in options:
            val = opt.get('value', '')
            # value 可能是纯数字(品种ID) 或 URL片段
            name = opt.get_text(strip=True)
            if not name or name in ('请选择', '全部', '所有品种', '--', ''):
                continue
            # 从 value 中提取品种ID
            pid = None
            m = re.search(r'--(\d+)', val)
            if m:
                pid = m.group(1)
            elif re.match(r'^\d+$', val):
                pid = val
            if pid and name:
                products[pid] = name

    # 方法2: 从页面链接中提取品种链接
    for a in soup.find_all('a', href=True):
        href = a['href']
        m = re.search(r'/news/list-\d+--(\d+)', href)
        if m:
            pid = m.group(1)
            name = a.get_text(strip=True)
            if name and pid not in products and len(name) < 15:
                products[pid] = name

    # 方法3: 有的页面用特殊结构展示品种列表
    # 翻页继续收集
    for page in range(2, max_pages + 1):
        page_url = f'https://www.100ppi.com/news/list-{cat_id}-{page}.html'
        r2 = fetch_page(page_url)
        if not r2:
            break
        soup2 = BeautifulSoup(r2.text, 'html.parser')
        for a in soup2.find_all('a', href=True):
            href = a['href']
            m = re.search(r'/news/list-\d+--(\d+)', href)
            if m:
                pid = m.group(1)
                name = a.get_text(strip=True)
                if name and pid not in products and len(name) < 15:
                    products[pid] = name

    return products

def main():
    print("=" * 70)
    print("生意社 (100ppi.com) 品种分类发现工具")
    print("=" * 70)

    if not bypass(session):
        print("无法绕过 HW_CHECK，退出")
        return

    # 步骤1: 发现所有主分类
    print("\n[步骤1] 发现主分类...")
    all_categories = {}
    # 从多个页面收集分类信息
    for start_id in range(1, 20):
        url = f'https://www.100ppi.com/news/list-{start_id}.html'
        r = fetch_page(url)
        if not r:
            continue
        cats = discover_categories_from_list_page(r.text)
        nav_cats = discover_from_nav(BeautifulSoup(r.text, 'html.parser'))
        all_categories.update(cats)
        all_categories.update(nav_cats)
        if len(all_categories) >= 15:
            break
        time.sleep(1)

    print(f"发现 {len(all_categories)} 个主分类:")
    for cid, cname in sorted(all_categories.items(), key=lambda x: int(x[0])):
        print(f"  [{cid}] {cname}")

    # 步骤2: 发现每个分类下的子品种
    print("\n[步骤2] 发现各分类下品种...")
    all_products = defaultdict(dict)
    for cid, cname in sorted(all_categories.items(), key=lambda x: int(x[0])):
        print(f"  扫描分类 [{cid}] {cname}...")
        products = discover_products_for_category(cid)
        all_products[cid] = {'name': cname, 'products': products}
        print(f"    发现 {len(products)} 个品种")
        time.sleep(1.5)

    # 步骤3: 映射用户品种
    print("\n[步骤3] 映射用户品种...")
    user_mappings = []
    for cid, data in sorted(all_products.items(), key=lambda x: int(x[0])):
        for pid, pname in data['products'].items():
            for up in USER_PRODUCTS:
                if up in pname or pname in up:
                    user_mappings.append((cid, data['name'], pid, pname, up))

    # 步骤4: 输出完整品种表
    print("\n" + "=" * 70)
    print("完整品种映射表")
    print("=" * 70)
    for cid, data in sorted(all_products.items(), key=lambda x: int(x[0])):
        cname = data['name']
        products = data['products']
        print(f"\n[{cid}] {cname} ({len(products)} 个品种)")
        for pid, pname in sorted(products.items(), key=lambda x: int(x[0])):
            url = f"/news/list-{cid}--{pid}-1.html"
            marker = ""
            for up in USER_PRODUCTS:
                if up in pname or pname in up:
                    marker = f"  ← 用户关注: {up}"
                    break
            print(f"  ├── [{pid}] {pname} → {url}{marker}")

    # 统计
    total_products = sum(len(d['products']) for d in all_products.values())
    print(f"\n统计: {len(all_categories)} 个主分类, {total_products} 个品种")
    print(f"用户品种已匹配: {len(user_mappings)} 个")
    unmatched = USER_PRODUCTS - {m[4] for m in user_mappings}
    if unmatched:
        print(f"未匹配品种: {unmatched}")

    # 保存结果
    result = {
        'categories': {cid: {'name': d['name'], 'product_count': len(d['products'])}
                       for cid, d in all_products.items()},
        'products': {cid: d['products'] for cid, d in all_products.items()},
        'user_mappings': [{'cat_id': cid, 'cat_name': cn, 'prod_id': pid, 'prod_name': pn, 'user_name': up}
                          for cid, cn, pid, pn, up in user_mappings],
        'unmatched': list(unmatched) if unmatched else [],
    }
    with open('/home/yztrade/PycharmProjects/longzhong_tiqu/sulv_categories.json', 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"\n结果已保存到 sulv_categories.json")

if __name__ == '__main__':
    main()
