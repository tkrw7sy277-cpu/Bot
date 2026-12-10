import os
import time
import requests

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
EXCHANGES = {"Binance": "binance", "OKX": "okx", "Bybit": "bybit"}
TARGETS = ["BTC", "USDT", "USDC"]
DAYS = 30  # 想看近 1 天可改為 1


def get_delta(slug, symbol, days):
    data = requests.get(f"https://api.llama.fi/protocol/{slug}", timeout=20).json()
    cutoff = int(time.time()) - days * 86400
    pts = sorted(
        (int(i["date"]), float(i["tokens"][symbol]))
        for i in (data.get("tokens") or [])
        if i.get("date") and symbol in (i.get("tokens") or {})
    )
    if len(pts) < 2:
        return 0.0
    past = [p[1] for p in pts if p[0] <= cutoff]
    return pts[-1][1] - (past[-1] if past else pts[0][1])


def main():
    if not WEBHOOK_URL:
        raise ValueError("缺少 DISCORD_WEBHOOK_URL，請先在 GitHub Secrets 設定。")

    lines = [f"📊 **近 {DAYS} 日交易所淨變動統計（DefiLlama）**", ""]
    for sym in TARGETS:
        lines.append(f"**{sym}**")
        total = 0.0
        for name, slug in EXCHANGES.items():
            d = get_delta(slug, sym, DAYS)
            total += d
            icon = "🔵" if d >= 0 else "🟠"
            fmt = f"{d:+,.2f}" if sym == "BTC" else f"{d:+,.0f}"
            lines.append(f"{icon} {name}　{fmt} {sym}")
        t_icon = "🔵" if total >= 0 else "🟠"
        t_fmt = f"{total:+,.2f}" if sym == "BTC" else f"{total:+,.0f}"
        lines.append(f"**三家合計** {t_icon} **{t_fmt} {sym}**\n")

    lines.append("僅供參考，非投資建議")
    resp = requests.post(WEBHOOK_URL, json={"content": "\n".join(lines)}, timeout=20)
    resp.raise_for_status()
    print("推播成功，狀態碼：", resp.status_code)


if __name__ == "__main__":
    main()
