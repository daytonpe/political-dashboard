#!/usr/bin/env python3
"""Fetch the long-run housing series for the Real Estate tab and write data/housing.json.

Every source is a free, keyless government download (FRED blocks some networks, so it isn't used):

- New-home median sale price, monthly since 1963: Census Survey of Construction (price_cust.xlsx).
- 30-year fixed mortgage rate, weekly since April 1971: Freddie Mac Primary Mortgage Market Survey (PMMS_history.csv).
- Federal funds effective rate, daily since 1954: Federal Reserve H.15 data download.
- Consumer prices (CPI-U, all items, not seasonally adjusted) and median usual weekly earnings of full-time wage and
  salary workers (LEU0252881500, quarterly since 1979): BLS public API v1 (no key; 10 years per request, both series at once).
- Median household income, annual since 1967: Census CPS Table H-5 (all races, current dollars).
- Housing starts, seasonally adjusted annual rate, monthly since 1959: Census new residential construction (starts_cust.xlsx).
- Homeownership rate, quarterly since 1964: Census Housing Vacancy Survey Table 14.

Derived here:
- Prices and wages in today's dollars (scaled by CPI to the latest month).
- Years of pay to buy the median new home: price ÷ median household income, and price ÷ median full-time earnings × 52.
- Monthly principal and interest on the median new home with 20% down at that month's 30-year rate, as a share of
  median household income. Income is interpolated between annual figures and held flat after the latest year.

Run:  python3 scripts/fetch_housing.py
"""
import csv
import datetime as dt
import io
import json
import pathlib
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "housing.json"
START = "1970-01"
UA = {"User-Agent": "political-dashboard/1.0 (+https://github.com/daytonpe/political-dashboard)"}
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def get(url, data=None, tries=3):
    headers = dict(UA)
    if data is not None:
        headers["Content-Type"] = "application/json"
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except OSError as e:
            err = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"couldn't fetch {url}: {err}")


# ---------- a tiny .xlsx reader (stdlib only) ----------
def xlsx_sheets(blob):
    """Return {sheet name: [row, ...]} where each row is a list of cell values (str or float), columns A.. in order."""
    z = zipfile.ZipFile(io.BytesIO(blob))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
            shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
    rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    out = {}
    for s in ET.fromstring(z.read("xl/workbook.xml")).find("m:sheets", NS):
        rid = s.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        target = rels[rid].lstrip("/")
        path = target if target.startswith("xl/") else "xl/" + target
        rows = []
        for row in ET.fromstring(z.read(path)).iter(f"{{{NS['m']}}}row"):
            cells = {}
            for c in row.findall("m:c", NS):
                col = re.match(r"[A-Z]+", c.get("r")).group()
                idx = 0
                for ch in col:
                    idx = idx * 26 + ord(ch) - 64
                v = c.find("m:v", NS)
                if c.get("t") == "inlineStr":
                    val = "".join(t.text or "" for t in c.iter(f"{{{NS['m']}}}t"))
                elif v is None:
                    continue
                elif c.get("t") == "s":
                    val = shared[int(v.text)]
                elif c.get("t") in ("str", "e", "b"):
                    val = v.text
                else:
                    val = float(v.text)
                cells[idx - 1] = val
            rows.append([cells.get(i) for i in range(max(cells) + 1)] if cells else [])
        out[s.get("name")] = rows
    return out


def excel_month(serial):
    d = dt.date(1899, 12, 30) + dt.timedelta(days=int(serial))
    return f"{d.year:04d}-{d.month:02d}"


def num(v):
    return isinstance(v, float)


# ---------- sources ----------
def census_prices():
    rows = xlsx_sheets(get("https://www.census.gov/construction/nrs/xls/price_cust.xlsx"))["Monthly"]
    med, avg = {}, {}
    for r in rows:
        if len(r) >= 2 and num(r[0]) and r[0] > 20000:
            m = excel_month(r[0])
            if num(r[1]):
                med[m] = r[1]
            if len(r) > 2 and num(r[2]):
                avg[m] = r[2]
    return med, avg


def census_starts():
    rows = xlsx_sheets(get("https://www.census.gov/construction/nrc/xls/starts_cust.xlsx"))["Seasonally Adjusted"]
    return {excel_month(r[0]): r[1] for r in rows if len(r) >= 2 and num(r[0]) and r[0] > 20000 and num(r[1])}


def homeownership():
    rows = next(iter(xlsx_sheets(get("https://www.census.gov/housing/hvs/data/histtab14.xlsx")).values()))
    out, year = {}, None
    for r in rows:
        if not r or r[0] is None:
            continue
        a = str(r[0]).strip()
        y = re.match(r"^(\d{4})(\.0)?\b", a)
        if y:
            year = int(y.group(1))
            continue
        if year and a.lower().startswith("united states"):
            for q in range(4):
                v = r[q + 1] if len(r) > q + 1 else None
                if num(v):
                    out[f"{year}-{q * 3 + 1:02d}"] = v  # later (revised) rows overwrite earlier ones
    return out


def income():
    rows = next(iter(xlsx_sheets(get(
        "https://www2.census.gov/programs-surveys/cps/tables/time-series/historical-income-households/h05.xlsx")).values()))
    out, started = {}, False
    for r in rows:
        a = str(r[0]).strip() if r and r[0] is not None else ""
        y = re.match(r"^(\d{4})(\.0)?\b", a)
        if y and len(r) > 2 and num(r[2]):
            started = True
            out.setdefault(int(y.group(1)), r[2])  # first row for a year uses the newer survey method
        elif started and a:
            break  # next table block (e.g. "White Alone")
    return dict(sorted(out.items()))


def mortgage30():
    text = get("https://www.freddiemac.com/pmms/docs/PMMS_history.csv").decode("utf-8-sig")
    weekly = {}
    for r in csv.DictReader(io.StringIO(text)):
        try:
            m, d, y = r["date"].split("/")
            weekly.setdefault(f"{int(y):04d}-{int(m):02d}", []).append((f"{int(y):04d}-{int(m):02d}-{int(d):02d}", float(r["pmms30"])))
        except (ValueError, KeyError):
            continue
    monthly = {k: sum(v for _, v in vals) / len(vals) for k, vals in weekly.items()}
    weeks = sorted(x for vals in weekly.values() for x in vals)
    return monthly, weeks


def fedfunds():
    text = get("https://www.federalreserve.gov/datadownload/Output.aspx?rel=H15&series=c5025f4bbbed155a6f17c587772ed69e"
               "&lastobs=&from=&to=&filetype=csv&label=include&layout=seriescolumn").decode("utf-8-sig")
    days = {}
    for line in text.splitlines():
        m = re.match(r"^(\d{4})-(\d{2})-\d{2},([\d.]+)\s*$", line)
        if m:
            days.setdefault(f"{m.group(1)}-{m.group(2)}", []).append(float(m.group(3)))
    if len(days) < 600:
        raise RuntimeError("H.15 download looks wrong")
    return {k: sum(v) / len(v) for k, v in days.items()}


def bls(ids=("CUUR0000SA0", "LEU0252881500")):
    out = {i: {} for i in ids}
    this_year = dt.date.today().year
    for a in range(1969, this_year + 1, 10):
        body = json.dumps({"seriesid": list(ids), "startyear": str(a), "endyear": str(min(a + 9, this_year))}).encode()
        d = json.loads(get("https://api.bls.gov/publicAPI/v1/timeseries/data/", data=body))
        if d.get("status") != "REQUEST_SUCCEEDED":
            raise RuntimeError(f"BLS: {d.get('status')} {d.get('message')}")
        for s in d["Results"]["series"]:
            for p in s["data"]:
                per = p["period"]
                month = per[1:] if per.startswith("M") and per != "M13" else f"{(int(per[1:]) - 1) * 3 + 1:02d}" if per in ("Q01", "Q02", "Q03", "Q04") else None
                if month:
                    try:
                        out[s["seriesID"]][f"{p['year']}-{month}"] = float(p["value"])
                    except ValueError:
                        pass  # "-" for months not published (e.g. Oct 2025 shutdown)
        time.sleep(1)
    return {i: dict(sorted(v.items())) for i, v in out.items()}


# ---------- helpers ----------
def months(a, b):
    y, m = map(int, a.split("-"))
    while f"{y:04d}-{m:02d}" <= b:
        yield f"{y:04d}-{m:02d}"
        m += 1
        if m > 12:
            y, m = y + 1, 1


def trailing(d, n=3):
    """n-month trailing median (the monthly new-home price series is noisy)."""
    keys = sorted(d)
    out = {}
    for i, k in enumerate(keys):
        w = sorted(d[x] for x in keys[max(0, i - n + 1):i + 1])
        out[k] = w[len(w) // 2] if len(w) % 2 else (w[len(w) // 2 - 1] + w[len(w) // 2]) / 2
    return out


def pts(d, dp, lo=START):
    return [[k + "-01", round(v, dp)] for k, v in sorted(d.items()) if k >= lo]


def series(label, unit, source, d, dp):
    p = pts(d, dp)
    if len(p) < 20:
        raise RuntimeError(f"{label}: only {len(p)} points")
    print(f"{label}: {len(p)} points ({p[0][0]} → {p[-1][0]}, last {p[-1][1]})")
    return {"label": label, "unit": unit, "source": source, "points": p}


def main():
    med_raw, _ = census_prices()
    med = trailing(med_raw)
    starts = census_starts()
    own = homeownership()
    inc = income()
    mort, weeks = mortgage30()
    ff = fedfunds()
    b = bls()
    c, wage = b["CUUR0000SA0"], b["LEU0252881500"]

    last_cpi_month = max(c)
    base = c[last_cpi_month]

    def cpi_at(m):  # nearest published CPI on or before m (covers unpublished months)
        k = max((x for x in c if x <= m), default=None)
        return c[k] if k else None

    real = lambda d: {m: v * base / cpi_at(m) for m, v in d.items() if cpi_at(m)}
    infl = {}
    for m, v in c.items():
        y, mo = m.split("-")
        prev = c.get(f"{int(y) - 1}-{mo}")
        if prev:
            infl[m] = (v / prev - 1) * 100

    # median household income per month: linear between mid-year points, flat after the last year
    yrs = sorted(inc)

    def income_at(m):
        y, mo = map(int, m.split("-"))
        t = y + (mo - 1) / 12 - 0.5  # each annual figure sits at mid-year
        if t <= yrs[0]:
            return inc[yrs[0]]
        if t >= yrs[-1]:
            return inc[yrs[-1]]
        y0 = int(t)
        return inc[y0] + (inc[y0 + 1] - inc[y0]) * (t - y0)

    pay, share = {}, {}
    for m in sorted(set(med) & set(mort)):
        r, n = mort[m] / 1200, 360
        p = 0.8 * med[m] * r / (1 - (1 + r) ** -n)
        pay[m] = p
        share[m] = p / (income_at(m) / 12) * 100

    # years of pay to buy the median new home (inflation cancels: both are in the same month's dollars)
    ratio_hh = {m: med[m] / income_at(m) for m in med}
    ratio_pay = {m: med[m] / (w * 52) for m, w in wage.items() if m in med}

    record_low = min(weeks, key=lambda w: w[1])
    record_high = max(weeks, key=lambda w: w[1])
    data = {
        "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "dollarsOf": last_cpi_month,
        "series": {
            "price_med": series("Median new-home sale price", "$", "Census Survey of Construction (3-month rolling median)", med, -2),
            "price_med_real": series(f"Median new-home sale price, {last_cpi_month} dollars", "$", "Census, adjusted with BLS CPI-U", real(med), -2),
            "mortgage30": series("30-year fixed mortgage rate", "%", "Freddie Mac PMMS (monthly average)", mort, 2),
            "fedfunds": series("Federal funds effective rate", "%", "Federal Reserve H.15 (monthly average)", ff, 2),
            "inflation": series("Inflation (CPI-U, year over year)", "%", "BLS CPI-U, all items", infl, 1),
            "wage": series("Median weekly earnings, full-time workers", "$/wk", "BLS Current Population Survey (quarterly)", wage, 0),
            "wage_real": series(f"Median weekly earnings, {last_cpi_month} dollars", "$/wk", "BLS CPS, adjusted with BLS CPI-U", real(wage), 0),
            "ratio_hh": series("Median new-home price ÷ median household income", "x", "Derived from Census", ratio_hh, 2),
            "ratio_pay": series("Median new-home price ÷ median annual full-time earnings", "x", "Derived from Census, BLS", ratio_pay, 2),
            "payment": series("Monthly principal & interest, median new home, 20% down", "$", "Derived", pay, 0),
            "payshare": series("Mortgage payment as a share of median household income", "%", "Derived from Census, Freddie Mac", share, 1),
            "starts": series("Housing starts (annual rate)", "thousands", "Census new residential construction (SAAR)", starts, 0),
            "ownership": series("Homeownership rate", "%", "Census Housing Vacancy Survey, Table 14", own, 1),
        },
        "income": [[y, v] for y, v in inc.items() if y >= 1969],
        "mortgageRecords": {"low": record_low, "high": record_high, "latest": weeks[-1]},
    }
    OUT.write_text(json.dumps(data, separators=(",", ":")))
    print(f"record low {record_low}, record high {record_high}, latest week {weeks[-1]}")
    print(f"income {yrs[0]}–{yrs[-1]} (latest {inc[yrs[-1]]}); CPI through {last_cpi_month}")
    print(f"Wrote {OUT} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
