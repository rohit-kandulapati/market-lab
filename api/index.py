"""Vercel serverless entry point (pure Python 3.12 stdlib) & local dev server."""
import json
import os
import statistics
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import research as RS
from lib import smc as SMC
from lib import swing_lite as SW
from lib import yahoo as Y

WEB = ROOT / "web"

_STATIC_CACHE = {}
_SPARK_CACHE = {"t": 0.0, "data": {}}
_SM_CACHE = {"t": 0.0, "snap": None}
_FOCUS = {"syms": [], "until": 0.0}
_DAY_SNAPS = {"date": None, "snaps": []}


def _r2(x):
    if x is None:
        return None
    try:
        v = float(x)
        return None if (v != v) else round(v, 2)
    except (TypeError, ValueError):
        return None


def _cls():
    if "cls" not in _STATIC_CACHE:
        _STATIC_CACHE["cls"] = Y.load_json("classification.json", {})
    return _STATIC_CACHE["cls"]


def _daily():
    if "daily" not in _STATIC_CACHE:
        _STATIC_CACHE["daily"] = Y.load_json("daily_stats.json", {"stocks": {}, "idx_series": {}, "sec_series": {}, "dates": []})
    return _STATIC_CACHE["daily"]


def _fno():
    if "fno" not in _STATIC_CACHE:
        _STATIC_CACHE["fno"] = Y.load_json("fno_meta.json", {"stocks": {}, "daily_idx": {}})
    return _STATIC_CACHE["fno"]


def _sec_members(sec):
    cls = _cls()
    if "symbols" in sec:
        return [s for s in sec["symbols"] if s in cls]
    out = []
    for s, c in cls.items():
        ok = False
        if "sector" in sec and c.get("sector") in sec["sector"]:
            ok = True
        if "industry" in sec and c.get("industry") in sec["industry"]:
            ok = True
        if "basic" in sec and c.get("basic") in sec["basic"]:
            ok = True
        if c.get("basic") in sec.get("not_basic", []):
            ok = False
        if ok:
            out.append(s)
    return out


def _refresh_sector_sparks(extra_syms=()):
    now = time.time()
    need_syms = list(dict.fromkeys(Y.YAHOO_IDX.values()))
    # Include members of sectors without a Yahoo index so all 20 bubbles have live %
    for sec in Y.SECTORS:
        if sec["index"] not in Y.YAHOO_IDX:
            for s in _sec_members(sec)[:25]:
                need_syms.append(s + ".NS")
    if now < _FOCUS["until"]:
        for s in _FOCUS["syms"]:
            need_syms.append(s + ".NS")
    for s in extra_syms:
        need_syms.append(s if s.startswith("^") else s + ".NS")
    need_syms = list(dict.fromkeys(need_syms))

    missing = [s for s in need_syms if s not in _SPARK_CACHE["data"]]
    if missing or (now - _SPARK_CACHE["t"] > 15):
        got = Y.spark_batch(need_syms if (now - _SPARK_CACHE["t"] > 15) else missing, workers=8)
        _SPARK_CACHE["data"].update(got)
        if now - _SPARK_CACHE["t"] > 15:
            _SPARK_CACHE["t"] = now
    return _SPARK_CACHE["data"]


def _live_price(sym, sparks=None):
    sparks = sparks if sparks is not None else _SPARK_CACHE["data"]
    st = _daily().get("stocks", {}).get(sym) or {}
    c = _cls().get(sym) or {}
    y = sparks.get(sym + ".NS")
    if y and y.get("ltp"):
        prev = y.get("prev") or st.get("last_close")
        pct = round((y["ltp"] / prev - 1.0) * 100.0, 2) if prev else None
        vol = sum(pt[2] for pt in y.get("pts") or [])
        return {"ltp": y["ltp"], "pct": pct, "prev": prev, "volume": vol, "live": True}
    return {"ltp": st.get("last_close") or c.get("ltp"), "pct": st.get("d1") or c.get("pct"), "prev": st.get("last_close"), "volume": c.get("volume") or 0, "live": False}


def _index_value(name, sparks=None):
    sparks = sparks if sparks is not None else _SPARK_CACHE["data"]
    y = Y.YAHOO_IDX.get(name)
    g = sparks.get(y) if y else None
    ds = _daily()
    if g and g.get("ltp") and g.get("prev"):
        return {
            "name": name,
            "last": round(g["ltp"], 2),
            "pct": round((g["ltp"] / g["prev"] - 1.0) * 100.0, 2),
            "w1": ds.get("idx_w1", {}).get(name),
            "m1": ds.get("idx_m1", {}).get(name),
            "live": True,
        }
    # Fallback for sectors without a Yahoo index: equal-weight median of member stocks
    sec = next((x for x in Y.SECTORS if x["name"] == name or x["index"] == name), None)
    if sec:
        pcts = [_live_price(s, sparks).get("pct") for s in _sec_members(sec)]
        pcts = [p for p in pcts if p is not None]
        if pcts:
            return {"name": name, "last": None, "pct": round(statistics.median(pcts), 2), "live": True}
    return {"name": name, "last": None, "pct": None, "live": False}


def _series_for(sec):
    ds = _daily()
    dates = ds.get("dates") or []
    vals = ds.get("idx_series", {}).get(sec["index"]) or ds.get("sec_series", {}).get(sec["name"])
    return dates, vals


def _ret(vals, n):
    if not vals or len(vals) <= n or not vals[-1 - n]:
        return None
    return (vals[-1] / vals[-1 - n] - 1.0) * 100.0


def _sector_move(sec, rng, sparks):
    ix = _index_value(sec["index"], sparks)
    if rng == "today":
        return ix.get("pct")
    if rng in ("w1", "m1") and ix.get(rng) is not None:
        return ix.get(rng)
    _, vals = _series_for(sec)
    return _ret(vals, {"w1": 5, "m1": 21, "m3": 63}[rng])


def _nifty_move(rng, sparks):
    ix = _index_value("NIFTY 50", sparks)
    if rng == "today":
        return ix.get("pct")
    ds = _daily()
    if rng == "w1" and ds.get("nifty_w1") is not None:
        return ds["nifty_w1"]
    if rng == "m1" and ds.get("nifty_m1") is not None:
        return ds["nifty_m1"]
    vals = ds.get("idx_series", {}).get("NIFTY 50")
    return _ret(vals, {"w1": 5, "m1": 21, "m3": 63}[rng])


def _pins(items, dates):
    out = {}
    for h in items:
        try:
            d = datetime.fromisoformat(h["time"].replace("Z", "+00:00")).astimezone(Y.IST).date().isoformat()
        except Exception:
            continue
        cand = [x for x in dates if x <= d]
        if not cand:
            continue
        out.setdefault(cand[-1], []).append({"tag": h["tag"][0], "title": h["title"], "source": h["source"], "link": h["link"]})
    return out


def _rel_chart(dates, a, b, items):
    if not dates or not a or not b:
        return None
    n = min(55, len(dates), len(a), len(b))
    if n < 5:
        return None
    ds = dates[-n:]
    aa = [x / a[-n] * 100.0 for x in a[-n:]]
    bb = [x / b[-n] * 100.0 for x in b[-n:]]
    return {"dates": ds, "a": [_r2(x) for x in aa], "b": [_r2(x) for x in bb], "pins": _pins(items, ds)}


def _record_day_snap(sparks):
    today = Y.now_ist().date().isoformat()
    if _DAY_SNAPS["date"] != today:
        p = Y.DATA / "days" / f"{today}.json"
        if p.exists():
            try:
                _DAY_SNAPS["snaps"] = json.loads(p.read_text()).get("snaps") or []
            except Exception:
                _DAY_SNAPS["snaps"] = []
        else:
            days_dir = Y.DATA / "days"
            files = sorted(days_dir.glob("*.json")) if days_dir.exists() else []
            if files and not Y.is_open():
                try:
                    _DAY_SNAPS["snaps"] = json.loads(files[-1].read_text()).get("snaps") or []
                except Exception:
                    _DAY_SNAPS["snaps"] = []
            else:
                _DAY_SNAPS["snaps"] = []
        _DAY_SNAPS["date"] = today

    m = Y.minute_now()
    if Y.is_open() and 0 <= m <= 375:
        snaps = _DAY_SNAPS["snaps"]
        if not snaps or snaps[-1]["m"] <= m - 5:
            snap = {"m": m, "nifty": _index_value("NIFTY 50", sparks).get("pct"), "sec": {}}
            for sec in Y.SECTORS:
                v = _index_value(sec["index"], sparks).get("pct")
                if v is not None:
                    snap["sec"][sec["name"]] = v
            snaps.append(snap)
    return _DAY_SNAPS["snaps"]


def api_sm_live(paths=True):
    now = time.time()
    if _SM_CACHE["snap"] and now - _SM_CACHE["t"] < 12:
        snap = _SM_CACHE["snap"]
    else:
        fno = _fno()
        meta = fno.get("stocks") or {}
        daily_idx = fno.get("daily_idx") or {}
        ysyms = [s + ".NS" for s in meta] + list(Y.SM_INDICES.values())
        got = Y.spark_batch(ysyms, workers=10)
        now_m = Y.minute_now()
        if not Y.is_open():
            now_m = 375

        stocks = []
        for s, info in meta.items():
            g = got.get(s + ".NS")
            if not g or not g.get("ltp"):
                continue
            pts = g.get("pts") or []
            ltp = float(g["ltp"])
            prev = float(g.get("prev") or info.get("pdc") or ltp)
            opn = float(pts[0][1]) if pts else prev
            if not (ltp and prev and opn):
                continue
            fo = (ltp / opn - 1.0) * 100.0
            rng_avg = info.get("range") or 2.0
            path = []
            for ts, px, _ in pts:
                m, _ = Y.session_minute(ts)
                if 0 <= m <= 375:
                    path.append([int(m), round((px / opn - 1.0) * 100.0, 3)])
            b5 = SMC.bars5_from_pts(pts, opn)
            hi_today = max((b["high"] for b in b5), default=ltp)
            lo_today = min((b["low"] for b in b5), default=ltp)
            liq = []
            if info.get("pdh") and hi_today > info["pdh"]:
                liq.append("PDH")
            if info.get("pdl") and lo_today < info["pdl"]:
                liq.append("PDL")
            rd = SMC.sm_compact_read(b5) if len(b5) >= 12 else None
            trail = next((v for mm, v in reversed(path) if mm <= now_m - 15), None) if path else None
            stocks.append({
                "sym": s,
                "name": info.get("name") or s,
                "sector": info.get("sector") or "OTHERS",
                "ltp": round(ltp, 2),
                "pct": round((ltp / prev - 1.0) * 100.0, 2),
                "from_open": round(fo, 2),
                "disp": round(fo / rng_avg, 2),
                "path": path,
                "bars": [[round(b["open"], 2), round(b["high"], 2), round(b["low"], 2), round(b["close"], 2)] for b in b5],
                "pdh": round(info["pdh"], 2) if info.get("pdh") else None,
                "pdl": round(info["pdl"], 2) if info.get("pdl") else None,
                "liq": liq,
                "read": rd and {k: rd[k] for k in ("struct", "ob", "fvg", "ev")},
                "trail": trail,
                "ffmc": info.get("ffmc") or 0,
            })

        bull = sorted([r for r in stocks if r["from_open"] > 0], key=lambda r: -r["disp"])
        bear = sorted([r for r in stocks if r["from_open"] <= 0], key=lambda r: r["disp"])
        for i, r in enumerate(bull):
            r["rank"], r["side"] = i + 1, "bull"
        for i, r in enumerate(bear):
            r["rank"], r["side"] = i + 1, "bear"

        idx = {}
        for k, ys in Y.SM_INDICES.items():
            g = got.get(ys)
            if not g or not g.get("ltp"):
                continue
            pts = g.get("pts") or []
            base = float(pts[0][1]) if pts else float(g["ltp"])
            b5 = SMC.bars5_from_pts(pts, base)
            path = []
            for ts, px, _ in pts:
                m, _ = Y.session_minute(ts)
                if 0 <= m <= 375:
                    path.append([int(m), round((px / base - 1.0) * 100.0, 3)])
            idx[k] = {
                "ltp": round(float(g["ltp"]), 2),
                "pct": round((float(g["ltp"]) / float(g["prev"]) - 1.0) * 100.0, 2) if g.get("prev") else None,
                "from_open": round((float(g["ltp"]) / base - 1.0) * 100.0, 2),
                "path": path,
                "bars": [[round(b["open"], 2), round(b["high"], 2), round(b["low"], 2), round(b["close"], 2)] for b in b5],
                "read": SMC.sm_compact_read(b5, daily_idx.get(k)) if len(b5) >= 12 else None,
                "expiry": Y.next_expiry(k),
                "delay": int(time.time() - g["time"]) if g.get("time") else None,
            }

        secs = {}
        for r in stocks:
            secs.setdefault(r["sector"], []).append(r)
        sectors = sorted(
            [
                {
                    "name": k,
                    "pct": round(sum(r["pct"] for r in v) / len(v), 2),
                    "up": sum(1 for r in v if r["pct"] > 0),
                    "down": sum(1 for r in v if r["pct"] < 0),
                    "n": len(v),
                }
                for k, v in secs.items()
            ],
            key=lambda s: -s["pct"],
        )
        snap = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "market": Y.market_status(),
            "errors": 0,
            "indices": idx,
            "stocks": stocks,
            "sectors": sectors,
            "bull": [r["sym"] for r in bull],
            "bear": [r["sym"] for r in bear],
        }
        _SM_CACHE.update(t=now, snap=snap)

    if paths:
        return snap
    return {**snap, "stocks": [{k: v for k, v in r.items() if k != "path"} for r in snap["stocks"]]}


def api_chart(sym, tf="5m", with_daily=False):
    y = Y.yahoo_symbol(sym)
    d = Y.chart_bars(y, tf)
    daily_lvl = None
    if with_daily and tf != "1d":
        fno = _fno()
        daily_lvl = fno.get("daily_idx", {}).get(sym) or fno.get("stocks", {}).get(sym)
    rd = SMC.read(d["bars"], 2 if tf in ("1m", "5m") else 3, daily_lvl) if len(d["bars"]) >= 30 else None
    return {"sym": sym, "tf": tf, "ltp": d["ltp"], "prev": d["prev"], "time": d["time"], "candles": d["bars"], "read": rd}


def api_horizon(rng="today"):
    sparks = _refresh_sector_sparks()
    snaps = _record_day_snap(sparks)
    vals = {s["name"]: _sector_move(s, rng, sparks) for s in Y.SECTORS}
    order = sorted([k for k in vals if vals[k] is not None], key=lambda k: -vals[k])
    rk = {k: i + 1 for i, k in enumerate(order)}
    first = snaps[0]["sec"] if snaps else {}
    rk_open = {k: i + 1 for i, k in enumerate(sorted(first, key=lambda k: -first[k]))} if first else {}

    cls = _cls()
    secs = []
    for sec in Y.SECTORS:
        mem = _sec_members(sec)
        size = sum((cls.get(s) or {}).get("ffmc") or (cls.get(s) or {}).get("mcap") or 0 for s in mem)
        ix = _index_value(sec["index"], sparks)
        trail = snaps[-7]["sec"].get(sec["name"]) if (rng == "today" and len(snaps) > 6) else None
        secs.append({
            "name": sec["name"],
            "index": sec["index"],
            "group": sec["group"],
            "v": _r2(vals.get(sec["name"])),
            "size": size,
            "n": len(mem),
            "rank": rk.get(sec["name"]),
            "rank_open": rk_open.get(sec["name"]),
            "trail": _r2(trail),
            "live": bool(ix.get("live")),
            "path": [[s["m"], s["sec"].get(sec["name"])] for s in snaps] if rng == "today" else [],
        })

    climb = [{"name": s["name"], "from": s["rank_open"], "to": s["rank"]} for s in secs if s["rank_open"] and s["rank"]]
    if rng != "today":
        prev = {}
        n = {"w1": 5, "m1": 21, "m3": 63}[rng]
        for sec in Y.SECTORS:
            _, sr = _series_for(sec)
            if sr and len(sr) > n + 6 and sr[-6 - n]:
                prev[sec["name"]] = sr[-6] / sr[-6 - n] - 1.0
        p_ord = sorted(prev, key=lambda k: -prev[k])
        climb = [{"name": k, "from": p_ord.index(k) + 1, "to": rk[k]} for k in p_ord if k in rk]

    # Themes (only if we have spark data for stocks, e.g., when market open or F&O)
    themes = []
    if rng == "today":
        nifty_pct = (_index_value("NIFTY 50", sparks).get("pct")) or 0.0
        by = {}
        for s, c in cls.items():
            p = _live_price(s, sparks)
            if c.get("basic") and p.get("pct") is not None:
                by.setdefault(c["basic"], []).append((s, p["pct"], c.get("sector")))
        for b, rows in by.items():
            if len(rows) < 5:
                continue
            mid = statistics.median([r[1] for r in rows])
            if mid > nifty_pct:
                themes.append({"name": b, "parent": rows[0][2], "n": len(rows), "beat": sum(1 for r in rows if r[1] > nifty_pct), "pct": round(mid, 2)})
        themes.sort(key=lambda t: -t["pct"])

    news = []
    for sec in Y.SECTORS[:6]:
        for h in Y.sector_news(sec["name"], limit=3):
            news.append({**h, "sector": sec["name"]})
    news.sort(key=lambda h: h["time"], reverse=True)
    mk = Y.market_news()
    ds = _daily()
    dates = ds.get("dates") or []
    nh = ds.get("idx_series", {}).get("NIFTY 50")
    chart = None
    if dates and nh:
        n_c = min(60, len(dates), len(nh))
        c_dates = dates[-n_c:]
        chart = {"dates": c_dates, "a": [_r2(x) for x in nh[-n_c:]], "pins": _pins(mk + news, c_dates)}

    return {
        "range": rng,
        "nifty": {"v": _r2(_nifty_move(rng, sparks)), "last": _index_value("NIFTY 50", sparks).get("last")},
        "sectors": secs,
        "groups": Y.GROUPS,
        "climb": climb,
        "themes": themes[:8],
        "news": news[:14],
        "chart": chart,
        "snaps": [{"m": s["m"], "nifty": s["nifty"]} for s in snaps],
    }


def _stock_row(sym, sparks):
    c = _cls().get(sym) or {}
    st = _daily().get("stocks", {}).get(sym) or {}
    p = _live_price(sym, sparks)
    ltp = p.get("ltp")
    vol60 = st.get("vol60")
    vr = (p.get("volume") or 0) / vol60 if (vol60 and p.get("volume")) else None
    dma50 = st.get("dma50")
    high52 = c.get("high52") or st.get("high52")
    return {
        "sym": sym,
        "name": c.get("name") or sym,
        "group": c.get("industry") or "Other",
        "basic": c.get("basic"),
        "ltp": _r2(ltp),
        "pct": _r2(p.get("pct")),
        "mcap": c.get("mcap") or c.get("ffmc") or 0,
        "live": bool(p.get("live")),
        "w1": _r2(st.get("w1")),
        "m1": _r2(st.get("m1")),
        "m3": _r2(st.get("m3")),
        "above50": (ltp > dma50) if (ltp and dma50) else None,
        "near_high": bool(ltp and high52 and ltp >= high52 * 0.95),
        "vol_ratio": _r2(vr),
        "high52": _r2(high52),
        "dma50": _r2(dma50),
    }


def api_sector(name, rng="today"):
    sec = next((x for x in Y.SECTORS if x["name"].lower() == name.lower()), None)
    if not sec:
        return {"error": "unknown sector"}
    mem = _sec_members(sec)
    _FOCUS["syms"] = mem[:120]
    _FOCUS["until"] = time.time() + 60
    sparks = _refresh_sector_sparks(mem[:100])
    rows = [_stock_row(s, sparks) for s in mem]
    rows = [r for r in rows if r["ltp"]]

    groups = {}
    for r in rows:
        groups.setdefault(r["group"], []).append(r)
    glist = [
        {
            "name": g,
            "n": len(v),
            "mid": _r2(statistics.median([r["pct"] for r in v if r["pct"] is not None])) if any(r["pct"] is not None for r in v) else 0,
            "above50": sum(1 for r in v if r["above50"]),
            "stocks": sorted(v, key=lambda r: -(r["mcap"] or 0)),
        }
        for g, v in groups.items()
    ]
    glist.sort(key=lambda g: -sum(r["mcap"] or 0 for r in g["stocks"]))
    if len(glist) > 6:
        rest = [r for g in glist[5:] for r in g["stocks"]]
        glist = glist[:5] + [{
            "name": "Other index members",
            "n": len(rest),
            "mid": _r2(statistics.median([r["pct"] for r in rest if r["pct"] is not None])) if any(r["pct"] is not None for r in rest) else 0,
            "above50": sum(1 for r in rest if r["above50"]),
            "stocks": rest,
        }]

    ix = _index_value(sec["index"], sparks)
    vals = {s["name"]: _sector_move(s, "today", sparks) for s in Y.SECTORS}
    order = sorted([k for k in vals if vals[k] is not None], key=lambda k: -vals[k])
    rk = {k: i + 1 for i, k in enumerate(order)}
    snaps = _DAY_SNAPS["snaps"]
    first = snaps[0]["sec"] if snaps else {}
    rk_open = sorted(first, key=lambda k: -first[k]).index(sec["name"]) + 1 if sec["name"] in first else None

    ds = _daily()
    wk_above = sum(1 for r in rows if (ds.get("stocks", {}).get(r["sym"]) or {}).get("above50_wk"))
    news = Y.sector_news(sec["name"], limit=10)
    mid = _r2(statistics.median([r["pct"] for r in rows if r["pct"] is not None])) if any(r["pct"] is not None for r in rows) else None
    dates, s_vals = _series_for(sec)
    n_vals = ds.get("idx_series", {}).get("NIFTY 50")

    # Rank history across last 10 weeks
    rank_hist = []
    if dates and len(dates) > 75:
        all_ser = {s["name"]: _series_for(s)[1] for s in Y.SECTORS}
        for w in range(10, -1, -1):
            end = -1 - w * 5
            wvals = {}
            for k, sr in all_ser.items():
                if sr and len(sr) > 22 - end and sr[end - 21]:
                    wvals[k] = sr[end] / sr[end - 21] - 1.0
            w_ord = sorted(wvals, key=lambda k: -wvals[k])
            if sec["name"] in w_ord and len(dates) > abs(end):
                rank_hist.append({"date": dates[end], "rank": w_ord.index(sec["name"]) + 1})

    return {
        "name": sec["name"],
        "index": sec["index"],
        "group": sec["group"],
        "ix": {
            "last": ix.get("last"),
            "pct": ix.get("pct"),
            "w1": _r2(_sector_move(sec, "w1", sparks)),
            "m1": _r2(_sector_move(sec, "m1", sparks)),
            "m3": _r2(_sector_move(sec, "m3", sparks)),
            "pe": None,
            "live": bool(ix.get("live")),
        },
        "nifty": {
            "pct": _r2(_nifty_move("today", sparks)),
            "w1": _r2(_nifty_move("w1", sparks)),
            "m1": _r2(_nifty_move("m1", sparks)),
            "m3": _r2(_nifty_move("m3", sparks)),
            "pe": None,
        },
        "rank": rk.get(sec["name"]),
        "rank_open": rk_open,
        "n": len(rows),
        "middle": mid,
        "groups": glist,
        "others": [],
        "rank_hist": rank_hist,
        "inside": {
            "above50": sum(1 for r in rows if r["above50"]),
            "above50_wk": wk_above,
            "rose_week": sum(1 for r in rows if (r["w1"] or 0) > 0),
            "near_high": sum(1 for r in rows if r["near_high"]),
            "busy": sum(1 for r in rows if (r["vol_ratio"] or 0) > 1.5),
            "n": len(rows),
        },
        "movers": sorted([r for r in rows if r["w1"] is not None], key=lambda r: -r["w1"])[:6],
        "laggards": sorted([r for r in rows if r["w1"] is not None], key=lambda r: r["w1"])[:4],
        "news": news,
        "chart": _rel_chart(dates, s_vals, n_vals, news),
    }


def api_stock(sym):
    sym = sym.upper()
    c = _cls().get(sym) or {}
    sec = next((x for x in Y.SECTORS if sym in _sec_members(x)), None)
    peer_syms = [s for s in (_sec_members(sec) if sec else []) if (_cls().get(s) or {}).get("industry") == c.get("industry")]
    watch = list(dict.fromkeys([sym] + peer_syms[:30]))
    _FOCUS["syms"] = watch
    _FOCUS["until"] = time.time() + 60
    sparks = _refresh_sector_sparks(watch)
    row = _stock_row(sym, sparks)
    peers = [p for p in (_stock_row(s, sparks) for s in peer_syms) if p["ltp"]]

    against = []
    if sec:
        for k, lab in (("today", "Today"), ("w1", "Week"), ("m1", "1 month"), ("m3", "3 months")):
            a = row["pct"] if k == "today" else row[k]
            b = _sector_move(sec, k, sparks)
            against.append({"label": lab, "stock": _r2(a), "sector": _r2(b), "gap": _r2(a - b) if (a is not None and b is not None) else None})

    rank = None
    if sec and row["w1"] is not None:
        ws = sorted([p for p in (_stock_row(s, sparks) for s in _sec_members(sec)) if p["w1"] is not None], key=lambda p: -p["w1"])
        rank = {"pos": next((i + 1 for i, p in enumerate(ws) if p["sym"] == sym), None), "of": len(ws)}

    ds = _daily()
    st = ds.get("stocks", {}).get(sym) or {}
    dates = ds.get("dates") or []
    s_series = st.get("series")
    n_series = ds.get("idx_series", {}).get("NIFTY 50")
    sec_series = _series_for(sec)[1] if sec else None
    lines = None
    if s_series and len(s_series) >= 60:
        n_l = min(63, len(s_series))
        lines = {"stock": [_r2(x / s_series[-n_l] * 100.0) for x in s_series[-n_l:]]}
        if n_series and len(n_series) >= n_l:
            lines["nifty"] = [_r2(x / n_series[-n_l] * 100.0) for x in n_series[-n_l:]]
        if sec_series and len(sec_series) >= n_l:
            lines["sector"] = [_r2(x / sec_series[-n_l] * 100.0) for x in sec_series[-n_l:]]
        lines["m3"] = {"stock": _r2(st.get("m3")), "sector": _r2(_sector_move(sec, "m3", sparks)) if sec else None, "nifty": _r2(_nifty_move("m3", sparks))}

    news = Y.stock_news(sym, c.get("name"))
    vol60 = st.get("vol60")
    today_vol = _live_price(sym, sparks).get("volume") or c.get("volume")
    return {
        "sym": sym,
        "row": row,
        "cls": {k: c.get(k) for k in ("sector", "industry", "basic", "pe", "mcap", "delivery", "high52", "low52", "name")},
        "sector": sec and {"name": sec["name"], "index": sec["index"]},
        "peers": sorted(peers, key=lambda p: -(p["pct"] or -99)),
        "against": against,
        "rank": rank,
        "lines": lines,
        "news": news,
        "volume": {"today": today_vol, "normal": _r2(vol60), "ratio": _r2(today_vol / vol60) if (vol60 and today_vol) else None},
        "delivery": c.get("delivery"),
        "dma50": _r2(st.get("dma50")),
        "chart": _rel_chart(dates, s_series, n_series, news),
    }


def api_search(q):
    q = q.strip().upper()
    out = [{"type": "sector", "name": s["name"]} for s in Y.SECTORS if q in s["name"].upper()]
    for s, c in _cls().items():
        if q in s or q in (c.get("name") or "").upper():
            out.append({"type": "stock", "sym": s, "name": c.get("name"), "pct": _live_price(s).get("pct")})
        if len(out) > 14:
            break
    return out


def api_tick(syms):
    sparks = _refresh_sector_sparks(syms)
    out = {s: {"ltp": _r2(_live_price(s, sparks).get("ltp")), "pct": _r2(_live_price(s, sparks).get("pct"))} for s in syms}
    ix = {s["name"]: {"v": _r2(_index_value(s["index"], sparks).get("pct")), "last": _index_value(s["index"], sparks).get("last")} for s in Y.SECTORS}
    n = _index_value("NIFTY 50", sparks)
    return {"stocks": out, "sectors": ix, "nifty": {"v": _r2(n.get("pct")), "last": n.get("last")}, "time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "market": Y.market_status()}


class handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send_json(self, obj, code=200):
        body = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, ctype):
        if not path.exists():
            self.send_response(404)
            self.end_headers()
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            # Static web pages from web/
            if p in ("/", "/index.html"):
                return self._send_file(WEB / "index.html", "text/html; charset=utf-8")
            if p in ("/smart.html", "/sector.html", "/lab.html"):
                return self._send_file(WEB / p.lstrip("/"), "text/html; charset=utf-8")

            # Smart Money
            if p == "/api/sm/live":
                return self._send_json(api_sm_live(paths=q.get("paths", "1") == "1"))
            if p == "/api/sm/chart":
                return self._send_json(api_chart(q.get("sym", "NIFTY").upper(), q.get("tf", "5m"), with_daily=True))
            if p == "/api/sm/quote":
                sym = q.get("sym", "NIFTY").upper()
                d = Y.chart_bars(Y.yahoo_symbol(sym), "1m", "1d")
                return self._send_json({"ltp": d["ltp"], "time": d["time"], "prev": d["prev"]})

            # Research Note
            if p == "/api/research":
                sym = q.get("sym", "").upper()
                if not sym or sym in Y.ALL_INDICES:
                    return self._send_json({"error": "indices have no company report"})
                return self._send_json(RS.report(sym, fresh=q.get("fresh") == "1"))

            # Swing & Strategy Lab
            if p == "/api/lab/swing":
                return self._send_json(SW.swing_summary())
            if p == "/api/lab/trades":
                sym = q.get("sym", "NIFTY").upper()
                if sym not in Y.ALL_INDICES:
                    return self._send_json(SW.swing_trades_for(sym, q.get("strat") or None, q.get("exit") or None))
                return self._send_json(SW.index_orb_trades(sym, q.get("tf", "5m"), q.get("exit") or None))
            if p == "/api/lab/summary":
                ls = Y.load_json("lab_summary.json", None)
                return self._send_json({**ls, "list": ["ORB 15m"]} if ls else {"list": ["ORB 15m"], "note": "Index ORB 15m intraday mode"})
            if p == "/api/lab/journal":
                return self._send_json(Y.load_json("paper_journal.json", {"trades": []}))

            # Sector Map
            if p == "/api/status":
                ds = _daily()
                return self._send_json({
                    "ready": bool(_cls()) and bool(ds.get("stocks")),
                    "progress": "",
                    "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "classified": len(_cls()),
                    "history": len(ds.get("stocks") or {}),
                })
            if p == "/api/horizon":
                return self._send_json(api_horizon(q.get("range", "today")))
            if p == "/api/sector":
                return self._send_json(api_sector(q.get("name", "Energy"), q.get("range", "today")))
            if p == "/api/stock":
                return self._send_json(api_stock(q.get("sym", "RELIANCE")))
            if p == "/api/search":
                return self._send_json(api_search(q.get("q", "")))
            if p == "/api/chart":
                return self._send_json(api_chart(q.get("sym", "RELIANCE").upper(), q.get("tf", "5m"), with_daily=False))
            if p == "/api/tick":
                syms = [s.upper() for s in q.get("syms", "").split(",") if s][:150]
                return self._send_json(api_tick(syms))

            return self._send_json({"error": f"Not found: {p}"}, 404)
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self._send_json({"error": str(e)}, 500)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8010))
    print(f"Market LAB (Vercel mode): http://localhost:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()
