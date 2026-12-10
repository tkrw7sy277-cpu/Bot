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

# DefiLlama 交易所代號（Binance 在 DefiLlama 的完整儲備代號為 binance-cex）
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

# 幣別同義詞（避免不同鏈上寫成 WBTC / BTCB / WETH 被漏算，若只想看原生幣可只留原名）
SYMBOL_ALIASES = {
    "BTC": {"BTC", "WBTC", "BTCB"},
    "ETH": {"ETH", "WETH", "STETH"},
    "SOL": {"SOL", "WSOL"},
    "USDT": {"USDT"},
    "USDC": {"USDC"},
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
    if now_tw.weekday() == 0:  # 每週一
        windows.append(7)
    if now_tw.day == 1:  # 每月 1 號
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


def extract_aggregated_points(data: dict, symbol: str):
    """
    從 DefiLlama protocol 回傳資料中提取時間序列。
    優先從 chainTvls 依時間戳記加總所有鏈上的目標幣種數量（解決 Binance 跨鏈儲備分散問題）；
    若 chainTvls 無 tokens 資料，則退回讀取頂層 tokens。
    """
    aliases = SYMBOL_ALIASES.get(symbol, {symbol})
    ts_totals: dict[int, float] = {}

    chain_tvls = data.get("chainTvls")
    if isinstance(chain_tvls, dict):
        for chain_name, cdata in chain_tvls.items():
            # 排除 borrowed / staking / pool2 等重複計算衍生分類
            if "-" in chain_name or not isinstance(cdata, dict):
                continue
            ctokens = cdata.get("tokens")
            if not isinstance(ctokens, list):
                continue
            for item in ctokens:
                if not isinstance(item, dict):
                    continue
                ts = item.get("date")
                tmap = item.get("tokens")
                if ts is None or not isinstance(tmap, dict):
                    continue
                # 將時間戳記對齊到當日 UTC 00:00（86400 秒），避免不同鏈相差幾秒無法相加
                day_ts = (int(ts) // 86400) * 86400
                day_sum = 0.0
                matched = False
                for k, v in tmap.items():
                    if k.upper() in aliases and isinstance(v, (int, float)):
                        day_sum += float(v)
                        matched = True
                if matched:
                    ts_totals[day_ts] = ts_totals.get(day_ts, 0.0) + day_sum

    if not ts_totals and isinstance(data.get("tokens"), list):
        for item in data["tokens"]:
            if not isinstance(item, dict):
                continue
            ts = item.get("date")
            tmap = item.get("tokens")
            if ts is None or not isinstance(tmap, dict):
                continue
            day_ts = (int(ts) // 86400) * 86400
            day_sum = 0.0
            matched = False
            for k, v in tmap.items():
                if k.upper() in aliases and isinstance(v, (int, float)):
                    day_sum += float(v)
                    matched = True
            if matched:
                ts_totals[day_ts] = ts_totals.get(day_ts, 0.0) + day_sum

    pts = sorted(ts_totals.items(), key=lambda x: x[0])
    return pts


def calc_delta_and_span(pts, days: int):
    if len(pts) < 2:
        return None, None, None
    latest_ts, latest_val = pts[-1]
    cutoff = latest_ts - days * 86400
    past = [p for p in pts if p[0] <= cutoff]
    if not past:
        start_ts, start_val = pts[0]
    else:
        start_ts, start_val = past[-1]
    if start_ts == latest_ts:
        return None, None, None
    return latest_val - start_val, start_ts, latest_ts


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
    """
    從 Farside Investors 抓取最新一個交易日的美國現貨 ETF 淨流入/流出（單位：百萬美元）。
    asset: 'btc' 或 'eth'
    回傳: (date_label, net_usd_millions) 或 (None, None)
    """
    url = f"https://farside.co.uk/{asset}/"
    try:
        html = fetch_response(url).text
        soup = BeautifulSoup(html, "html.parser")
        latest_date = None
        latest_total = None

        for tr in soup.find_all("tr"):
            cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
            if len(cells) < 3:
                continue
            first = cells[0]
            # 尋找像 "09 Dec 2026" 或 "9 Dec 2026" 的交易日列
            m = re.match(r"^(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})$", first)
            if not m:
                continue
            # 最後一欄通常是當日 Total（若最後一欄為空則往前找最後一個有效數字）
            val = None
            for c in reversed(cells[1:]):
                parsed = parse_farside_number(c)
                if parsed is not None:
                    val = parsed
                    break
            if val is not None:
                dt = datetime.strptime(first, "%d %b %Y")
                latest_date = f"{dt.month}/{dt.day}"
                latest_total = val

        return latest_date, latest_total
    except Exception as e:
        print(f"[警告] 美國現貨 {asset.upper()} ETF 抓取失敗：{e}")
        return None, None


def build_report_for_days(
    days: int,
    ex_series: dict,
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
            pts = ex_series[name].get(sym, [])
            delta, s_ts, e_ts = calc_delta_and_span(pts, days)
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

        # 美國現貨 ETF 欄位（BTC 與 ETH）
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

    # 抓取美國現貨 BTC & ETH ETF 最新日淨流
    etf_data = {
        "BTC": fetch_us_spot_etf("btc"),
        "ETH": fetch_us_spot_etf("eth"),
    }

    # 抓取三家交易所儲備歷史
    ex_series = {}
    for name, slug in EXCHANGES.items():
        try:
            data = fetch_response(f"https://api.llama.fi/protocol/{slug}").json()
            ex_series[name] = {sym: extract_aggregated_points(data, sym) for sym, _ in COINS}
            print(
                f"[成功] {name} -> "
                + ", ".join(f"{s}:{len(ex_series[name][s])}天" for s, _ in COINS)
            )
        except Exception as e:
            print(f"[警告] {name} 抓取失敗：{e}")
            ex_series[name] = {sym: [] for sym, _ in COINS}

    for days in windows:
        msg = build_report_for_days(days, ex_series, prices, etf_data, now_tw)
        for i in range(0, len(msg), 1900):
            resp = requests.post(WEBHOOK_URL, json={"content": msg[i:i+1900]}, timeout=20)
            resp.raise_for_status()
        print(f"已推播近 {days} 日報表")
        time.sleep(1)


if __name__ == "__main__":
    main()
