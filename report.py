import os
import time
from datetime import datetime, timezone, timedelta
import requests

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
TZ_TW = timezone(timedelta(hours=8))

# 想看幾天就改這裡（例如 1、7、30）
DAYS = 7

# 交易所設定（若某家在免費端點抓不到歷史代幣陣列，可先註解掉避免畫面出現「無」）
EXCHANGES = {
    "OKX": "okx",
    "Bybit": "bybit",
    # "Binance": "binance",
}

COINS = [
    ("BTC", "bitcoin"),
    ("ETH", "ethereum"),
    ("SOL", "solana"),
    ("USDT", "tether"),
    ("USDC", "usd-coin"),
]

PRICE_COINS = ["BTC", "ETH", "SOL"]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; CexFlowBot/3.0)",
    "Accept": "application/json",
}


def fetch_json(url: str, retries: int = 3):
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=25)
            resp.raise_for_status()
            if not resp.text.strip():
                raise ValueError("回傳內容為空")
            return resp.json()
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
        data = fetch_json(url)
        for sym, cg_id in target_map.items():
            p = (data.get(cg_id) or {}).get("usd")
            prices[sym] = float(p) if isinstance(p, (int, float)) else None
    except Exception as e:
        print(f"[警告] 價格抓取失敗：{e}")
        for sym in target_map:
            prices[sym] = None
    return prices


def fmt_usd(amount: float, price: float | None) -> str:
    if price is None:
        return ""
    usd = amount * price
    sign = "+" if usd >= 0 else "-"
    val = abs(usd)
    if val >= 1e8:
        return f"（約 {sign}${val / 1e8:.2f}億）"
    if val >= 1e4:
        return f"（約 {sign}${val / 1e4:.0f}萬）"
    return f"（約 {sign}${val:,.0f}）"


def extract_points(data: dict, symbol: str):
    pts = []
    raw_tokens = data.get("tokens")
    if isinstance(raw_tokens, list):
        for item in raw_tokens:
            if not isinstance(item, dict):
                continue
            ts = item.get("date")
            tmap = item.get("tokens")
            if ts is not None and isinstance(tmap, dict) and symbol in tmap:
                val = tmap[symbol]
                if isinstance(val, (int, float)):
                    pts.append((int(ts), float(val)))

    if not pts and isinstance(data.get("chainTvls"), dict):
        for _, cdata in data["chainTvls"].items():
            if not isinstance(cdata, dict):
                continue
            ctokens = cdata.get("tokens")
            if isinstance(ctokens, list):
                for item in ctokens:
                    if not isinstance(item, dict):
                        continue
                    ts = item.get("date")
                    tmap = item.get("tokens")
                    if ts is not None and isinstance(tmap, dict) and symbol in tmap:
                        val = tmap[symbol]
                        if isinstance(val, (int, float)):
                            pts.append((int(ts), float(val)))

    pts.sort(key=lambda x: x[0])
    return pts


def calc_delta_and_span(pts, days: int):
    if len(pts) < 2:
        return None, None, None
    now_ts = int(time.time())
    cutoff = now_ts - days * 86400
    latest_ts, latest_val = pts[-1]
    past = [p for p in pts if p[0] <= cutoff]
    if not past:
        return None, None, None
    start_ts, start_val = past[-1]
    return latest_val - start_val, start_ts, latest_ts


def fmt_qty(val: float, symbol: str) -> str:
    if symbol == "BTC":
        return f"{val:+,.2f} BTC"
    if symbol == "ETH":
        return f"{val:+,.1f} ETH"
    if symbol == "SOL":
        return f"{val:+,.0f} SOL"
    return f"{val:+,.0f} {symbol}"


def send_chunks(webhook_url: str, lines: list[str]):
    chunks = []
    current = ""
    for line in lines:
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > 1900:
            if current:
                chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)

    for chunk in chunks:
        resp = requests.post(webhook_url, json={"content": chunk}, timeout=20)
        resp.raise_for_status()


def main():
    if not WEBHOOK_URL:
        raise ValueError("缺少 DISCORD_WEBHOOK_URL")

    prices = get_prices_usd()
    ex_series = {}
    for name, slug in EXCHANGES.items():
        try:
            data = fetch_json(f"https://api.llama.fi/protocol/{slug}")
            ex_series[name] = {sym: extract_points(data, sym) for sym, _ in COINS}
        except Exception as e:
            print(f"[警告] {name} 抓取失敗：{e}")
            ex_series[name] = {sym: [] for sym, _ in COINS}

    lines = [
        f"📊 **交易所資金流向（近 {DAYS} 日）**",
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
            delta, s_ts, e_ts = calc_delta_and_span(pts, DAYS)
            if delta is None:
                continue
            has_any = True
            total += delta
            if s_ts and (min_ts is None or s_ts < min_ts):
                min_ts = s_ts
            if e_ts and (max_ts is None or e_ts > max_ts):
                max_ts = e_ts

            icon = "🔵" if delta >= 0 else "🟠"
            usd_str = fmt_usd(delta, price)
            lines.append(f"{icon} {name} {fmt_qty(delta, sym)}{usd_str}")

        if has_any:
            t_icon = "🔵" if total >= 0 else "🟠"
            t_usd = fmt_usd(total, price)
            lines.append(f"合計 {t_icon} **{fmt_qty(total, sym)}**{t_usd}")
        else:
            lines.append("合計 ⚪ 暫無資料")
        lines.append("")

    now_tw = datetime.now(TZ_TW)
    if min_ts and max_ts:
        s_str = datetime.fromtimestamp(min_ts, tz=TZ_TW).strftime("%m/%d %H:%M")
        e_str = datetime.fromtimestamp(max_ts, tz=TZ_TW).strftime("%m/%d %H:%M")
        lines.append(f"以下數據時間：{s_str} ～ {e_str}（更新：{now_tw.strftime('%m/%d %H:%M')}）")
    else:
        lines.append(f"以下數據時間：近 {DAYS} 日（更新：{now_tw.strftime('%m/%d %H:%M')}）")

    send_chunks(WEBHOOK_URL, lines)
    print("推播完成")


if __name__ == "__main__":
    main()
