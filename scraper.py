"""每天抓取各股「主力買賣超」，記錄 (合計買超張數 - 合計賣超張數) 到 data/主力淨買超.csv
來源：富邦 e-brokerdj 券商分點進出明細（近一日）
"""
import os
import re
import time

import pandas as pd
import requests
from bs4 import BeautifulSoup

OUT_FILE = "data/主力淨買超.csv"
URL = "https://fubon-ebrokerdj.fbs.com.tw/z/zc/zco/zco_{code}.djhtm"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
INCLUDE_OTC = False   # 要連上櫃股票一起抓，改成 True
START_CODE = "1101"
SLEEP_SEC = 1.0       # 每檔之間停頓，避免給網站造成負擔


def get_stock_list():
    """從證交所／櫃買中心開放資料取得股票代號與名稱。"""
    urls = ["https://openapi.twse.com.tw/v1/opendata/t187ap03_L"]
    if INCLUDE_OTC:
        urls.append("https://openapi.tpex.org.tw/v1/mopsfin_t187ap03_O")
    rows = []
    for u in urls:
        data = requests.get(u, headers=HEADERS, timeout=30).json()
        for d in data:
            code = str(d.get("公司代號", "")).strip()
            name = str(d.get("公司簡稱", "")).strip()
            if re.fullmatch(r"\d{4}", code) and code >= START_CODE:
                rows.append((code, name))
    return sorted(set(rows))


def fetch_one(code):
    """回傳 (資料日期, 淨買超)；抓不到回傳 (None, None)。"""
    for _ in range(3):
        try:
            r = requests.get(URL.format(code=code), headers=HEADERS, timeout=30)
            html = r.content.decode("cp950", errors="ignore")  # 網頁是 Big5 編碼
            text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
            buy = re.search(r"合計買超張數\s*([\d,]+)", text)
            sell = re.search(r"合計賣超張數\s*([\d,]+)", text)
            day = re.search(r"最後更新日[：:]\s*(\d{4}/\d{2}/\d{2})", text)
            if buy and sell and day:
                net = int(buy.group(1).replace(",", "")) - int(sell.group(1).replace(",", ""))
                return day.group(1), net
            return None, None  # 頁面沒有資料（例如已下市、無交易）
        except Exception:
            time.sleep(3)
    return None, None


def main():
    stocks = get_stock_list()
    print(f"共 {len(stocks)} 檔")
    results, date = {}, None
    for i, (code, name) in enumerate(stocks, 1):
        d, net = fetch_one(code)
        if d:
            date = date or d
            results[code] = net
        if i % 100 == 0:
            print(f"進度 {i}/{len(stocks)}")
        time.sleep(SLEEP_SEC)

    if not date:
        raise SystemExit("沒有抓到任何資料，結束（不寫檔）")

    os.makedirs("data", exist_ok=True)
    if os.path.exists(OUT_FILE):
        df = pd.read_csv(OUT_FILE, dtype={"代號": str}, encoding="utf-8-sig")
    else:
        df = pd.DataFrame({"代號": [c for c, _ in stocks], "名稱": [n for _, n in stocks]})

    if date in df.columns:
        print(f"{date} 已經記錄過（可能今天還沒更新或是假日），不重複寫入")
        return

    # 新上市的股票補一列
    known = set(df["代號"])
    new_rows = [{"代號": c, "名稱": n} for c, n in stocks if c not in known]
    if new_rows:
        df = pd.concat([df, pd.DataFrame(new_rows)], ignore_index=True)

    df[date] = df["代號"].map(results)
    df.sort_values("代號").to_csv(OUT_FILE, index=False, encoding="utf-8-sig")
    print(f"已寫入 {date}，共 {len(results)} 檔有資料")


if __name__ == "__main__":
    main()
