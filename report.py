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

# DefiLlama 交易所代號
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

# 單一交易所單一週期的合理變動上限（防範快照異常／缺漏造成的極端跳動）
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
    return f"{sign
