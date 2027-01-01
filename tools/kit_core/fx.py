"""The USD -> TRY rate of the day, kept in a small cache file, for tools that show dollar amounts in lira.

Source: the daily rates of the Turkish central bank (TCMB), USD "ForexSelling". TCMB publishes at about 15:30 Istanbul time on working days;
on weekends and holidays the file of the day before stays.

refresh() downloads only when the cached rate is older than the latest 15:30 and at most once per hour (a failed attempt counts); a failed
download keeps the cached rate. It waits up to TIMEOUT seconds, so call it from a background job, never while a status line is drawn.

Values a side passes: the path of the cache file, the names of its four fields, the time now, and the fetcher, a function without arguments
that returns the XML text (usually download() with the side's user agent).

  keys   field names of the cache in this order: the rate, its TCMB date (YYYY-MM-DD), when it was fetched, when it was last tried (epochs)
"""
import json
import os
import re
import urllib.request

URL = "https://www.tcmb.gov.tr/kurlar/today.xml"
TIMEOUT = 5
ATTEMPT_INTERVAL = 3600
TR = 3 * 3600          # Turkey is UTC+3 all year (no daylight saving since 2016)
RELEASE = 15 * 3600 + 30 * 60

_USD = re.compile(r'<Currency\b[^>]*CurrencyCode="USD"[^>]*>(.*?)</Currency>', re.S)
_SELLING = re.compile(r"<ForexSelling>\s*([0-9]+(?:[.,][0-9]+)?)\s*</ForexSelling>")
_DATE = re.compile(r'<Tarih_Date\b[^>]*\bTarih="(\d{2})\.(\d{2})\.(\d{4})"')   # TCMB's own tag and attribute names


def parse(xml):
    """The text of today.xml -> (rate, "YYYY-MM-DD", "" when it has no date), or None. A rate outside 1..1000 is refused."""
    m = _USD.search(xml)
    s = _SELLING.search(m.group(1)) if m else None
    if not s:
        return None
    rate = float(s.group(1).replace(",", "."))
    if not 1.0 <= rate <= 1000.0:
        return None
    t = _DATE.search(xml)
    return rate, ("%s-%s-%s" % (t.group(3), t.group(2), t.group(1)) if t else "")


def last_release(now):
    """Epoch of the latest 15:30 Istanbul time that is not after `now`."""
    local = now + TR
    y = local - local % 86400 + RELEASE
    if y > local:
        y -= 86400
    return y - TR


def read(path):
    """The cache as a dict, {} when there is none or it is not readable."""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def required(d, now, keys):
    """Whether the cache `d` is due for a download."""
    rate, _, fetched, tried = keys
    if now - float(d.get(tried) or 0) < ATTEMPT_INTERVAL:
        return False
    return not d.get(rate) or float(d.get(fetched) or 0) < last_release(now)


def write(path, d):
    """Replaces the cache in one step; the file is readable by its owner only."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = "%s.tmp%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, separators=(",", ":"))
    os.replace(tmp, path)


def download(user_agent):
    """The XML text from TCMB. Raises when it cannot be had."""
    request = urllib.request.Request(URL, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as r:
        return r.read(2_000_000).decode("utf-8", "replace")


def refresh(path, keys, now, fetch):
    """Fetches and caches the rate when due, and returns the cache. A fetch or a write that fails never raises."""
    d = read(path)
    if not required(d, now, keys):
        return d
    rate, date, fetched, tried = keys
    d[tried] = now
    try:
        result = parse(fetch())
        if result:
            d.update({rate: result[0], date: result[1], fetched: now})
    except Exception:
        pass
    try:
        write(path, d)
    except OSError:
        pass
    return d
