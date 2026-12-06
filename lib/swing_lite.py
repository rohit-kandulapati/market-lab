"""Lightweight pure-Python Swing Lab & Index ORB trades provider for Vercel."""
import math
from datetime import datetime, timezone
from . import yahoo as Y

EXIT_NAMES = {
    "trail3": "3-ATR trailing stop",
    "ema20": "close under 20 EMA",
    "rr2_20": "2R or 20 days",
    "rr3_40": "3R or 40 days",
    "time5": "5 days",
    "time10": "10 days",
    "mr5": "close above 5 SMA",
}

SWING_STRATS = [
    "20-day breakout", "55-day breakout (Turtle)", "52-week high + volume",
    "Pullback to 20 EMA", "Pullback to 50 SMA", "RSI(2) dip",
    "3 down days in uptrend", "Close under lower Bollinger", "Volatility squeeze break",
    "NR7 breakout", "Inside-day breakout", "Bull flag",
    "EMA20/SMA50 cross", "Golden cross", "MACD cross > 0",
    "Supertrend flip", "ADX trend dip-buy", "Bullish engulfing @EMA",
    "Hammer @MA", "Pocket pivot", "Earnings-style gap & go",
    "VCP tightening break", "RS leader dip-buy",
]

_SWING_CACHE = None
_CAND_CACHE = None


def swing_summary():
    global _SWING_CACHE
    if _SWING_CACHE is None:
        _SWING_CACHE = Y.load_json("swing_summary.json", {"error": "swing_summary.json missing"})
    s = dict(_SWING_CACHE)
    s["list"] = SWING_STRATS
    s["exits"] = EXIT_NAMES
    return s


def swing_trades_for(sym, strat=None, exit_mode=None):
    global _CAND_CACHE
    if _CAND_CACHE is None:
        _CAND_CACHE = Y.load_json("swing_trades_cand.json", {})
    sym = sym.upper()
    cand = strat in (None, "", "candidate", "VCP tightening break") and exit_mode in (None, "", "rr3_40")
    if cand and sym in _CAND_CACHE:
        return _CAND_CACHE[sym]
    if sym in _CAND_CACHE:
        base = dict(_CAND_CACHE[sym])
        if not cand:
            base["note"] = (
                f"Snapshot mode serves the ★ VCP tightening break (3R / 40d) trades on Vercel; "
                f"showing VCP for {sym} (run locally for all 23×7 interactive overrides)."
            )
        return base
    return {"trades": [], "note": f"No pre-computed swing history for {sym}."}


def _ema(vals, span):
    alpha = 2.0 / (span + 1.0)
    out = [vals[0]]
    for x in vals[1:]:
        out.append(alpha * x + (1.0 - alpha) * out[-1])
    return out


def _vwap_day(bars):
    out = []
    cur_d = None
    pv = vv = 0.0
    for b in bars:
        d = datetime.fromtimestamp(b["time"], tz=timezone.utc).astimezone(Y.IST).date()
        if d != cur_d:
            cur_d, pv, vv = d, 0.0, 0.0
        w = b["volume"] if b["volume"] > 0 else 1.0
        tp = (b["high"] + b["low"] + b["close"]) / 3.0
        pv += tp * w
        vv += w
        out.append(pv / vv)
    return out


def index_orb_trades(sym, tf="5m", exit_mode=None):
    if tf not in ("1m", "5m", "15m", "60m"):
        return {"trades": [], "note": "Index: the intraday system runs on the 5m chart."}
    exit_mode = exit_mode or "rr3"
    rr_map = {"rr15": 1.5, "rr2": 2.0, "rr3": 3.0, "trail": None, "eod": None}
    rr = rr_map.get(exit_mode, 3.0)
    rng = {"1m": "5d", "5m": "60d", "15m": "60d", "60m": "730d"}[tf]
    tf_min = {"1m": 1, "5m": 5, "15m": 15, "60m": 60}[tf]
    raw = Y.chart_bars(Y.yahoo_symbol(sym), tf, rng)["bars"]
    bars = []
    for b in raw:
        dt_i = datetime.fromtimestamp(b["time"], tz=timezone.utc).astimezone(Y.IST)
        m = dt_i.hour * 60 + dt_i.minute
        if 555 <= m < 930:
            bars.append({**b, "day": dt_i.date(), "mins": m})
    if len(bars) < 60:
        return {"trades": [], "note": "Not enough bars."}

    closes = [b["close"] for b in bars]
    ema21 = _ema(closes, 21)
    ema50 = _ema(closes, 50)
    vwap = _vwap_day(bars)
    cost = 0.00079  # ~0.079% round trip on index futures

    # Group by day
    by_day = {}
    for idx, b in enumerate(bars):
        by_day.setdefault(b["day"], []).append(idx)

    out = []
    for d, idxs in sorted(by_day.items()):
        or_bars = [bars[i] for i in idxs if bars[i]["mins"] < 570]
        if not or_bars:
            continue
        or_hi = max(b["high"] for b in or_bars)
        or_lo = min(b["low"] for b in or_bars)
        or_mid = (or_hi + or_lo) / 2.0
        exit_candidates = [i for i in idxs if bars[i]["mins"] <= 915]
        xe = exit_candidates[-1] if exit_candidates else idxs[-1]
        taken = set()

        for k in range(1, len(idxs)):
            i = idxs[k]
            ip = idxs[k - 1]
            if bars[i]["mins"] < 570 or bars[i]["mins"] > 870:
                continue
            for side in (1, -1):
                if side in taken:
                    continue
                if side == 1:
                    crossed = bars[i]["close"] > or_hi and bars[ip]["close"] <= or_hi
                    trend_ok = bars[i]["close"] > vwap[i] and ema21[i] > ema50[i]
                else:
                    crossed = bars[i]["close"] < or_lo and bars[ip]["close"] >= or_lo
                    trend_ok = bars[i]["close"] < vwap[i] and ema21[i] < ema50[i]
                if not (crossed and trend_ok):
                    continue
                ie = i + 1
                if ie >= len(bars):
                    e = bars[i]["close"]
                    r = (e - or_mid) if side == 1 else (or_mid - e)
                    if r <= 0 or (cost * e / r) > 0.2:
                        continue
                    tgt = (e + rr * r) if (rr and side == 1) else (e - rr * r) if rr else None
                    out.append({
                        "side": side, "t_in": bars[i]["time"] + tf_min * 60, "p_in": round(e, 2),
                        "stop": round(or_mid, 2), "target": round(tgt, 2) if tgt else None,
                        "status": "SIGNAL", "reason": "enter at next open",
                    })
                    taken.add(side)
                    continue
                if bars[ie]["day"] != d or xe < ie:
                    continue
                e = bars[ie]["open"]
                r = (e - or_mid) if side == 1 else (or_mid - e)
                if r <= 0 or (cost * e / r) > 0.2:
                    continue
                taken.add(side)
                tgt = (e + rr * r) if (rr and side == 1) else (e - rr * r) if rr else None
                stop = or_mid
                xj, xpx, why = xe, bars[xe]["close"], "15:15 exit"
                for j in range(ie, xe + 1):
                    if side == 1:
                        if bars[j]["low"] <= stop:
                            xpx = min(stop, bars[j]["open"]) if j > ie else stop
                            xj, why = j, "stop"
                            break
                        if tgt is not None and bars[j]["high"] >= tgt:
                            xj, xpx, why = j, tgt, "target"
                            break
                    else:
                        if bars[j]["high"] >= stop:
                            xpx = max(stop, bars[j]["open"]) if j > ie else stop
                            xj, why = j, "stop"
                            break
                        if tgt is not None and bars[j]["low"] <= tgt:
                            xj, xpx, why = j, tgt, "target"
                            break
                gross = ((xpx - e) / r) if side == 1 else ((e - xpx) / r)
                net = gross - cost * e / r
                today_open = xe >= len(bars) - 1 and bars[-1]["mins"] + tf_min < 915
                live = today_open and why == "15:15 exit"
                out.append({
                    "side": side, "t_in": bars[ie]["time"], "p_in": round(e, 2),
                    "stop": round(stop, 2), "target": round(tgt, 2) if tgt else None,
                    "t_out": bars[xj]["time"], "p_out": round(xpx, 2),
                    "R": round(net, 2), "gross": round(gross, 2),
                    "reason": "open" if live else why,
                    "status": "OPEN" if live else "CLOSED",
                    "risk_pct": round(r / e * 100.0, 2),
                })

    out.sort(key=lambda x: x["t_in"])
    closed = [x["R"] for x in out if x["status"] == "CLOSED"]
    summ = {
        "n": len(closed),
        "win": round(100.0 * sum(1 for r in closed if r > 0) / len(closed), 1) if closed else None,
        "avgR": round(sum(closed) / len(closed), 3) if closed else None,
        "totR": round(sum(closed), 1) if closed else 0,
    }
    return {
        "sym": sym, "tf": tf, "strat": "ORB 15m", "trend": "I", "exit": exit_mode,
        "candidate": True, "cost_pct": round(cost * 100.0, 3), "trades": out, "summary": summ,
    }
