import os
import re
import time
from datetime import datetime, timezone, timedelta
import requests
from bs4 import BeautifulSoup

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
EVENT_NAME = os.environ.get("GITHUB_EVENT_NAME", "").strip()
TZ_TW = timezone(timedelta(hours=8))

# 手動按 Run workflow 測試時，是否一次發送 1、7、30 三則
FORCE_ALL_ON_MANUAL = True

EXCHANGES = {
    "Binance": "binance-cex",
    "OKX": "okx",
    "Bybit": "bybit",
}

COINS = [
    ("BTC", "bitcoin"),
    ("ETH", "ethereum"),
    ("SOL", "solana"),
    ("USDT", "tether"),
    ("USDC", "usd-coin"),
]

PRICE_COINS = ["BTC", "ETH", "SOL"]

SYMBOL_ALIASES = {
    "BTC": {"BTC", "WBTC", "BTCB"},
    "ETH": {"ETH", "WETH", "STETH"},
    "SOL": {"SOL", "WSOL"},
    "USDT": {"USDT"},
    "USDC": {"USDC"},
}

MAX_REASONABLE_DELTA = {
    "BTC": {1: 50000, 7: 150000, 30: 400000},
    "ETH": {1: 800000, 7: 2500000, 30: 6000000},
    "SOL": {1: 5000000, 7: 15000000, 30: 40000000},
    "USDT": {1: 5000000000, 7: 15000000000, 30: 40000000000},
    "USDC": {1: 5000000000, 7: 15000000000, 30: 40000000000},
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
}


def get_scheduled_windows(now_tw: datetime) -> list[int]:
    if EVENT_NAME == "workflow_dispatch" and FORCE_ALL_ON_MANUAL:
        return [1, 7, 30]

    windows = [1]
    if now_tw.weekday() == 0:
        windows.append(7)
    if now_tw.day == 1:
        windows.append(30)
    return windows


def fetch_response(url: str, retries: int = 3):
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=25)
            resp.raise_for_status()
            if not resp.text.strip():
                raise ValueError("回傳內容為空")
            return resp
        except Exception as e:
            last_err = e
            print(f"[重試 {attempt}/{retries}] {url} -> {e}")
            time.sleep(2 * attempt)
    raise RuntimeError(f"抓取失敗 {url}: {last_err}")


def get_prices_usd() -> dict:
    target_map = {sym: cg_id for sym, cg_id in COINS if sym in PRICE_COINS}
    ids = ",".join(target_map.values())
    url = f"https://api.coingecko.com/api/v3/simple/price?ids={ids}&vs_currencies=usd"
    prices = {}
    try:
        data = fetch_response(url).json()
        for sym, cg_id in target_map.items():
            p = (data.get(cg_id) or {}).get("usd")
            prices[sym] = float(p) if isinstance(p, (int, float)) else None
    except Exception as e:
        print(f"[警告] 價格抓取失敗：{e}")
        for sym in target_map:
            prices[sym] = None
    return prices


def fmt_usd_short(usd: float) -> str:
    sign = "+" if usd >= 0 else "-"
    val = abs(usd)
    if val >= 1e8:
        return f"{sign}${val / 1e8:.2f}億"
    if val >= 1e4:
        return f"{sign}${val / 1e4:,.0f}萬"
    return f"{sign}${val:,.0f}"


def fmt_usd_paren(amount: float, price: float | None) -> str:
    if price is None:
        return ""
    return f"（{fmt_usd_short(amount * price)}）"


def calc_chain_delta(chain_pts: list[tuple[int, float]], days: int):
    if len(chain_pts) < 2:
        return None, None, None
    now_ts = int(time.time())
    latest_ts, latest_val = chain_pts[-1]
    if now_ts - latest_ts > 3 * 86400:
        return None, None, None

    cutoff = latest_ts - days * 86400
    past = [p for p in chain_pts if p[0] <= cutoff]
    if not past:
        return None, None, None
    start_ts, start_val = past[-1]
    if start_ts == latest_ts:
        return None, None, None
    return latest_val - start_val, start_ts, latest_ts


def get_exchange_symbol_delta(ex_name: str, data: dict, symbol: str, days: int):
    aliases = SYMBOL_ALIASES.get(symbol, {symbol})
    chain_series: dict[str, list[tuple[int, float]]] = {}

    chain_tvls = data.get("chainTvls")
    if isinstance(chain_tvls, dict):
        for chain_name, cdata in chain_tvls.items():
            low_name = chain_name.lower()
            if any(tag in low_name for tag in ("-", "borrowed", "staking", "pool2", "treasury")):
                continue
            if not isinstance(cdata, dict):
                continue
            ctokens = cdata.get("tokens")
            if not isinstance(ctokens, list):
                continue

            pts = []
            for item in ctokens:
                if not isinstance(item, dict):
                    continue
                ts = item.get("date")
                tmap = item.get("tokens")
                if ts is None or not isinstance(tmap, dict):
                    continue
                day_sum = 0.0
                matched = False
                for k, v in tmap.items():
                    if k.upper() in aliases and isinstance(v, (int, float)):
                        day_sum += float(v)
                        matched = True
                if matched:
                    pts.append((int(ts), day_sum))

            if len(pts) >= 2:
                pts.sort(key=lambda x: x[0])
                chain_series[chain_name] = pts

    if not chain_series and isinstance(data.get("tokens"), list):
        pts = []
        for item in data["tokens"]:
            if not isinstance(item, dict):
                continue
            ts = item.get("date")
            tmap = item.get("tokens")
            if ts is None or not isinstance(tmap, dict):
                continue
            day_sum = 0.0
            matched = False
            for k, v in tmap.items():
                if k.upper() in aliases and isinstance(v, (int, float)):
                    day_sum += float(v)
                    matched = True
            if matched:
                pts.append((int(ts), day_sum))
        if len(pts) >= 2:
            pts.sort(key=lambda x: x[0])
            chain_series["default"] = pts

    max_cap = MAX_REASONABLE_DELTA.get(symbol, {}).get(days, float("inf"))
    total_delta = 0.0
    has_any = False
    min_s = None
    max_e = None

    for chain_name, pts in chain_series.items():
        d, s_ts, e_ts = calc_chain_delta(pts, days)
        if d is None:
            continue
        if abs(d) > max_cap:
            print(f"[跳過異常鏈] {ex_name}/{chain_name} {symbol} {days}D delta={d:+,.2f}")
            continue
        has_any = True
        total_delta += d
        if s_ts and (min_s is None or s_ts < min_s):
            min_s = s_ts
        if e_ts and (max_e is None or e_ts > max_e):
            max_e = e_ts

    if not has_any or abs(total_delta) > max_cap:
        return None, None, None
    return total_delta, min_s, max_e


def fmt_qty(val: float, symbol: str) -> str:
    if symbol == "BTC":
        return f"{val:+,.2f} BTC"
    if symbol == "ETH":
        return f"{val:+,.1f} ETH"
    if symbol == "SOL":
        return f"{val:+,.0f} SOL"
    return f"{val:+,.0f} {symbol}"


def parse_farside_number(cell_text: str):
    txt = cell_text.strip().replace(",", "")
    if not txt or txt in {"-", "—", "–", "N/A"}:
        return None
    neg = False
    if txt.startswith("(") and txt.endswith(")"):
        neg = True
        txt = txt[1:-1].strip()
    elif txt.startswith("-"):
        neg = True
        txt = txt[1:].strip()
    try:
        val = float(txt)
        return -val if neg else val
    except ValueError:
        return None


def fetch_us_spot_etf(asset: str):
    url = f"https://farside.co.uk/{asset}/"
    try:
        html = fetch_response(url).text
        soup = BeautifulSoup(html, "html.parser")
        date_rows = []
        header_cells = None

        for tr in soup.find_all("tr"):
            cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
            if len(cells) < 3:
                continue
            if cells[0].lower() == "date" and not header_cells:
                header_cells = cells
                continue
            m = re.match(r"^(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})$", cells[0])
            if m:
                date_rows.append(cells)

        print(f"[ETF {asset.upper()}] 表頭={header_cells}")
        if date_rows:
            print(f"[ETF {asset.upper()}] 倒數第2列={date_rows[-2] if len(date_rows) >= 2 else None}")
            print(f"[ETF {asset.upper()}] 最後一列={date_rows[-1]}")

        # 優先取最後一列 Total；若最後一列為 0 或未結算，往前找最近一個有非零 Total 的交易日
        latest_date = None
        latest_total = None
        fallback_date = None
        fallback_total = None

        for row in reversed(date_rows):
            dt = datetime.strptime(row[0], "%d %b %Y")
            d_label = f"{dt.month}/{dt.day}"
            # 找最後一欄有效數字（通常為 Total）
            val = None
            for c in reversed(row[1:]):
                parsed = parse_farside_number(c)
                if parsed is not None:
                    val = parsed
                    break
            if val is None:
                continue
            if fallback_date is None:
                fallback_date = d_label
                fallback_total = val
            if abs(val) > 0:
                latest_date = d_label
                latest_total = val
                break

        if latest_date is not None:
            return latest_date, latest_total
        return fallback_date, fallback_total
    except Exception as e:
        print(f"[警告] 美國現貨 {asset.upper()} ETF 抓取失敗：{e}")
        return None, None


def build_report_for_days(
    days: int,
    ex_raw_data: dict,
    prices: dict,
    etf_data: dict,
    now_tw: datetime,
) -> str:
    title_map = {
        1: "📊 **交易所資金流向（每日・近 1 日）**",
        7: "📊 **交易所資金流向（每週一・近 7 日）**",
        30: "📊 **交易所資金流向（每月 1 號・近 30 日）**",
    }
    lines = [
        title_map.get(days, f"📊 **交易所資金流向（近 {days} 日）**"),
        "🔵 流入交易所　🟠 流出交易所",
        "",
    ]

    min_ts = None
    max_ts = None

    for sym, _ in COINS:
        lines.append(f"**{sym}**")
        total = 0.0
        has_any = False
        price = prices.get(sym) if sym in PRICE_COINS else None

        for name in EXCHANGES:
            raw = ex_raw_data.get(name)
            if not raw:
                lines.append(f"⚪ {name} 暫無資料")
                continue

            delta, s_ts, e_ts = get_exchange_symbol_delta(name, raw, sym, days)
            if delta is None:
                lines.append(f"⚪ {name} 暫無資料")
                continue

            has_any = True
            total += delta
            if s_ts and (min_ts is None or s_ts < min_ts):
                min_ts = s_ts
            if e_ts and (max_ts is None or e_ts > max_ts):
                max_ts = e_ts

            icon = "🔵" if delta >= 0 else "🟠"
            usd_str = fmt_usd_paren(delta, price)
            lines.append(f"{icon} {name} {fmt_qty(delta, sym)}{usd_str}")

        if has_any:
            t_icon = "🔵" if total >= 0 else "🟠"
            t_usd = fmt_usd_paren(total, price)
            lines.append(f"三家合計 {t_icon} **{fmt_qty(total, sym)}**{t_usd}")
        else:
            lines.append("三家合計 ⚪ 暫無資料")

        if sym in etf_data:
            etf_date, etf_m = etf_data[sym]
            if etf_date is not None and etf_m is not None:
                etf_usd = etf_m * 1e6
                e_icon = "🔵" if etf_usd >= 0 else "🟠"
                coin_est = ""
                if price and price > 0:
                    est_qty = etf_usd / price
                    qty_txt = f"{est_qty:+,.0f} {sym}"
                    coin_est = f"（{qty_txt}）"
                lines.append(
                    f"美國現貨 ETF（{etf_date}） {e_icon} **{fmt_usd_short(etf_usd)}**{coin_est}"
                )
            else:
                lines.append("美國現貨 ETF ⚪ 尚未更新")

        lines.append("")

    if min_ts and max_ts:
        s_str = datetime.fromtimestamp(min_ts, tz=TZ_TW).strftime("%m/%d %H:%M")
        e_str = datetime.fromtimestamp(max_ts, tz=TZ_TW).strftime("%m/%d %H:%M")
        lines.append(f"以下數據時間：{s_str} ～ {e_str}（更新：{now_tw.strftime('%m/%d %H:%M')}）")
    else:
        lines.append(f"以下數據時間：近 {days} 日（更新：{now_tw.strftime('%m/%d %H:%M')}）")

    lines.append("資料來源：DefiLlama、Farside Investors｜僅供參考，非投資建議")
    return "\n".join(lines)


def main():
    if not WEBHOOK_URL:
        raise ValueError("缺少 DISCORD_WEBHOOK_URL")

    now_tw = datetime.now(TZ_TW)
    windows = get_scheduled_windows(now_tw)
    print(f"台灣時間 {now_tw.strftime('%Y-%m-%d %H:%M')}，本次執行週期：{windows}")

    prices = get_prices_usd()
    etf_data = {
        "BTC": fetch_us_spot_etf("btc"),
        "ETH": fetch_us_spot_etf("eth"),
    }

    ex_raw_data = {}
    for name, slug in EXCHANGES.items():
        try:
            ex_raw_data[name] = fetch_response(f"https://api.llama.fi/protocol/{slug}").json()
            print(f"[成功] {name} 原始資料已載入")
        except Exception as e:
            print(f"[警告] {name} 抓取失敗：{e}")
            ex_raw_data[name] = None

    for days in windows:
        msg = build_report_for_days(days, ex_raw_data, prices, etf_data, now_tw)
        for i in range(0, len(msg), 1900):
            resp = requests.post(WEBHOOK_URL, json={"content": msg[i:i+1900]}, timeout=20)
            resp.raise_for_status()
        print(f"已推播近 {days} 日報表")
        time.sleep(1)


if __name__ == "__main__":
    main()
