import os
import time
from datetime import datetime, timezone, timedelta
import requests

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
TZ_TW = timezone(timedelta(hours=8))

# 同時計算近 1 天、近 7 天、近 30 天
WINDOWS = [1, 7, 30]

# 交易所設定（DefiLlama slug）
EXCHANGES = {
    "Binance": "binance",
    "OKX": "okx",
    "Bybit": "bybit",
}

# 追蹤幣種與 CoinGecko ID
COINS = [
    ("BTC", "bitcoin"),
    ("ETH", "ethereum"),
    ("SOL", "solana"),

    ("USDT", "tether"),
    ("USDC", "usd-coin"),
]

# 美國現貨 ETF 備註（可自行填入最新數據，不想顯示可留空 ""）
ETF_NOTES = {
    "BTC": "美國現貨 ETF：可填入最新淨流（例：1D +$1.77億 / 7D ...）",
    "ETH": "美國現貨 ETF：可填入最新淨流（例：1D +$614萬 / 7D ...）",
    "SOL": "",
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; CexFlowBot/2.1)",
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


def get_market_caps():
    ids = ",".join(cg_id for _, cg_id in COINS)
    url = (
        "https://api.coingecko.com/api/v3/simple/price"
        f"?ids={ids}&vs_currencies=usd&include_market_cap=true"
    )
    caps = {}
    try:
        data = fetch_json(url)
        for sym, cg_id in COINS:
            mcap = (data.get(cg_id) or {}).get("usd_market_cap")
            caps[sym] = float(mcap) if isinstance(mcap, (int, float)) else None
    except Exception as e:
        print(f"[警告] 市值抓取失敗：{e}")
        for sym, _ in COINS:
            caps[sym] = None
    return caps


def fmt_mcap(mcap):
    if mcap is None:
        return "市值未知"
    if mcap >= 1e12:
        return f"市值約 ${mcap / 1e12:.2f}兆"
    if mcap >= 1e9:
        return f"市值約 ${mcap / 1e9:.1f}B"
    return f"市值約 ${mcap / 1e6:.0f}M"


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


def fmt_amount(val, symbol: str) -> str:
    if val is None:
        return "暫無資料"
    if symbol == "BTC":
        return f"{val:+,.2f} BTC"
    if symbol == "ETH":
        return f"{val:+,.1f} ETH"
    if symbol == "SOL":
        return f"{val:+,.0f} SOL"
    return f"{val:+,.0f} {symbol}"


def fmt_short_amount(val, symbol: str) -> str:
    if val is None:
        return "無"
    if symbol == "BTC":
        return f"{val:+,.1f}"
    if symbol == "ETH":
        return f"{val:+,.0f}"
    if symbol == "SOL":
        return f"{val:+,.0f}"
    return f"{val:+,.0f}"


def fmt_ts(ts):
    if not ts:
        return "--"
    return datetime.fromtimestamp(ts, tz=TZ_TW).strftime("%m/%d %H:%M")


def send_discord_chunks(webhook_url: str, lines: list[str]):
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

    for idx, chunk in enumerate(chunks, start=1):
        resp = requests.post(webhook_url, json={"content": chunk}, timeout=20)
        resp.raise_for_status()
        print(f"已發送第 {idx}/{len(chunks)} 段，狀態碼：{resp.status_code}")


def main():
    if not WEBHOOK_URL:
        raise ValueError("缺少 DISCORD_WEBHOOK_URL")

    now_tw = datetime.now(TZ_TW)
    start_30d_tw = now_tw - timedelta(days=30)
    mcaps = get_market_caps()

    ex_series = {}
    for name, slug in EXCHANGES.items():
        try:
            data = fetch_json(f"https://api.llama.fi/protocol/{slug}")
            ex_series[name] = {sym: extract_points(data, sym) for sym, _ in COINS}
        except Exception as e:
            print(f"[警告] {name} 抓取失敗：{e}")
            ex_series[name] = {sym: [] for sym, _ in COINS}

    lines = [
        "📊 **交易所資金流向多週期總覽（1D / 7D / 30D）**",
        f"🕒 基準時間：{now_tw.strftime('%Y/%m/%d %H:%M')}（最長往前追溯至 {start_30d_tw.strftime('%m/%d %H:%M')}，GMT+8）",
        "圖例：🔵 淨流入交易所　🟠 淨流出交易所",
        "",
    ]

    for sym, _ in COINS:
        lines.append(f"**{sym}**（{fmt_mcap(mcaps.get(sym))}）")

        for days in WINDOWS:
            total = 0.0
            has_valid = False
            min_s = None
            max_e = None
            ex_parts = []

            for name in EXCHANGES:
                pts = ex_series[name].get(sym, [])
                delta, s_ts, e_ts = calc_delta_and_span(pts, days)
                if delta is None:
                    ex_parts.append(f"{name}:無")
                else:
                    has_valid = True
                    total += delta
                    if s_ts and (min_s is None or s_ts < min_s):
                        min_s = s_ts
                    if e_ts and (max_e is None or e_ts > max_e):
                        max_e = e_ts
                    icon = "🔵" if delta >= 0 else "🟠"
                    ex_parts.append(f"{name}{icon}{fmt_short_amount(delta, sym)}")

            if has_valid:
                t_icon = "🔵" if total >= 0 else "🟠"
                span_str = f" [{fmt_ts(min_s)}→{fmt_ts(max_e)}]" if min_s and max_e else ""
                lines.append(
                    f"• **{days}D合計** {t_icon} **{fmt_amount(total, sym)}**{span_str}（{' / '.join(ex_parts)}）"
                )
            else:
                lines.append(f"• **{days}D合計** ⚪ 暫無資料")

        etf_txt = ETF_NOTES.get(sym, "").strip()
        if etf_txt:
            lines.append(f"🏦 {etf_txt}")
        lines.append("")

    lines.append("💡 判讀參考：幣種🟠＋穩定幣🔵常偏買盤承接；幣種🔵＋穩定幣🟠需留意拋壓或退場。")
    lines.append("資料來源：DefiLlama、CoinGecko｜僅供參考，非投資建議")

    send_discord_chunks(WEBHOOK_URL, lines)


if __name__ == "__main__":
    main()
