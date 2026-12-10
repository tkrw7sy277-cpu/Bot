def calc_chain_delta(chain_pts: list[tuple[int, float]], days: int):
    if len(chain_pts) < 2:
        return None, None, None
    latest_ts, latest_val = chain_pts[-1]
    cutoff = latest_ts - days * 86400
    past = [p for p in chain_pts if p[0] <= cutoff]
    if not past:
        return None, None, None
    start_ts, start_val = past[-1]
    if start_ts == latest_ts:
        return None, None, None
    return latest_val - start_val, start_ts, latest_ts


def get_exchange_symbol_delta(data: dict, symbol: str, days: int):
    """
    先針對每一條鏈各自計算淨變動（避免缺某天快照時把起點誤算成 0），
    再將各鏈淨變動相加。
    """
    aliases = SYMBOL_ALIASES.get(symbol, {symbol})
    chain_series: dict[str, list[tuple[int, float]]] = {}

    chain_tvls = data.get("chainTvls")
    if isinstance(chain_tvls, dict):
        for chain_name, cdata in chain_tvls.items():
            # 過濾衍生/重複統計的 chainTvls key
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

    # 若 chainTvls 沒有可用序列，退回頂層 tokens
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

    total_delta = 0.0
    has_any = False
    min_s = None
    max_e = None

    for _, pts in chain_series.items():
        d, s_ts, e_ts = calc_chain_delta(pts, days)
        if d is None:
            continue
        has_any = True
        total_delta += d
        if s_ts and (min_s is None or s_ts < min_s):
            min_s = s_ts
        if e_ts and (max_e is None or e_ts > max_e):
            max_e = e_ts

    if not has_any:
        return None, None, None
    return total_delta, min_s, max_e
