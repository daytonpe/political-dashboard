#!/usr/bin/env python3
"""Fetch the price series for the Iran War tab and write data/markets.json.

- US regular gasoline, average $/gallon, weekly: EIA's own history table (series EMM_EPMR_PTE_NUS_DPG), with
  FRED's copy (GASREGW) as a fallback. No key needed.
- Brent crude front-month futures (BZ=F), daily close: Yahoo Finance chart API.
- Dow Jones Industrial Average (^DJI), daily close: Yahoo Finance chart API.

Yahoo's chart endpoint is public but unofficial. If it fails, FRED's daily Brent spot (DCOILBRENTEU) and DJIA
series are used instead, and the output records which source each series came from.

Run:  python3 scripts/fetch_markets.py
"""
import csv
import datetime as dt
import io
import json
import pathlib
import re
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "markets.json"
START = dt.date(2025, 12, 1)  # a few months of pre-war baseline before the 28 Feb 2026 strikes
UA = {"User-Agent": "political-dashboard/1.0 (+https://github.com/daytonpe/political-dashboard)"}  # EIA blocks generic script UAs


def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                return r.read()
        except OSError:
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"couldn't fetch {url}")


def eia_gas():
    """Weekly US regular gas from EIA's history page: rows like '2026-Nov | 11/02 4.153 | 11/09 3.995 ...'."""
    html = get("https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=pet&s=emm_epmr_pte_nus_dpg&f=w").decode("latin-1")
    rows = []
    for year, month_html in re.findall(r"(\d{4})-[A-Z][a-z]{2}</td>(.*?)</tr>", html.replace("&nbsp;", ""), flags=re.S):
        for m, d, val in re.findall(r"(\d{2})/(\d{2})</td>\s*<td[^>]*>\s*([\d.]+)", month_html):
            day = f"{year}-{m}-{d}"
            if day >= START.isoformat():
                rows.append([day, float(val)])
    return sorted(rows)


def fred(series):
    text = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={START.isoformat()}").decode()
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        date = r.get("observation_date") or r.get("DATE")
        val = r.get(series)
        if date and val not in (None, "", "."):
            rows.append([date, round(float(val), 3)])
    return rows


def yahoo(symbol):
    p1 = int(dt.datetime.combine(START, dt.time()).replace(tzinfo=dt.timezone.utc).timestamp())
    p2 = int(time.time()) + 86400
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(symbol)}"
           f"?period1={p1}&period2={p2}&interval=1d")
    res = json.loads(get(url))["chart"]["result"][0]
    out = []
    for ts, close in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if close is not None:
            day = dt.datetime.fromtimestamp(ts, dt.timezone.utc).date().isoformat()
            out.append([day, round(close, 2)])
    # keep one point per day (the last)
    return [list(x) for x in dict((d, v) for d, v in out).items()]


def series(label, unit, primary, fallback):
    for name, fn in (primary, fallback):
        try:
            pts = fn()
            if len(pts) > 20:
                print(f"{label}: {len(pts)} points from {name} ({pts[0][0]} → {pts[-1][0]}, last {pts[-1][1]})")
                return {"label": label, "unit": unit, "source": name, "points": pts}
        except Exception as e:  # noqa: BLE001 - try the fallback on any failure
            print(f"{label}: {name} failed ({e}); trying fallback")
    raise RuntimeError(f"no data for {label}")


def main():
    data = {
        "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "gas": series("US average gas price (regular)", "$/gal",
                      ("EIA weekly retail gasoline (regular)", eia_gas),
                      ("FRED GASREGW (EIA weekly)", lambda: fred("GASREGW"))),
        "brent": series("Brent crude (BZ=F)", "$/bbl",
                        ("Yahoo Finance BZ=F", lambda: yahoo("BZ=F")),
                        ("FRED DCOILBRENTEU (Brent spot)", lambda: fred("DCOILBRENTEU"))),
        "dow": series("Dow Jones Industrial Average", "points",
                      ("Yahoo Finance ^DJI", lambda: yahoo("^DJI")),
                      ("FRED DJIA", lambda: fred("DJIA"))),
    }
    OUT.write_text(json.dumps(data, separators=(",", ":")))
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    main()
