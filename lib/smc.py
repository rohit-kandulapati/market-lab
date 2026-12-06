"""Pure-Python Smart Money Concepts (BOS/CHoCH, Order Blocks, FVGs, Liquidity, VWAP) and 5m bar builder."""
from datetime import datetime, timezone
from .yahoo import IST, session_minute


def _hm(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(IST).strftime("%H:%M")


def _day_str(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(IST).date().isoformat()


def bars5_from_pts(pts, open_px=None):
    """Resample 1-minute (ts, close, vol) points into 5-minute OHLC bars."""
    if not pts:
        return []
    buckets = {}
    for ts, px, vol in pts:
        b = (ts // 300) * 300
        if b not in buckets:
            buckets[b] = {"time": b, "open": px, "high": px, "low": px, "close": px, "volume": vol}
        else:
            row = buckets[b]
            if px > row["high"]:
                row["high"] = px
            if px < row["low"]:
                row["low"] = px
            row["close"] = px
            row["volume"] += vol
    out = [buckets[k] for k in sorted(buckets)]
    if open_px and out:
        out[0]["open"] = open_px
        out[0]["high"] = max(out[0]["high"], open_px)
        out[0]["low"] = min(out[0]["low"], open_px)
    return out


def _atr14(bars):
    if not bars:
        return 0.0
    alpha = 1.0 / 14.0
    val = bars[0]["high"] - bars[0]["low"]
    for i in range(1, len(bars)):
        pc = bars[i - 1]["close"]
        tr = max(bars[i]["high"] - bars[i]["low"], abs(bars[i]["high"] - pc), abs(bars[i]["low"] - pc))
        val = alpha * tr + (1.0 - alpha) * val
    return val


def _swings(bars, n=2):
    m = len(bars)
    out = []
    for i in range(n, m - n):
        hi_win = max(bars[k]["high"] for k in range(i - n, i + n + 1))
        lo_win = min(bars[k]["low"] for k in range(i - n, i + n + 1))
        if bars[i]["high"] == hi_win:
            out.append({"idx": i, "time": bars[i]["time"], "kind": "H", "price": bars[i]["high"], "confirmed_at": bars[i + n]["time"]})
        if bars[i]["low"] == lo_win:
            out.append({"idx": i, "time": bars[i]["time"], "kind": "L", "price": bars[i]["low"], "confirmed_at": bars[i + n]["time"]})
    return out


def _structure_events(bars, sw):
    sw_sorted = sorted(sw, key=lambda x: x["confirmed_at"])
    events = []
    trend = 0
    hi = lo = used_hi = used_lo = None
    j = 0
    for i, b in enumerate(bars):
        t = b["time"]
        while j < len(sw_sorted) and sw_sorted[j]["confirmed_at"] <= t:
            r = sw_sorted[j]
            if r["kind"] == "H":
                hi = r
            else:
                lo = r
            j += 1
        c = b["close"]
        if hi is not None and c > hi["price"] and used_hi != hi["time"]:
            events.append({"idx": i, "time": t, "type": "CHoCH" if trend < 0 else "BOS", "dir": "bull", "level": hi["price"]})
            trend, used_hi = 1, hi["time"]
        elif lo is not None and c < lo["price"] and used_lo != lo["time"]:
            events.append({"idx": i, "time": t, "type": "CHoCH" if trend > 0 else "BOS", "dir": "bear", "level": lo["price"]})
            trend, used_lo = -1, lo["time"]
    return events, trend


def _order_blocks(bars, events, lookback=300):
    start = max(0, len(bars) - lookback)
    sub = bars[start:]
    t_to_i = {b["time"]: idx for idx, b in enumerate(sub)}
    out = []
    for e in events:
        k = t_to_i.get(e["time"])
        if k is None:
            continue
        s = 1 if e["dir"] == "bull" else -1
        j = None
        for m in range(k - 1, max(k - 15, 0), -1):
            if (sub[m]["close"] < sub[m]["open"]) if s > 0 else (sub[m]["close"] > sub[m]["open"]):
                j = m
                break
        if j is None:
            continue
        lo, hi = sub[j]["low"], sub[j]["high"]
        after = sub[k + 1:]
        tested = any((b["low"] <= hi) if s > 0 else (b["high"] >= lo) for b in after)
        broken = any((b["close"] < lo) if s > 0 else (b["close"] > hi) for b in after)
        out.append({"dir": s, "lo": lo, "hi": hi, "time": sub[j]["time"], "formed": sub[k]["time"], "type": e["type"], "tested": tested, "broken": broken})
    return out


def _fvgs(bars, lookback=300):
    start = max(0, len(bars) - lookback)
    sub = bars[start:]
    out = []
    for i in range(2, len(sub)):
        if sub[i]["low"] > sub[i - 2]["high"]:
            out.append({"dir": 1, "lo": sub[i - 2]["high"], "hi": sub[i]["low"], "i": i})
        elif sub[i]["high"] < sub[i - 2]["low"]:
            out.append({"dir": -1, "lo": sub[i]["high"], "hi": sub[i - 2]["low"], "i": i})
    for g in out:
        after = sub[g["i"] + 1:]
        if g["dir"] > 0:
            touched = any(b["low"] <= g["hi"] for b in after)
            filled = any(b["low"] <= g["lo"] for b in after)
        else:
            touched = any(b["high"] >= g["lo"] for b in after)
            filled = any(b["high"] >= g["hi"] for b in after)
        g["touched"] = touched
        g["filled"] = filled
        g["time"] = sub[g["i"]]["time"]
        g["status"] = "filled" if filled else "touched, not filled" if touched else "untouched"
    return out


def read(bars, swing_n=2, daily_lvl=None):
    if not bars or len(bars) < 12:
        return None
    sw = _swings(bars, swing_n)
    events, trend = _structure_events(bars, sw)
    days = [_day_str(b["time"]) for b in bars]
    last_day = days[-1]
    today = [b for b, d in zip(bars, days) if d == last_day]
    uniq_days = sorted(set(days))
    prev_bars = [b for b, d in zip(bars, days) if len(uniq_days) > 1 and d == uniq_days[-2]]
    last_px = bars[-1]["close"]

    tev = [e for e in events if today and e["time"] >= today[0]["time"]]
    le = events[-1] if events else None
    structure = {
        "last": None if le is None else {
            "type": le["type"],
            "dir": le["dir"],
            "level": round(le["level"], 2),
            "time": _hm(le["time"]),
            "today": bool(today and le["time"] >= today[0]["time"]),
        },
        "breaks_today": len(tev),
    }

    obs_all = _order_blocks(bars, events)
    fvs_all = _fvgs(bars)
    obs = [x for x in obs_all if not x["broken"]]
    fvs = [x for x in fvs_all if not x["filled"]]

    def _near(zs):
        return sorted(zs, key=lambda z: abs((z["lo"] + z["hi"]) / 2.0 - last_px))[:3]

    def _fmt(z):
        edge = z["hi"] if last_px > z["hi"] else z["lo"] if last_px < z["lo"] else last_px
        row = {
            "dir": z["dir"],
            "lo": round(z["lo"], 2),
            "hi": round(z["hi"], 2),
            "time": int(z["time"]),
            "dist_pct": round((edge / last_px - 1.0) * 100.0, 2) if last_px else 0.0,
        }
        if "tested" in z:
            row["tested"] = z["tested"]
        else:
            row["status"] = z["status"]
        return row

    liq = {}
    if daily_lvl and daily_lvl.get("pdh") is not None:
        liq["pdh"] = round(float(daily_lvl["pdh"]), 2)
        liq["pdl"] = round(float(daily_lvl["pdl"]), 2)
        liq["pdc"] = round(float(daily_lvl["pdc"]), 2)
    elif prev_bars:
        liq["pdh"] = round(max(b["high"] for b in prev_bars), 2)
        liq["pdl"] = round(min(b["low"] for b in prev_bars), 2)
        liq["pdc"] = round(prev_bars[-1]["close"], 2)

    orng = [b for b in today if session_minute(b["time"])[0] < 15]
    if orng:
        liq["or_hi"] = round(max(b["high"] for b in orng), 2)
        liq["or_lo"] = round(min(b["low"] for b in orng), 2)

    swept = []
    if "pdh" in liq:
        hit = next((b for b in today if b["high"] > liq["pdh"]), None)
        if hit:
            swept.append(f"PDH {_hm(hit['time'])}")
    if "pdl" in liq:
        hit = next((b for b in today if b["low"] < liq["pdl"]), None)
        if hit:
            swept.append(f"PDL {_hm(hit['time'])}")
    liq["swept"] = swept

    tot_vol = sum(b["volume"] for b in bars)
    vwap_series = []
    vwap_last = None
    buyers_pct = None
    if tot_vol > 0:
        cur_d = None
        cum_pv = cum_v = 0.0
        for b, d in zip(bars, days):
            if d != cur_d:
                cur_d, cum_pv, cum_v = d, 0.0, 0.0
            tp = (b["high"] + b["low"] + b["close"]) / 3.0
            cum_pv += tp * b["volume"]
            cum_v += b["volume"]
            if cum_v > 0:
                vwap_series.append({"time": b["time"], "value": round(cum_pv / cum_v, 2)})
        if vwap_series:
            vwap_last = vwap_series[-1]["value"]
        today_vol = sum(b["volume"] for b in today)
        if today_vol > 0:
            up_vol = sum(b["volume"] for b in today if b["close"] >= b["open"])
            buyers_pct = round(up_vol / today_vol * 100.0)

    evs = []
    if "pdc" in liq and today:
        op = today[0]["open"]
        gap = (op / liq["pdc"] - 1.0) * 100.0
        if abs(gap) >= 0.2:
            evs.append((today[0]["time"], f"Gap {'up' if gap > 0 else 'down'} {gap:+.1f}%"))
            fill = next((b for b in today if (b["low"] <= liq["pdc"] if gap > 0 else b["high"] >= liq["pdc"])), None)
            if fill:
                evs.append((fill["time"], "Gap filled"))
    for e in tev:
        evs.append((e["time"], f"{e['type']} {'up' if e['dir'] == 'bull' else 'down'}"))
    for z in fvs_all:
        if today and z["time"] >= today[0]["time"]:
            evs.append((z["time"], f"FVG formed ({'bull' if z['dir'] > 0 else 'bear'})"))
    for z in obs_all:
        if today and z["formed"] >= today[0]["time"]:
            evs.append((z["formed"], f"Order block formed ({'bull' if z['dir'] > 0 else 'bear'})"))
    for s in swept:
        k, hm = s.split(" ", 1)
        evs.append((today[-1]["time"], f"{k} swept"))
    evs.sort(key=lambda x: x[0])

    # Keep only last ~260 bars of events for chart markers
    cutoff_ts = bars[max(0, len(bars) - 260)]["time"]
    chart_events = [{"time": e["time"], "type": e["type"], "dir": e["dir"]} for e in events if e["time"] >= cutoff_ts]

    out = {
        "price": round(last_px, 2),
        "bias": {1: "bullish", -1: "bearish", 0: "neutral"}[trend],
        "atr": round(_atr14(bars), 2),
        "structure": structure,
        "order_blocks": [_fmt(z) for z in _near(obs)],
        "fvgs": [_fmt(z) for z in _near(fvs)],
        "liquidity": liq,
        "events": [{"time": _hm(t), "text": txt} for t, txt in evs[-14:]],
        "chart": {
            "events": chart_events,
            "obs": [_fmt(z) for z in _near(obs)],
            "fvgs": [_fmt(z) for z in _near(fvs)],
            "vwap": vwap_series[-300:],
        },
    }
    if vwap_last is not None:
        out["vwap"] = vwap_last
    if buyers_pct is not None:
        out["buyers_pct"] = buyers_pct
    return out


def sm_compact_read(bars, daily_lvl=None):
    """Lightweight read for Smart Money F&O tiles and index cards."""
    if not bars or len(bars) < 12:
        return None
    r = read(bars, swing_n=2, daily_lvl=daily_lvl)
    if not r:
        return None
    t0 = bars[0]["time"]
    ev_mins = []
    for e in r["chart"]["events"]:
        if e["time"] >= t0:
            m, _ = session_minute(e["time"])
            if 0 <= m <= 375:
                ev_mins.append([int(m), 1 if e["dir"] == "bull" else -1])
    return {
        "struct": r["structure"]["last"],
        "ob": (r["order_blocks"] or [None])[0],
        "fvg": (r["fvgs"] or [None])[0],
        "liq": r["liquidity"],
        "ev": ev_mins,
    }
