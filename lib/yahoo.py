"""Pure-Python Yahoo Finance, Google News RSS, Wikipedia, and IST market clock helpers."""
import json
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import re
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}

YAHOO_IDX = {
    "NIFTY 50": "^NSEI",
    "NIFTY BANK": "^NSEBANK",
    "NIFTY IT": "^CNXIT",
    "NIFTY AUTO": "^CNXAUTO",
    "NIFTY PHARMA": "^CNXPHARMA",
    "NIFTY FMCG": "^CNXFMCG",
    "NIFTY METAL": "^CNXMETAL",
    "NIFTY REALTY": "^CNXREALTY",
    "NIFTY ENERGY": "^CNXENERGY",
    "NIFTY PSU BANK": "^CNXPSUBANK",
    "NIFTY MEDIA": "^CNXMEDIA",
    "NIFTY INFRASTRUCTURE": "^CNXINFRA",
    "NIFTY FINANCIAL SERVICES": "NIFTY_FIN_SERVICE.NS",
    "NIFTY HEALTHCARE INDEX": "NIFTY_HEALTHCARE.NS",
    "NIFTY CONSUMER DURABLES": "NIFTY_CONSR_DURBL.NS",
}

SM_INDICES = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}
ALL_INDICES = {
    "NIFTY": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "SENSEX": "^BSESN",
    "FINNIFTY": "NIFTY_FIN_SERVICE.NS",
    "MIDCPNIFTY": "NIFTY_MID_SELECT.NS",
}

SECTORS = [
    {"name": "Railways", "index": "NIFTY INDIA RAILWAYS PSU", "group": "Industrials & PSU",
     "symbols": ["IRCTC", "IRFC", "RVNL", "RAILTEL", "IRCON", "RITES", "CONCOR", "BEML", "TITAGARH", "JWL", "TEXRAIL", "RKFORGE", "HBLENGINE"]},
    {"name": "Energy", "index": "NIFTY ENERGY", "group": "Commodities & energy", "sector": ["Oil Gas & Consumable Fuels", "Power"]},
    {"name": "Infra", "index": "NIFTY INFRASTRUCTURE", "group": "Industrials & PSU", "sector": ["Construction"]},
    {"name": "Cons Durables", "index": "NIFTY CONSUMER DURABLES", "group": "Consumption", "sector": ["Consumer Durables"]},
    {"name": "Metal", "index": "NIFTY METAL", "group": "Commodities & energy", "sector": ["Metals & Mining"]},
    {"name": "Tourism", "index": "NIFTY INDIA TOURISM", "group": "Consumption", "basic": ["Hotels & Resorts", "Airline", "Tour, Travel Related Services", "Restaurants", "Airport & Airport services"]},
    {"name": "Defence", "index": "NIFTY INDIA DEFENCE", "group": "Industrials & PSU", "basic": ["Aerospace & Defense", "Ship Building & Allied Services", "Explosives"]},
    {"name": "Auto", "index": "NIFTY AUTO", "group": "Consumption", "sector": ["Automobile and Auto Components"]},
    {"name": "Chemicals", "index": "NIFTY CHEMICALS", "group": "Commodities & energy", "sector": ["Chemicals"]},
    {"name": "PSU Bank", "index": "NIFTY PSU BANK", "group": "Financials", "basic": ["Public Sector Bank"]},
    {"name": "Cap Markets", "index": "NIFTY CAPITAL MARKETS", "group": "Financials", "industry": ["Capital Markets"]},
    {"name": "Realty", "index": "NIFTY REALTY", "group": "Consumption", "sector": ["Realty"]},
    {"name": "FMCG", "index": "NIFTY FMCG", "group": "Consumption", "sector": ["Fast Moving Consumer Goods"]},
    {"name": "Fin Services", "index": "NIFTY FINANCIAL SERVICES", "group": "Financials", "sector": ["Financial Services"], "not_basic": ["Private Sector Bank", "Public Sector Bank"]},
    {"name": "Healthcare", "index": "NIFTY HEALTHCARE INDEX", "group": "Healthcare", "sector": ["Healthcare"], "not_basic": ["Pharmaceuticals"]},
    {"name": "IT", "index": "NIFTY IT", "group": "Tech & media", "sector": ["Information Technology"]},
    {"name": "Bank", "index": "NIFTY BANK", "group": "Financials", "industry": ["Banks"]},
    {"name": "Pharma", "index": "NIFTY PHARMA", "group": "Healthcare", "basic": ["Pharmaceuticals"]},
    {"name": "Media", "index": "NIFTY MEDIA", "group": "Tech & media", "sector": ["Media Entertainment & Publication"]},
    {"name": "Cement", "index": "NIFTY CEMENT", "group": "Commodities & energy", "sector": ["Construction Materials"]},
]
GROUPS = ["Tech & media", "Financials", "Healthcare", "Consumption", "Commodities & energy", "Industrials & PSU"]

NEWS_QUERY = {
    "Railways": "railway stocks OR IRCTC OR RVNL OR IRFC",
    "Energy": "power stocks OR oil gas stocks india OR coal india OR ntpc",
    "Infra": "infrastructure stocks india OR L&T order",
    "Cons Durables": "consumer durables stocks india OR dixon OR voltas OR havells",
    "Metal": "metal stocks india OR tata steel OR hindalco OR jsw steel",
    "Tourism": "hotel stocks india OR indigo OR tourism stocks",
    "Defence": "defence stocks india OR HAL OR BEL OR mazagon dock",
    "Auto": "auto stocks india OR maruti OR tata motors sales",
    "Chemicals": "chemical stocks india",
    "PSU Bank": "psu bank stocks OR SBI OR bank of baroda",
    "Cap Markets": "BSE share OR CDSL OR MCX OR capital market stocks",
    "Realty": "realty stocks india OR DLF OR godrej properties",
    "FMCG": "fmcg stocks india OR HUL OR ITC OR nestle india",
    "Fin Services": "nbfc stocks india OR bajaj finance",
    "Healthcare": "hospital stocks india OR apollo hospitals OR max healthcare",
    "IT": "IT stocks india OR infosys OR tcs OR wipro",
    "Bank": "bank stocks india OR HDFC bank OR ICICI bank",
    "Pharma": "pharma stocks india OR sun pharma OR usfda",
    "Media": "media stocks india OR zee OR sun tv OR PVR",
    "Cement": "cement stocks india OR ultratech OR ambuja",
}

_HOLIDAYS_CACHE = None
_NEWS_CACHE = {}
_MACRO_CACHE = {"t": 0.0, "v": {}}


def get_bytes(url, timeout=15):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_json(url, timeout=15):
    return json.loads(get_bytes(url, timeout=timeout))


def load_json(name, default=None):
    p = DATA / name
    try:
        return json.loads(p.read_text()) if p.exists() else (default if default is not None else {})
    except Exception:
        return default if default is not None else {}


def holidays():
    global _HOLIDAYS_CACHE
    if _HOLIDAYS_CACHE is not None:
        return _HOLIDAYS_CACHE
    d = load_json("holidays.json", {})
    _HOLIDAYS_CACHE = set(d.get("days") or [])
    return _HOLIDAYS_CACHE


def now_ist():
    return datetime.now(IST)


def is_trading_day(d):
    return d.weekday() < 5 and d.isoformat() not in holidays()


def market_status(t=None):
    t = t or now_ist()
    if not is_trading_day(t.date()):
        return "closed"
    m = t.hour * 60 + t.minute
    if m < 555:
        return "pre-open" if m >= 540 else "closed"
    return "open" if m < 930 else "closed"


def is_open():
    return market_status() == "open"


def minute_now():
    t = now_ist()
    return t.hour * 60 + t.minute - 555


def session_minute(ts):
    dt_ist = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(IST)
    return (dt_ist.hour - 9) * 60 + dt_ist.minute - 15, dt_ist.date().isoformat()


def next_expiry(key):
    hol = holidays()
    d = now_ist().date()
    for k in range(45):
        x = d + timedelta(days=k)
        if x.weekday() != (3 if key == "SENSEX" else 1):
            continue
        if key == "BANKNIFTY" and (x + timedelta(days=7)).month == x.month:
            continue
        e = x
        while e.weekday() >= 5 or e.isoformat() in hol:
            e -= timedelta(days=1)
        if e >= d:
            return e.isoformat()
    return None


def _spark_chunk(chunk):
    syms = ",".join(urllib.parse.quote(s) for s in chunk)
    url = f"https://query2.finance.yahoo.com/v7/finance/spark?symbols={syms}&range=1d&interval=1m"
    try:
        d = get_json(url, timeout=10)
    except Exception:
        return {}
    out = {}
    for res in (d.get("spark") or {}).get("result") or []:
        r = (res.get("response") or [None])[0]
        if not r or not r.get("timestamp"):
            continue
        ts = r["timestamp"]
        q = (r.get("indicators") or {}).get("quote") or [{}]
        closes = q[0].get("close") or []
        vols = q[0].get("volume") or []
        pts = []
        for i, t in enumerate(ts):
            c = closes[i] if i < len(closes) else None
            if c is not None:
                v = vols[i] if i < len(vols) and vols[i] is not None else 0
                pts.append((int(t), float(c), float(v)))
        m = r.get("meta") or {}
        if pts or m.get("regularMarketPrice"):
            out[res["symbol"]] = {
                "ltp": m.get("regularMarketPrice"),
                "prev": m.get("chartPreviousClose"),
                "time": m.get("regularMarketTime"),
                "pts": pts,
            }
    return out


def spark_batch(symbols, workers=8):
    uniq = list(dict.fromkeys(symbols))
    chunks = [uniq[i:i + 20] for i in range(0, len(uniq), 20)]
    out = {}
    if not chunks:
        return out
    with ThreadPoolExecutor(max_workers=min(workers, len(chunks))) as ex:
        for res in ex.map(_spark_chunk, chunks):
            out.update(res)
    return out


def chart_bars(yahoo_sym, tf="5m", rng=None):
    rng = rng or {"1m": "5d", "5m": "1mo", "15m": "60d", "60m": "2y", "1d": "5y"}[tf]
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(yahoo_sym)}?interval={tf}&range={rng}"
    d = get_json(url, timeout=15)["chart"]["result"][0]
    ts = d.get("timestamp") or []
    q = (d.get("indicators") or {}).get("quote") or [{}]
    o, h, l, c, v = (q[0].get(k) or [] for k in ("open", "high", "low", "close", "volume"))
    bars = []
    for i, t in enumerate(ts):
        if i >= len(c) or o[i] is None or h[i] is None or l[i] is None or c[i] is None:
            continue
        bars.append({
            "time": int(t),
            "open": float(o[i]),
            "high": float(h[i]),
            "low": float(l[i]),
            "close": float(c[i]),
            "volume": float(v[i]) if i < len(v) and v[i] is not None else 0.0,
        })
    m = d.get("meta") or {}
    return {
        "ltp": m.get("regularMarketPrice"),
        "prev": m.get("chartPreviousClose"),
        "time": m.get("regularMarketTime"),
        "bars": bars,
    }


def yahoo_symbol(sym):
    s = sym.upper()
    if s.startswith("^"):
        return s
    return ALL_INDICES.get(s, s + ".NS")


_RESULTS_RE = re.compile(r"\b(q[1-4]|quarter|results?|profit|earnings|revenue|ebitda|net income|fy2\d)\b", re.I)
_POLICY_RE = re.compile(r"\b(rbi|sebi|government|govt|ministry|policy|budget|tariff|gst|duty|cabinet|regulat|ban|subsid|import|export curb|centre|minister)\b", re.I)


def google_news(query, days=30, limit=15):
    key = (query, days)
    hit = _NEWS_CACHE.get(key)
    if hit and time.time() - hit[0] < 900:
        return hit[1][:limit]
    url = "https://news.google.com/rss/search?q=" + urllib.parse.quote(f"{query} when:{days}d") + "&hl=en-IN&gl=IN&ceid=IN:en"
    try:
        root = ET.fromstring(get_bytes(url, timeout=8))
    except Exception:
        return (hit[1] if hit else [])[:limit]
    out, seen = [], set()
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    for it in root.iter("item"):
        src = it.findtext("source", "")
        title = it.findtext("title", "")
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        k = title.lower()[:60]
        if k in seen:
            continue
        seen.add(k)
        try:
            t = parsedate_to_datetime(it.findtext("pubDate"))
        except Exception:
            continue
        if t < cutoff:
            continue
        tg = "RESULTS" if _RESULTS_RE.search(title) else "POLICY" if _POLICY_RE.search(title) else "NEWS"
        out.append({"time": t.isoformat(), "title": title, "source": src, "link": it.findtext("link", ""), "tag": tg})
    out.sort(key=lambda x: x["time"], reverse=True)
    _NEWS_CACHE[key] = (time.time(), out)
    return out[:limit]


def sector_news(name, limit=10):
    return google_news(NEWS_QUERY.get(name, name + " stocks india"), days=30, limit=limit)


def stock_news(sym, company=None):
    short = re.sub(r"\b(limited|ltd\.?|corporation|corp\.?|india|industries)\b", "", company or sym, flags=re.I).strip(" .,")
    return google_news(f'"{short}" OR {sym}', days=60, limit=12)


def market_news():
    return google_news('sensex OR nifty OR "stock market" india', days=30, limit=20)


def macro_quotes():
    if time.time() - _MACRO_CACHE["t"] < 6 * 3600 and _MACRO_CACHE["v"]:
        return _MACRO_CACHE["v"]
    syms = {"oil": "BZ=F", "inr": "USDINR=X", "metals": "HG=F", "us": "^GSPC"}
    out = {}
    def _one(kv):
        k, y = kv
        try:
            b = chart_bars(y, "1d", "6mo")["bars"]
            closes = [x["close"] for x in b]
            if closes:
                return k, {"now": round(closes[-1], 2), "chg3m": round((closes[-1] / closes[-64] - 1) * 100, 1) if len(closes) > 64 else None}
        except Exception:
            pass
        return k, None
    with ThreadPoolExecutor(max_workers=4) as ex:
        for k, val in ex.map(_one, syms.items()):
            if val:
                out[k] = val
    _MACRO_CACHE.update(t=time.time(), v=out)
    return out


def wiki_summary(name):
    if not name:
        return None
    short = re.sub(r"\b(limited|ltd\.?)$", "", name.strip(), flags=re.I).strip()
    try:
        s = get_json(
            "https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&srlimit=3&srsearch="
            + urllib.parse.quote(f"{short} company India"),
            timeout=6,
        )
        words = [w for w in re.findall(r"[a-z]+", short.lower()) if len(w) > 2][:3]
        for hit in (s.get("query") or {}).get("search") or []:
            title = hit["title"]
            if not any(w in title.lower() for w in words):
                continue
            p = get_json("https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(title.replace(" ", "_")), timeout=6)
            ext = p.get("extract") or ""
            if ext:
                sent = re.split(r"(?<=[.!?])\s+", ext)
                return {
                    "text": " ".join(sent[:3]),
                    "url": ((p.get("content_urls") or {}).get("desktop") or {}).get("page"),
                    "title": title,
                }
    except Exception:
        return None
    return None
