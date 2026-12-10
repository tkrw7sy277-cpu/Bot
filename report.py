import os
import time
import requests

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
EXCHANGES = {"Binance": "binance", "OKX": "okx", "Bybit": "bybit"}
TARGETS = ["BTC", "USDT", "USDC"]
DAYS = 7  # 想看近 1 天可改為 1

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; CexFlowBot/1.0)",
    "Accept": "application/json",
}


def fetch_json_with_retry(url: str, retries: int = 3):
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=25)
            resp.raise_for_status()
            text = resp.text.strip()
            if not text:
                raise ValueError("回傳內容為空")
            return resp.json()
        except Exception as e:
            last_err = e
            print(f"[重試 {attempt}/{retries}] {url} 失敗：{e}")
            time.sleep(2 * attempt)
    raise RuntimeError(f"無法取得有效 JSON：{url}（最後錯誤：{last_err}）")


def get_delta(slug: str, symbol: str, days: int):
    url = f"https://api.llama.fi/protocol/{slug}"
    data = fetch_json_with_retry(url)
    cutoff = int(time.time()) - days * 86400

    raw_series = data.get("tokens")
    pts = []
    if isinstance(raw_series, list):
        for i in raw_series:
            ts = i.get("date")
            tmap = i.get("tokens") or {}
            if ts is not None and symbol in tmap:
                pts.append((int(ts), float(tmap[symbol])))

    if len(pts) < 2:
        return None

    pts.sort(key=lambda x: x[0])
    past = [p[1] for p in pts if p[0] <= cutoff]
    baseline = past[-1] if past else pts[0][1]
    return pts[-1][1] - baseline


def main():
    if not WEBHOOK_URL:
        raise ValueError("缺少 DISCORD_WEBHOOK_URL，請先在 GitHub Secrets 設定。")

    lines = [f"📊 **近 {DAYS} 日交易所淨變動統計（DefiLlama）**", ""]
    for sym in TARGETS:
        lines.append(f"**{sym}**")
        total = 0.0
        has_valid = False
        for name, slug in EXCHANGES.items():
            try:
                d = get_delta(slug, sym, DAYS)
            except Exception as e:
                print(f"[警告] {name} {sym} 抓取失敗：{e}")
                d = None

            if d is None:
                lines.append(f"⚪ {name}　暫無資料")
            else:
                has_valid = True
                total += d
                icon = "🔵" if d >= 0 else "🟠"
                fmt = f"{d:+,.2f}" if sym == "BTC" else f"{d:+,.0f}"
                lines.append(f"{icon} {name}　{fmt} {sym}")

        if has_valid:
            t_icon = "🔵" if total >= 0 else "🟠"
            t_fmt = f"{total:+,.2f}" if sym == "BTC" else f"{total:+,.0f}"
            lines.append(f"**三家合計** {t_icon} **{t_fmt} {sym}**\n")
        else:
            lines.append("**三家合計** ⚪ 暫無資料\n")

    lines.append("僅供參考，非投資建議")
    resp = requests.post(WEBHOOK_URL, json={"content": "\n".join(lines)}, timeout=20)
    resp.raise_for_status()
    print("推播成功，狀態碼：", resp.status_code)


if __name__ == "__main__":
    main()
