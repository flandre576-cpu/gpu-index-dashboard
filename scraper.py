import requests
import re
import html
import time
import pandas as pd
from datetime import datetime
import os

# 每次运行核对/补录过去几天的历史数据（首次补录断更可临时改为 30，补完再改回 3）
LOOKBACK_DAYS = 3

BASE_URL = 'https://www.silicondata.com'
OVERVIEW_URL = f'{BASE_URL}/products/silicon-index'
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

# 新版页面指标名 -> 原有 CSV/Excel 标准列名映射
INDEX_MAPPING = [
    (r'H100 Neo-Cloud Index', 'H100 (USD / GPU-hour)'),
    (r'H200 Index', 'H200 (USD / GPU-hour)'),
    (r'A100 Neo-Cloud Index', 'A100 (USD / GPU-hour)'),
    (r'B200 Index', 'B200 (USD / GPU-hour)'),
    (r'B300 Index', 'B300 (USD / GPU-hour)'),
    (r'MI300X Index', 'MI300X (USD / GPU-hour)'),
    (r'H100 Hyperscaler Index', 'H100-hyperscaler (USD / GPU-hour)'),
    (r'A100 Hyperscaler Index', 'A100-hyperscaler (USD / GPU-hour)'),
    (r'LLM Token Index', 'LLM Token (USD / M tokens)'),
    (r'Open LLM Token Index', 'Open LLM (USD / M tokens)'),
    (r'Proprietary LLM Token Index', 'Proprietary LLM (USD / M tokens)'),
    (r'RAM Index.{0,5}GDDR6', 'GDDR6 (USD / GB)'),
]


def parse_date_str(date_str):
    """将 'Dec 6, 2026' 转换为 '2026-12-06'"""
    return datetime.strptime(date_str.strip(), '%b %d, %Y').strftime('%Y-%m-%d')


def fetch_overview_and_links():
    """抓取总览页最新数据（含 Hyperscaler），并提取各指标的子页面 URL"""
    response = requests.get(OVERVIEW_URL, headers=HEADERS, timeout=30)
    response.raise_for_status()
    raw_html = html.unescape(response.text)

    # 截取表格主体区域
    anchor = "All Silicon Data indices"
    section_html = raw_html.split(anchor, 1)[1] if anchor in raw_html else raw_html

    # 1. 提取纯文本用于抓取最新价格
    clean_text = re.sub(r'<[^>]+>', ' ', section_html)
    clean_text = re.sub(r'\s+', ' ', clean_text)

    today_date = datetime.now().strftime('%Y-%m-%d')
    records = {today_date: {}}
    subpage_links = {}

    for name_pattern, col_name in INDEX_MAPPING:
        # 抓取最新价格
        price_match = re.search(rf'{name_pattern}.{{0,40}}?\$([0-9]+(?:\.[0-9]+)?)', clean_text)
        if price_match:
            try:
                records[today_date][col_name] = round(float(price_match.group(1)), 2)
            except ValueError:
                pass
        else:
            print(f"警告: 总览页未匹配到指标 [{col_name}]")

        # 抓取对应的子页面链接（跳过 Hyperscaler，避免用 Neo-Cloud 的默认表格覆盖 Hyperscaler）
        if 'hyperscaler' not in col_name.lower():
            link_match = re.search(
                rf'{name_pattern}.*?href="(/products/silicon-index/[^"#?]+)"',
                section_html,
                re.DOTALL
            )
            if link_match:
                subpage_links[col_name] = BASE_URL + link_match.group(1)

    return records, subpage_links


def fetch_subpage_history(col_name, url, lookback_days=3):
    """抓取单个子页面 sr-only 表格中的近 N 天历史数据"""
    history = {}
    try:
        resp = requests.get(url, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        page_html = html.unescape(resp.text)

        # 定位 <div class="sr-only"> 中的 <tbody>
        tbody_match = re.search(
            r'<div[^>]*class="[^"]*sr-only[^"]*"[^>]*>.*?<tbody>(.*?)</tbody>',
            page_html,
            re.DOTALL
        )
        if not tbody_match:
            print(f"提示: [{col_name}] 子页面未找到 sr-only 表格 ({url})")
            return history

        rows = re.findall(
            r'<tr>\s*<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>\s*</tr>',
            tbody_match.group(1),
            re.DOTALL
        )

        # 取最后 lookback_days 条记录
        for raw_date, raw_price in rows[-lookback_days:]:
            try:
                date_key = parse_date_str(re.sub(r'<[^>]+>', '', raw_date))
                price_val = round(float(re.sub(r'[^0-9.]', '', raw_price)), 2)
                history[date_key] = price_val
            except (ValueError, TypeError):
                continue

    except Exception as e:
        print(f"警告: 抓取 [{col_name}] 历史数据失败 ({url}): {e}")

    return history


def update_datasets():
    # 1. 获取总览页今日数据及子页面链接
    records, subpage_links = fetch_overview_and_links()

    # 2. 遍历子页面，拉取近 LOOKBACK_DAYS 天数据进行核对与补录
    print(f"开始核对过去 {LOOKBACK_DAYS} 天历史数据（共 {len(subpage_links)} 个子页面）...")
    for col_name, url in subpage_links.items():
        hist = fetch_subpage_history(col_name, url, lookback_days=LOOKBACK_DAYS)
        for date_key, val in hist.items():
            records.setdefault(date_key, {})[col_name] = val
        time.sleep(0.5)  # 轻微延时，避免触发频率限制

    # 过滤掉空日期
    records = {d: vals for d, vals in records.items() if vals}
    if not records:
        print("未抓取到有效价格数据，请检查网页结构。")
        return

    csv_file = 'data.csv'
    excel_file = 'data.xlsx'

    # 3. 读取现有数据并以 Date 为索引进行单元格级更新（既能补录/更正，又不丢失已有列）
    if os.path.exists(csv_file):
        df = pd.read_csv(csv_file, dtype={'Date': str})
        df = df.drop_duplicates(subset=['Date'], keep='last').set_index('Date')
    else:
        df = pd.DataFrame()
        df.index.name = 'Date'

    for date_key, col_vals in records.items():
        for col_name, val in col_vals.items():
            df.loc[date_key, col_name] = val

    df = df.reset_index()

    # 4. 按原有规则排序列：硬件 -> 内存 -> Token
    hardware_cols = [col for col in df.columns if 'GPU-hour' in col]
    ram_cols = [col for col in df.columns if 'GB' in col]
    token_cols = [col for col in df.columns if 'tokens' in col]
    final_cols = ['Date'] + hardware_cols + ram_cols + token_cols
    final_cols = [col for col in final_cols if col in df.columns]

    df = df[final_cols].sort_values('Date')

    # 5. 统一格式化为两位小数
    for col in df.columns:
        if col != 'Date':
            df[col] = df[col].apply(
                lambda x: f"{float(x):.2f}" if pd.notnull(x) and str(x).strip() != "" else ""
            )

    df.to_csv(csv_file, index=False)
    df.to_excel(excel_file, index=False)
    print(f"数据更新与核对完成，本次涉及日期: {sorted(records.keys())}")


if __name__ == "__main__":
    update_datasets()
