"""Refresh compact JSON snapshots (fno_meta, daily_stats, swing_summary + live radar, swing_trades_cand)
for Vercel deployment. Runs in GitHub Actions every 6 hours or locally."""
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import yahoo as Y
from lab import bars as B
from lab import swing as S
from lab import swing_live as SW
from sm import feed as F
from sm import market as M

DATA = ROOT / "data"


def _download_1d_batched(syms, period="5y"):
    """Fast batched 1d download using yfinance when available, falling back to B.fetch_all."""
    try:
        import yfinance as yf
    except ImportError:
        B.fetch_all(syms, tfs=("1d",), fresh_hours=12)
        return

    today = M.now_ist().date()
    todo = []
    for s in syms:
        p = B.path(s, "1d")
        if not p.exists() or time.time() - p.stat().st_mtime > 10 * 3600:
            todo.append(s)
    if not todo:
        print(f"All {len(syms)} 1d bars are fresh (<10h).", flush=True)
        return

    print(f"Downloading 5y daily bars for {len(todo)} symbols via yfinance...", flush=True)
    batch_size = 120
    for start in range(0, len(todo), batch_size):
        chunk = todo[start:start + batch_size]
        ytickers = [B.yahoo(s) for s in chunk]
        raw = yf.download(ytickers, period=period, interval="1d", group_by="ticker", auto_adjust=False, threads=True, progress=False)
        for s, yt in zip(chunk, ytickers):
            try:
                if isinstance(raw.columns, pd.MultiIndex):
                    if yt not in raw.columns.get_level_values(0):
                        continue
                    df = raw[yt].copy()
                else:
                    df = raw.copy()
                df = df[["Open", "High", "Low", "Close", "Volume"]].rename(columns=str.lower)
                df = df.dropna(subset=["open", "high", "low", "close"])
                if df.empty:
                    continue
                if df.index.tz is None:
                    df.index = df.index.tz_localize("UTC")
                df.index = df.index.tz_convert(M.IST)
                df["volume"] = df["volume"].fillna(0)
                df = df[~df.index.duplicated(keep="last")].sort_index()
                B.save(s, "1d", df)
            except Exception:
                continue
    print("Daily bars updated.", flush=True)


def build_fno_meta():
    existing = Y.load_json("fno_meta.json", {"stocks": {}, "daily_idx": {}})
    cls = Y.load_json("classification.json", {})
    meta = {}
    try:
        fno = F.fno_list()
        ind = F.industries()
        for s, info in fno.items():
            meta[s] = {
                "name": info.get("name") or s,
                "sector": F.sector_of(s, ind.get(s, "")),
                "ffmc": info.get("ffmc") or 0,
            }
        print(f"Fetched {len(meta)} F&O symbols from NSE.", flush=True)
    except Exception as e:
        print(f"NSE fno_list skipped ({e}); reusing existing {len(existing.get('stocks', {}))} F&O symbols.", flush=True)
        for s, info in (existing.get("stocks") or {}).items():
            meta[s] = {
                "name": info.get("name") or (cls.get(s) or {}).get("name") or s,
                "sector": info.get("sector") or "OTHERS",
                "ffmc": info.get("ffmc") or 0,
            }

    today = M.now_ist().date()
    for s, info in meta.items():
        d = B.load(s, "1d")
        if d is None or len(d) < 15:
            old = (existing.get("stocks") or {}).get(s) or {}
            for k in ("pdh", "pdl", "pdc", "range"):
                if k in old:
                    info[k] = old[k]
            continue
        past = d[[t.tz_convert(M.IST).date() < today for t in d.index]]
        if len(past) < 15:
            past = d
        rng = ((past["high"] - past["low"]) / past["close"].replace(0, np.nan)) * 100.0
        info["pdh"] = round(float(past["high"].iloc[-1]), 2)
        info["pdl"] = round(float(past["low"].iloc[-1]), 2)
        info["pdc"] = round(float(past["close"].iloc[-1]), 2)
        info["range"] = round(float(rng.iloc[-20:].mean()), 3)

    daily_idx = {}
    for k in ("NIFTY", "BANKNIFTY", "SENSEX"):
        d = B.load(k, "1d")
        if d is not None and len(d) >= 2:
            past = d[[t.tz_convert(M.IST).date() < today for t in d.index]]
            row = past.iloc[-1] if len(past) else d.iloc[-2]
            daily_idx[k] = {"pdh": round(float(row["high"]), 2), "pdl": round(float(row["low"]), 2), "pdc": round(float(row["close"]), 2)}

    out = {"built": int(time.time()), "stocks": meta, "daily_idx": daily_idx}
    (DATA / "fno_meta.json").write_text(json.dumps(out))
    print(f"Wrote data/fno_meta.json ({len(meta)} F&O stocks).", flush=True)


def build_daily_stats():
    cls = Y.load_json("classification.json", {})
    nifty_df = B.load("NIFTY", "1d")
    nifty_tbl = S.nifty_table()
    if nifty_df is None or len(nifty_df) < 70:
        raise RuntimeError("Missing NIFTY 1d bars.")
    nc = nifty_df["close"]
    dates = [str(x.date()) for x in nc.index[-70:]]
    nifty_w1 = round(float((nc.iloc[-1] / nc.iloc[-6] - 1) * 100), 2) if len(nc) > 6 else None
    nifty_m1 = round(float((nc.iloc[-1] / nc.iloc[-22] - 1) * 100), 2) if len(nc) > 22 else None
    nifty_m3 = round(float((nc.iloc[-1] / nc.iloc[-64] - 1) * 100), 2) if len(nc) > 64 else None

    stocks_out = {}
    all_syms = sorted({p.stem for p in (B.ROOT / "1d").glob("*.pkl")} - set(B.INDICES))
    for sym in all_syms:
        d = B.load(sym, "1d")
        if d is None or len(d) < 30:
            continue
        d = d[d["volume"] > 0]
        d = d[~d.index.duplicated(keep="last")]
        if len(d) < 30:
            continue
        c = d["close"]
        r = lambda n: round(float(c.iloc[-1] / c.iloc[-1 - n] - 1) * 100, 2) if len(c) > n else None
        row = {
            "d1": r(1),
            "w1": r(5),
            "m1": r(21),
            "m3": r(63),
            "dma50": round(float(c.iloc[-50:].mean()), 2),
            "vol60": round(float(d["volume"].iloc[-60:].mean() or 0), 1),
            "high52": round(float(d["high"].iloc[-250:].max()), 2),
            "last_close": round(float(c.iloc[-1]), 2),
            "above50_wk": bool(len(c) > 56 and c.iloc[-6] > c.iloc[-56:-6].mean()),
            "series": [round(float(x), 2) for x in c.iloc[-70:]],
        }
        if len(d) > 260:
            try:
                f = S.features(d, nifty_tbl)
                i = f["n"] - 1
                row["uptrend"] = bool(f["uptrend"][i])
                row["rs63"] = round(float(f["rs63"][i]), 1) if np.isfinite(f["rs63"][i]) else None
                row["from_high"] = round(float((f["c"][i] / f["hh252"][i] - 1) * 100), 1) if np.isfinite(f["hh252"][i]) else None
                row["atr_pct"] = round(float(f["atr"][i] / f["c"][i] * 100), 2)
                row["ret1y"] = round(float(c.iloc[-1] / c.iloc[-251] - 1) * 100, 1) if len(c) > 251 else None
            except Exception:
                pass
        stocks_out[sym] = row

    idx_series, idx_w1, idx_m1 = {}, {}, {}
    idx_map = {
        "NIFTY 50": "NIFTY",
        "NIFTY BANK": "BANKNIFTY",
        "NIFTY IT": "NIFTYIT",
        "NIFTY AUTO": "NIFTYAUTO",
        "NIFTY PHARMA": "NIFTYPHARMA",
        "NIFTY FMCG": "NIFTYFMCG",
        "NIFTY METAL": "NIFTYMETAL",
        "NIFTY REALTY": "NIFTYREALTY",
        "NIFTY ENERGY": "NIFTYENERGY",
        "NIFTY PSU BANK": "NIFTYPSUBANK",
        "NIFTY INFRASTRUCTURE": "NIFTYINFRA",
        "NIFTY FINANCIAL SERVICES": "FINNIFTY",
        "NIFTY MIDCAP SELECT": "MIDCPNIFTY",
    }
    for label, b_sym in idx_map.items():
        d = B.load(b_sym, "1d")
        if d is not None and len(d) >= 70:
            cc = d["close"]
            s70 = cc.iloc[-70:] / cc.iloc[-70] * 100.0
            idx_series[label] = [round(float(x), 2) for x in s70]
            if len(cc) > 6:
                idx_w1[label] = round(float((cc.iloc[-1] / cc.iloc[-6] - 1) * 100), 2)
            if len(cc) > 22:
                idx_m1[label] = round(float((cc.iloc[-1] / cc.iloc[-22] - 1) * 100), 2)

    # Extra Yahoo sector indices not in B.INDICES
    for label, yt in Y.YAHOO_IDX.items():
        if label in idx_series:
            continue
        try:
            bars = Y.chart_bars(yt, "1d", "1y")["bars"]
            if len(bars) >= 70:
                cc = [b["close"] for b in bars]
                base = cc[-70]
                idx_series[label] = [round(x / base * 100.0, 2) for x in cc[-70:]]
                idx_w1[label] = round((cc[-1] / cc[-6] - 1) * 100.0, 2)
                idx_m1[label] = round((cc[-1] / cc[-22] - 1) * 100.0, 2)
        except Exception:
            pass

    # Sector equal-weight median series (70d) for sectors without Yahoo index
    sec_series = {}
    for sec in Y.SECTORS:
        if "symbols" in sec:
            mems = [s for s in sec["symbols"] if s in stocks_out]
        else:
            mems = []
            for s, c in cls.items():
                if s not in stocks_out:
                    continue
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
                    mems.append(s)
        cols = [stocks_out[s]["series"] for s in mems if len(stocks_out[s].get("series") or []) == 70]
        if cols:
            arr = np.array(cols, dtype=float)
            rebased = arr / arr[:, [0]] * 100.0
            med = np.median(rebased, axis=0)
            sec_series[sec["name"]] = [round(float(x), 2) for x in med]

    out = {
        "built": int(time.time()),
        "dates": dates,
        "nifty_w1": nifty_w1,
        "nifty_m1": nifty_m1,
        "nifty_m3": nifty_m3,
        "idx_series": idx_series,
        "idx_w1": idx_w1,
        "idx_m1": idx_m1,
        "sec_series": sec_series,
        "stocks": stocks_out,
    }
    (DATA / "daily_stats.json").write_text(json.dumps(out))
    print(f"Wrote data/daily_stats.json ({len(stocks_out)} stocks).", flush=True)


def build_swing_snapshots():
    print("Running 5-year Swing Lab backtest...", flush=True)
    S.run_all()
    summ = SW.build_summary()
    live = SW.scan()
    summ["live"] = live
    (DATA / "swing_summary.json").write_text(json.dumps(summ, default=float))
    print(f"Wrote data/swing_summary.json (with live radar: {len(live['forming'])} forming, {len(live['signals'])} signals).", flush=True)

    nifty = S.nifty_table()
    cand = {}
    syms = [p.stem for p in sorted((B.ROOT / "1d").glob("*.pkl")) if p.stem not in S.SKIP]
    for s in syms:
        try:
            cand[s] = SW.trades_for(s, SW.CAND["strat"], SW.CAND["exit"], nifty)
        except Exception:
            continue
    (DATA / "swing_trades_cand.json").write_text(json.dumps(cand, default=float))
    print(f"Wrote data/swing_trades_cand.json ({len(cand)} stocks).", flush=True)


def main():
    cls = Y.load_json("classification.json", {})
    fno = Y.load_json("fno_meta.json", {"stocks": {}})
    syms = sorted(set(B.INDICES) | set(cls) | set(fno.get("stocks") or {}))
    if len(syms) < 100:
        syms = list(B.INDICES) + B.universe()
    _download_1d_batched(syms)
    build_fno_meta()
    build_daily_stats()
    build_swing_snapshots()


if __name__ == "__main__":
    main()
