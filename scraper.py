"""每天抓取各股「主力買賣超」，記錄 (合計買超張數 - 合計賣超張數) 到 data/主力淨買超.csv
來源：富邦 e-brokerdj 券商分點進出明細（近一日）
v2：多條線同時抓、即時顯示進度、整數輸出、同一天重跑會覆蓋該欄
"""
import os
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
import requests
from bs4 import BeautifulSoup

OUT_FILE = "data/主力淨買超.csv"
URL = "https://fubon-ebrokerdj.fbs.com.tw/z/zc/zco/zco_{code}.djhtm"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
INCLUDE_OTC = True    # 是否連上櫃股票一起抓（不要上櫃就改成 False）
START_CODE = "1101"
WORKERS = 5           # 同時抓幾檔（想更保守就改成 3，想更快改成 8）
SLEEP_SEC = 0.2       # 每條線抓完一檔後的停頓
TIMEOUT = 15          # 單次請求最久等幾秒


CUSTOM_FILE = "stocks.csv"   # 你自己整理的股票清單（前兩欄：代號、名稱）


def load_custom_list():
    """讀取 stocks.csv，用來補上證交所清單沒有的股票（創新板、上櫃等）。沒有這個檔案就略過。"""
    if not os.path.exists(CUSTOM_FILE):
        return []
    try:
        df = pd.read_csv(CUSTOM_FILE, dtype=str, encoding="utf-8-sig")
    except UnicodeDecodeError:
        df = pd.read_csv(CUSTOM_FILE, dtype=str, encoding="cp950")
    rows = []
    for _, r in df.iterrows():
        code = str(r.iloc[0]).strip()
        name = ""
        if df.shape[1] > 1 and pd.notna(r.iloc[1]):
            name = str(r.iloc[1]).strip()
        if re.fullmatch(r"\d{4}", code):
            rows.append((code, name))
    return rows


def get_openapi_list():
    """證交所開放資料：上市公司基本資料（第一版就是用這個，已驗證可用）。"""
    data = requests.get("https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
                        headers=HEADERS, timeout=30).json()
    rows = []
    for d in data:
        code = str(d.get("公司代號", "")).strip()
        name = str(d.get("公司簡稱", "")).strip()
        if re.fullmatch(r"\d{4}", code) and code >= START_CODE:
            rows.append((code, name))
    return rows


def get_isin_list(mode):
    """證交所「國際證券辨識號碼一覽表」：mode=2 上市（含創新板）、mode=4 上櫃。新掛牌的股票會自動出現。"""
    url = f"https://isin.twse.com.tw/isin/C_public.jsp?strMode={mode}"
    r = requests.get(url, headers=HEADERS, timeout=30)
    soup = BeautifulSoup(r.content.decode("cp950", errors="ignore"), "html.parser")
    rows, markets, section = [], Counter(), ""
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if not tds:
            continue
        if len(tds) <= 1:                      # 分類標題列，例如「股票」「ETF」
            section = tds[0].get_text(strip=True)
            continue
        if section != "股票":
            continue
        parts = re.split(r"\s+", tds[0].get_text(strip=True), maxsplit=1)
        code = parts[0]
        name = parts[1] if len(parts) > 1 else ""
        if re.fullmatch(r"\d{4}", code) and code >= START_CODE:
            rows.append((code, name))
            if len(tds) > 3:
                markets[tds[3].get_text(strip=True)] += 1
    return rows, markets


def get_stock_list():
    """合併三個來源：證交所開放資料、ISIN 清單（上市／創新板／上櫃）、你自己的 stocks.csv。"""
    merged = {}

    custom = load_custom_list()
    merged.update(dict(custom))

    isin_all = []
    modes = [(2, "上市")] + ([(4, "上櫃")] if INCLUDE_OTC else [])
    for mode, label in modes:
        try:
            rows, markets = get_isin_list(mode)
            print(f"ISIN {label}清單：{len(rows)} 檔 {dict(markets)}", flush=True)
            isin_all += rows
        except Exception as e:
            print(f"ISIN {label}清單取得失敗，略過（{e}）", flush=True)
    merged.update(dict(isin_all))

    openapi = []
    try:
        openapi = get_openapi_list()
        print(f"證交所開放資料：{len(openapi)} 檔", flush=True)
    except Exception as e:
        print(f"證交所開放資料取得失敗，略過（{e}）", flush=True)
    merged.update(dict(openapi))  # 名稱以證交所開放資料為準

    if not merged:
        raise SystemExit("三個股票清單來源都失敗，結束")
    print(f"stocks.csv：{len(custom)} 檔；合計 {len(merged)} 檔", flush=True)
    return sorted(merged.items())


def fetch_one(code):
    """回傳 (資料日期, 淨買超)；抓不到回傳 (None, None)。"""
    result = (None, None)
    for attempt in range(3):
        try:
            r = requests.get(URL.format(code=code), headers=HEADERS, timeout=TIMEOUT)
            html = r.content.decode("cp950", errors="ignore")  # 網頁是 Big5 編碼
            text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
            buy = re.search(r"合計買超張數\s*([\d,]+)", text)
            sell = re.search(r"合計賣超張數\s*([\d,]+)", text)
            day = re.search(r"最後更新日[：:]\s*(\d{4}/\d{2}/\d{2})", text)
            if buy and sell and day:
                net = int(buy.group(1).replace(",", "")) - int(sell.group(1).replace(",", ""))
                result = (day.group(1), net)
            break  # 頁面有回應就不重試（沒資料的股票重試也沒用）
        except Exception:
            time.sleep(2 * (attempt + 1))
    time.sleep(SLEEP_SEC)
    return result


def main():
    stocks = get_stock_list()
    total = len(stocks)
    print(f"共 {total} 檔，同時抓 {WORKERS} 檔", flush=True)

    results, dates = {}, Counter()
    done = 0
    start = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(fetch_one, code): code for code, _ in stocks}
        for fut in as_completed(futures):
            code = futures[fut]
            d, net = fut.result()
            if d:
                dates[d] += 1
                results[code] = (d, net)
            done += 1
            if done % 100 == 0 or done == total:
                print(f"進度 {done}/{total}，已用 {int(time.time() - start)} 秒", flush=True)

    if not dates:
        raise SystemExit("沒有抓到任何資料，結束（不寫檔）")

    date = dates.most_common(1)[0][0]  # 以多數股票的日期為準
    values = {c: net for c, (d, net) in results.items() if d == date}
    print(f"資料日期 {date}，有資料 {len(values)} 檔，無資料 {total - len(values)} 檔", flush=True)

    os.makedirs("data", exist_ok=True)
    if os.path.exists(OUT_FILE):
        df = pd.read_csv(OUT_FILE, dtype={"代號": str}, encoding="utf-8-sig")
    else:
        df = pd.DataFrame({"代號": [c for c, _ in stocks], "名稱": [n for _, n in stocks]})

    # 新上市的股票補一列
    known = set(df["代號"])
    new_rows = [{"代號": c, "名稱": n} for c, n in stocks if c not in known]
    if new_rows:
        df = pd.concat([df, pd.DataFrame(new_rows)], ignore_index=True)

    df[date] = df["代號"].map(values)  # 同一天重跑會直接覆蓋該欄

    # 數字欄位統一成整數（沒資料的留空白）
    for c in df.columns:
        if c not in ("代號", "名稱"):
            df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int64")

    df = df.sort_values("代號")
    df.to_csv(OUT_FILE, index=False, encoding="utf-8-sig")
    print(f"已寫入 {OUT_FILE}", flush=True)


if __name__ == "__main__":
    main()
