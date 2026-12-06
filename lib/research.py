"""Pure-Python stock research note builder with graceful fallback on cloud IPs."""
import json
import math
import statistics
import time
import urllib.parse
from pathlib import Path

from . import industries as I
from . import yahoo as Y

RES_DIR = Y.DATA / "research"
_MEM_REPORT = {}


def _num(x):
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


def _lin(v, a, b):
    if v is None:
        return None
    return round(_clip((v - a) / (b - a) * 10.0, 0.0, 10.0), 1)


def _daily_tech(sym, daily_stats):
    st = daily_stats.get("stocks", {}).get(sym) or {}
    tech = {}
    if st:
        if st.get("ret1y") is not None:
            tech["ret1y"] = st["ret1y"]
        if st.get("m3") is not None:
            tech["ret3m"] = round(st["m3"], 1)
        if st.get("rs63") is not None:
            tech["rs63"] = st["rs63"]
        if st.get("uptrend") is not None:
            tech["uptrend"] = st["uptrend"]
        if st.get("from_high") is not None:
            tech["from_high"] = st["from_high"]
        if st.get("atr_pct") is not None:
            tech["atr_pct"] = st["atr_pct"]
    if tech:
        return tech
    # Live fallback via Yahoo 1y daily bars
    try:
        bars = Y.chart_bars(Y.yahoo_symbol(sym), "1d", "1y")["bars"]
        n_bars = Y.chart_bars("^NSEI", "1d", "1y")["bars"]
        if len(bars) > 70:
            c = [b["close"] for b in bars]
            h = [b["high"] for b in bars]
            l = [b["low"] for b in bars]
            ret1y = round((c[-1] / c[max(0, len(c) - 250)] - 1) * 100, 1) if len(c) > 200 else None
            ret3m = round((c[-1] / c[-64] - 1) * 100, 1) if len(c) > 64 else None
            nc = [b["close"] for b in n_bars]
            n3m = (nc[-1] / nc[-64] - 1) * 100 if len(nc) > 64 else None
            rs63 = round(ret3m - n3m, 1) if (ret3m is not None and n3m is not None) else None
            hh252 = max(h[-252:])
            sma200 = sum(c[-200:]) / 200.0 if len(c) >= 200 else None
            sma50 = sum(c[-50:]) / 50.0 if len(c) >= 50 else None
            trs = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(max(1, len(c) - 14), len(c))]
            atr = sum(trs) / len(trs) if trs else 0.0
            tech = {
                "uptrend": bool(sma200 and sma50 and c[-1] > sma200 and c[-1] > sma50),
                "rs63": rs63,
                "from_high": round((c[-1] / hh252 - 1) * 100, 1) if hh252 else None,
                "atr_pct": round(atr / c[-1] * 100, 2) if c[-1] else None,
                "ret1y": ret1y,
                "ret3m": ret3m,
            }
    except Exception:
        pass
    return tech


def _try_nse_cached_or_live(sym):
    """Return cached research report from disk if present; otherwise empty dicts."""
    p = RES_DIR / f"{sym}.json"
    if p.exists():
        try:
            d = json.loads(p.read_text())
            if time.time() - (d.get("built") or 0) < 7 * 86400:
                return d
        except Exception:
            pass
    return None


def report(sym, fresh=False):
    sym = sym.upper()
    if not fresh and sym in _MEM_REPORT and time.time() - _MEM_REPORT[sym][0] < 3600:
        return _MEM_REPORT[sym][1]

    cached = None if fresh else _try_nse_cached_or_live(sym)
    if cached and (time.time() - (cached.get("built") or 0) < 24 * 3600):
        _MEM_REPORT[sym] = (time.time(), cached)
        return cached

    cls = Y.load_json("classification.json", {})
    daily_stats = Y.load_json("daily_stats.json", {})
    q = dict(cls.get(sym) or {})
    if cached:
        for k in ("macro", "sector", "industry", "basic", "index", "name", "mcap_cr", "pe", "sector_pe", "delivery", "high52", "low52"):
            if q.get(k) is None and cached.get(k) is not None:
                q[k] = cached[k]

    # Live price from Yahoo spark
    sp = Y.spark_batch([Y.yahoo_symbol(sym)], workers=1).get(Y.yahoo_symbol(sym), {})
    ltp = sp.get("ltp") or (daily_stats.get("stocks", {}).get(sym) or {}).get("last_close") or q.get("ltp")
    if not q and not cached and not ltp:
        return {"error": f"No data for {sym}"}

    macro_name = q.get("macro") or ""
    basic = q.get("basic") or ""
    what, drivers = I.lookup(basic, macro_name)
    fin = (cached or {}).get("results") or []
    bal = (cached or {}).get("balance") or {}
    wk = (cached or {}).get("wiki") or Y.wiki_summary(q.get("name") or sym)
    mac = Y.macro_quotes()

    # Sector 3m strength from daily_stats
    mates = [k for k, v in cls.items() if v.get("sector") == q.get("sector")]
    r3s = [daily_stats.get("stocks", {}).get(k, {}).get("m3") for k in mates[:40]]
    r3s = [x for x in r3s if x is not None]
    n3m = (daily_stats.get("nifty_m3"))
    sec_med = round(statistics.median(r3s), 1) if r3s else None
    sec = {
        "sector": q.get("sector"),
        "sector_3m": sec_med,
        "nifty_3m": round(n3m, 1) if n3m is not None else None,
        "rel": round(sec_med - n3m, 1) if (sec_med is not None and n3m is not None) else None,
        "n": len(r3s),
    }

    # Peers
    same = [(k, v) for k, v in cls.items() if v.get("basic") == basic and k != sym] if basic else []
    if len(same) < 3 and q.get("industry"):
        same = [(k, v) for k, v in cls.items() if v.get("industry") == q.get("industry") and k != sym]
    same.sort(key=lambda kv: -(kv[1].get("mcap") or 0))
    pr = [{"sym": k, "name": (v.get("name") or k)[:28], "mcap_cr": round((v.get("mcap") or 0) / 1e7), "pe": v.get("pe")} for k, v in same[:6]]

    mcap_cr = ((q.get("mcap") or 0) / 1e7) or (cached or {}).get("mcap_cr") or 0
    fs = macro_name == "Financial Services"

    # Quarterly math (from cached NSE filings when present)
    inc = [x["income"] for x in fin if x.get("income") is not None]
    pat = [x["profit"] for x in fin if x.get("profit") is not None]
    ttm_inc = sum(inc[-4:]) if len(inc) >= 4 else None
    ttm_pat = sum(pat[-4:]) if len(pat) >= 4 else None
    byd = {x["date"][:7]: x for x in fin if x.get("date")}
    pairs = []
    for x in fin[-4:]:
        yr, mo = map(int, x["date"][:7].split("-"))
        y = byd.get(f"{yr - 1:04d}-{mo:02d}")
        if y:
            pairs.append((x, y))

    def _growth(key):
        a = [(x[key], y[key]) for x, y in pairs if x.get(key) is not None and y.get(key) is not None]
        if not a:
            return None
        now_s, then_s = sum(u for u, _ in a), sum(v for _, v in a)
        return (now_s / then_s - 1.0) * 100.0 if then_s > 0 else None

    g_inc, g_pat = _growth("income"), _growth("profit")
    n_pairs = len(pairs)
    q_yoy = None
    if len(fin) >= 5 and fin[-1].get("profit") is not None and fin[-5].get("profit") and fin[-5]["profit"] > 0:
        q_yoy = (fin[-1]["profit"] / fin[-5]["profit"] - 1.0) * 100.0
    margin = ttm_pat / ttm_inc * 100.0 if (ttm_inc and ttm_pat is not None) else None
    norm = I.MARGIN_NORM.get(macro_name, 8)
    profit_q = sum(1 for p in pat if p > 0)
    pe, spe = q.get("pe"), q.get("sector_pe")
    if (not pe or pe <= 0) and ttm_pat and ttm_pat > 0 and mcap_cr:
        pe = mcap_cr / ttm_pat

    tech = _daily_tech(sym, daily_stats)

    econ = []
    tail = 0.0
    for fac, eff, why in drivers:
        reading = mac.get(fac) if fac in mac else None
        push = None
        if reading and reading.get("chg3m") is not None and eff != 0:
            ch = reading["chg3m"]
            thr = 1.5 if fac == "inr" else 3.0
            if abs(ch) >= thr:
                push = eff * (1 if ch > 0 else -1)
                tail += push
        elif reading and reading.get("chg3m") is not None and abs(reading["chg3m"]) >= 10:
            push = 0
            tail -= 0.5
        econ.append({"factor": fac, "name": I.FACTOR_NAMES.get(fac, fac), "effect": eff, "why": why, "reading": reading, "push": push})

    sc = {}
    size = _lin(math.log10(max(mcap_cr, 1)), 2.5, 5.3) if mcap_cr else None
    cons = profit_q / max(len(pat), 1) * 10.0 if pat else None
    biz_vals = [x for x in (size, cons) if x is not None]
    sc["Business"] = round(sum(biz_vals) / len(biz_vals), 1) if biz_vals else None
    gr_vals = [x for x in (_lin(g_inc, -10, 25), _lin(g_pat, -20, 40), _lin(q_yoy, -30, 50)) if x is not None]
    sc["Growth"] = round(sum(gr_vals) / len(gr_vals), 1) if gr_vals else None
    sc["Profitability"] = _lin(margin / norm if margin is not None else None, 0, 2)
    if fs:
        sc["Financial health"] = round(cons, 1) if cons is not None else None
    else:
        de = bal.get("de")
        de_s = None if de is None else (10 if de < 0.3 else 8 if de < 0.6 else 6 if de < 1 else 3.5 if de < 2 else 1)
        fh_vals = [x for x in (de_s, cons) if x is not None]
        sc["Financial health"] = round(sum(fh_vals) / len(fh_vals), 1) if fh_vals else None
    if pe and pe > 0 and spe:
        r = pe / spe
        v = 9 if r <= 0.7 else 7.5 if r <= 0.9 else 6 if r <= 1.1 else 4.5 if r <= 1.4 else 3 if r <= 2 else 1.5
        if g_pat is not None and g_pat > 25 and r < 1.6:
            v = min(10.0, v + 1.5)
        sc["Valuation"] = v
    else:
        sc["Valuation"] = 2 if (ttm_pat is not None and ttm_pat <= 0) else None
    ind = _lin(sec.get("rel"), -10, 10)
    sc["Industry & economy"] = round(_clip((ind if ind is not None else 5.0) + tail * 1.5, 0.0, 10.0), 1)
    if tech:
        m_sc = (4.0 if tech.get("uptrend") else 0.0) + (_lin(tech.get("from_high"), -30, 0) or 0.0) * 0.3 + (3.0 if (tech.get("rs63") or 0) > 0 else 0.0)
        sc["Momentum"] = round(_clip(m_sc, 0.0, 10.0), 1)

    W = {"Business": 15, "Growth": 20, "Profitability": 15, "Financial health": 15, "Valuation": 15, "Industry & economy": 10, "Momentum": 10}
    have = {k: v for k, v in sc.items() if v is not None}
    total = round(sum(have[k] * W[k] for k in have) / sum(W[k] for k in have) * 10.0) if have else None
    grade = None if total is None else ("Strong" if total >= 75 else "Good" if total >= 62 else "Average" if total >= 48 else "Weak" if total >= 35 else "Poor")

    s_, w_, o_, t_ = [], [], [], []
    if g_pat is not None and g_pat > 20:
        s_.append(f"Profit is growing fast: up {g_pat:.0f}% on the same quarters a year earlier.")
    if g_inc is not None and g_inc > 15:
        s_.append(f"Sales are growing: up {g_inc:.0f}% on a year earlier.")
    if margin is not None and margin >= norm:
        s_.append(f"Keeps a healthy share of sales as profit ({margin:.1f}%, typical for its kind is ~{norm}%).")
    if pat and profit_q == len(pat) and len(pat) >= 6:
        s_.append(f"Made a profit in every one of the last {len(pat)} quarters.")
    if not fs and bal.get("de") is not None and bal["de"] < 0.3:
        s_.append(f"Very little debt in its last detailed filing ({bal.get('as_of') or 'date n/a'}, own business only).")
    if pr and mcap_cr and all(mcap_cr >= p["mcap_cr"] for p in pr):
        s_.append("The biggest company in its industry on the market.")
    if tech.get("rs63") and tech["rs63"] > 10:
        s_.append(f"The share has beaten Nifty by {tech['rs63']:.0f} points over 3 months.")
    if margin is not None and margin < norm / 2:
        w_.append(f"Thin profit margin ({margin:.1f}% of sales), so small cost changes hurt.")
    if g_pat is not None and g_pat < -10:
        w_.append(f"Profit fell {abs(g_pat):.0f}% against a year earlier.")
    if g_inc is not None and g_inc < -5:
        w_.append(f"Sales shrank {abs(g_inc):.0f}% against a year earlier.")
    if pat and profit_q < len(pat):
        w_.append(f"Made a loss in {len(pat) - profit_q} of the last {len(pat)} quarters.")
    if not fs and bal.get("de") is not None and bal["de"] > 1.5:
        w_.append(f"Carries a lot of debt (debt {bal['de']:.1f}× its own capital, filing of {bal.get('as_of') or 'n/a'}).")
    if pe and spe and pe > 1.5 * spe:
        w_.append(f"Expensive: {pe:.0f}× its yearly profit against ~{spe:.0f}× for its sector.")
    if sec.get("rel") is not None and sec["rel"] > 3:
        o_.append(f"Its sector ({sec['sector']}) has beaten Nifty by {sec['rel']:.0f} points over 3 months: money is flowing in.")
    for e in econ:
        if e["push"] == 1:
            o_.append(f"{e['name']} is moving in its favour ({e['why']}).")
        if e["push"] == -1:
            t_.append(f"{e['name']} is moving against it ({e['why']}).")
        if e["push"] == 0:
            t_.append(f"{e['name']} moved {e['reading']['chg3m']:+.0f}% in 3 months; big swings hurt it ({e['why']}).")
    if pe and spe and pe < 0.85 * spe and (g_pat or 0) > 0:
        o_.append(f"Cheaper than its sector ({pe:.0f}× vs ~{spe:.0f}× profit) while profit is still growing.")
    if tech.get("uptrend") and tech.get("from_high") is not None and tech["from_high"] > -8:
        o_.append("Share is in an uptrend and close to its 52-week high.")
    if any(e["factor"] == "reg" for e in econ):
        t_.append("Depends on government or regulator decisions (" + next(e["why"] for e in econ if e["factor"] == "reg") + ").")
    if any(e["factor"] == "china" for e in econ):
        t_.append("Cheap Chinese imports can cut its selling prices.")
    if sec.get("rel") is not None and sec["rel"] < -3:
        t_.append(f"Its sector has lagged Nifty by {abs(sec['rel']):.0f} points over 3 months.")
    if tech.get("atr_pct") and tech["atr_pct"] > 3.5:
        t_.append(f"The share swings a lot (about {tech['atr_pct']:.1f}% on a normal day).")
    if tech.get("from_high") is not None and tech["from_high"] < -30:
        t_.append(f"The share is {abs(tech['from_high']):.0f}% below its 52-week high.")

    size_word = "very large" if mcap_cr >= 100000 else "large" if mcap_cr >= 50000 else "mid-sized" if mcap_cr >= 15000 else "small" if mcap_cr >= 3000 else "very small"
    lines = [f"{q.get('name') or sym}: {what}"]
    if mcap_cr:
        lines.append(f"It is a {size_word} company: the market values the whole business at about ₹{mcap_cr:,.0f} crore.")
    if ttm_inc:
        lines.append(
            f"In the last 12 months it brought in ₹{ttm_inc:,.0f} crore and kept ₹{ttm_pat:,.0f} crore as profit"
            + (f", about ₹{margin:.1f} of profit on every ₹100 of sales." if margin is not None else ".")
        )
    if g_inc is not None or g_pat is not None:
        lines.append(
            ("Compared with the same quarters a year earlier, " if n_pairs < 4 else "Compared with the 12 months before, ")
            + ", ".join(
                x for x in (
                    f"income is {'up' if g_inc >= 0 else 'down'} {abs(g_inc):.0f}%" if g_inc is not None else None,
                    f"profit is {'up' if g_pat >= 0 else 'down'} {abs(g_pat):.0f}%" if g_pat is not None else None,
                ) if x
            )
            + "."
        )
    if pe and pe > 0:
        cmp_ = "" if not spe else (" — cheaper than" if pe < 0.9 * spe else " — more expensive than" if pe > 1.1 * spe else " — about the same as") + f" its sector (~{spe:.0f}×)"
        lines.append(f"At today's price you pay about {pe:.0f}× one year's profit{cmp_}.")

    out = {
        "sym": sym,
        "name": q.get("name") or sym,
        "built": int(time.time()),
        "macro": macro_name,
        "sector": q.get("sector"),
        "industry": q.get("industry"),
        "basic": basic,
        "index": q.get("index"),
        "what": what,
        "summary": lines,
        "wiki": wk,
        "mcap_cr": round(mcap_cr),
        "pe": round(pe, 1) if pe else None,
        "sector_pe": spe,
        "delivery": q.get("delivery"),
        "high52": q.get("high52"),
        "low52": q.get("low52"),
        "ltp": ltp,
        "results": fin,
        "ttm": {
            "income": ttm_inc,
            "profit": ttm_pat,
            "margin": round(margin, 1) if margin is not None else None,
            "g_inc": round(g_inc, 1) if g_inc is not None else None,
            "g_pat": round(g_pat, 1) if g_pat is not None else None,
            "q_yoy": round(q_yoy, 1) if q_yoy is not None else None,
            "norm": norm,
            "pairs": n_pairs,
            "profit_q": profit_q,
            "n_q": len(pat),
        },
        "balance": bal,
        "financial": fs,
        "peers": pr,
        "sector_strength": sec,
        "economy": econ,
        "tech": tech,
        "scores": sc,
        "weights": W,
        "total": total,
        "grade": grade,
        "swot": {
            "Strengths": s_ or ["Nothing stands out."],
            "Weaknesses": w_ or ["No obvious weak spot in the numbers."],
            "Opportunities": o_ or ["No clear tailwind right now."],
            "Threats": t_ or ["No clear headwind right now."],
        },
        "sources": ["NSE classification & snapshot filings", "Wikipedia", "Yahoo Finance (prices, crude, USD/INR, copper, S&P 500)"],
    }
    _MEM_REPORT[sym] = (time.time(), out)
    return out
