"""NSE clock in IST (hours, holidays) and plain HTTP helpers shared by the app."""
import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
UA = {"User-Agent": "Mozilla/5.0"}
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DATA = Path(__file__).resolve().parent.parent / "data"
DATA.mkdir(exist_ok=True)
HOLI = DATA / "holidays.json"
NSE_COOKIES = DATA / "nse_cookies.txt"
_NSE_LOCK = threading.Lock()
_NSE_SESSION_TTL = 1200  # refresh NSE session cookies every 20 minutes
_CURL = shutil.which("curl")


def _prime_nse_cookies(timeout=20, force=False):
    """Initialize NSE session cookies via the nseindia.in landing page."""
    if not _CURL:
        return
    with _NSE_LOCK:
        if not force and NSE_COOKIES.exists() and (time.time() - NSE_COOKIES.stat().st_mtime) < _NSE_SESSION_TTL:
            return
        tmp = NSE_COOKIES.with_suffix(".tmp")
        res = subprocess.run(
            [
                _CURL, "-sS", "--compressed", "-L", "--max-time", str(timeout),
                "-c", str(tmp),
                "-H", f"User-Agent: {BROWSER_UA}",
                "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
                "-H", "Accept-Language: en-US,en;q=0.9",
                "https://www.nseindia.in/",
                "-o", "/dev/null", "-w", "%{http_code}",
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and res.stdout.strip() == "200" and tmp.exists():
            tmp.replace(NSE_COOKIES)
        else:
            tmp.unlink(missing_ok=True)


def _curl_nse(url, timeout=20):
    """Fetch a www.nseindia.in endpoint using curl (HTTP/2 + session cookies)."""
    _prime_nse_cookies(timeout=timeout)
    for attempt in range(2):
        cmd = [
            _CURL, "-sS", "--compressed", "-L", "--max-time", str(timeout),
            "-H", f"User-Agent: {BROWSER_UA}",
            "-H", "Accept: application/json, text/plain, */*",
            "-H", "Accept-Language: en-US,en;q=0.9",
            "-H", "Referer: https://www.nseindia.in/",
            "-w", "\n%{http_code}",
        ]
        if NSE_COOKIES.exists():
            cmd.extend(["-b", str(NSE_COOKIES)])
        cmd.append(url)
        res = subprocess.run(cmd, capture_output=True)
        if res.returncode != 0:
            raise urllib.error.URLError(res.stderr.decode(errors="replace").strip() or "curl failed")
        raw = res.stdout
        nl = raw.rfind(b"\n")
        body, code_b = (raw[:nl], raw[nl + 1:]) if nl != -1 else (b"", raw)
        try:
            code = int(code_b.strip())
        except ValueError:
            code = 0
        if code in (401, 403) and attempt == 0:
            _prime_nse_cookies(timeout=timeout, force=True)
            continue
        if code >= 400 or code == 0:
            raise urllib.error.HTTPError(url, code or 500, f"HTTP Error {code}", None, None)
        return body


def get(url, timeout=20):
    p = urllib.parse.urlparse(url)
    if p.netloc in ("www.nseindia.com", "www.nseindia.in") and _CURL:
        if p.netloc == "www.nseindia.com":
            url = urllib.parse.urlunparse(p._replace(netloc="www.nseindia.in"))
        return _curl_nse(url, timeout=timeout)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_json(url, timeout=20):
    return json.loads(get(url, timeout))


def holidays():
    """NSE trading holidays from NSE's public list, refreshed once a week."""
    try:
        d = json.loads(HOLI.read_text())
        if time.time() - d["fetched"] < 7 * 86400:
            return set(d["days"])
    except Exception:
        d = None
    try:
        rows = get_json("https://www.nseindia.com/api/holiday-master?type=trading", 15).get("CM", [])
        days = sorted({datetime.strptime(r["tradingDate"], "%d-%b-%Y").date().isoformat() for r in rows})
        HOLI.write_text(json.dumps({"days": days, "fetched": time.time()}))
        return set(days)
    except Exception:
        return set(d["days"]) if d else set()


def now_ist():
    return datetime.now(IST)


def is_trading_day(d, hol=None):
    return d.weekday() < 5 and d.isoformat() not in (hol if hol is not None else holidays())


def market_status(t=None):
    t = t or now_ist()
    m = t.hour * 60 + t.minute
    if not is_trading_day(t.date()):
        return "closed"
    if m < 555:
        return "pre-open" if m >= 540 else "closed"
    return "open" if m < 930 else "closed"


def is_open():
    return market_status() == "open"


def session_minutes(idx):
    """Minutes since 09:15 IST for a UTC index, and each bar's IST date."""
    lt = idx.tz_convert(IST)
    return (lt.hour - 9) * 60 + lt.minute - 15, pd.Index(lt.date)


def minute_now():
    t = now_ist()
    return t.hour * 60 + t.minute - 555
