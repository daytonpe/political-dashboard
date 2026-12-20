#!/usr/bin/env python3
"""Download Washington State Legislature bills and floor votes, and write data/wa-bills.json.

Source: the Legislature's free web services (wslwebservices.leg.wa.gov), no key needed.

Covers the current two-year session (biennium) plus bills pre-filed for the next one. For the
current biennium it tracks every bill that got out of committee; for those that reached a floor
vote it also stores the final-passage roll calls, so the page can show how each legislator voted.

Run: python3 scripts/fetch_wa_bills.py
"""
import concurrent.futures as cf
import datetime as dt
import json
import pathlib
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "wa-bills.json"
CACHE = ROOT / "data" / "raw" / "wa-bills-cache.json"
WA = ROOT / "data" / "wa.json"
API = "https://wslwebservices.leg.wa.gov/LegislationService.asmx/"
NS = "{http://WSLWebServices.leg.wa.gov/}"
CACHE_VERSION = 2  # bump to refetch every bill after changing what gets stored


def get(op, **params):
    url = API + op + ("?" + urllib.parse.urlencode(params) if params else "")
    for attempt in range(6):
        try:
            with urllib.request.urlopen(url, timeout=60 + 30 * attempt) as r:
                return ET.fromstring(r.read())
        except (OSError, ET.ParseError):
            time.sleep(2 + 3 * attempt)
    raise RuntimeError(f"Couldn't reach the Legislature's web service for {op} {params}")


def txt(el, tag, default=""):
    found = el.find(NS + tag)
    return (found.text or "").strip() if found is not None and found.text else default


def biennium_of(year):
    start = year if year % 2 else year - 1
    return f"{start}-{str(start + 1)[2:]}"


def session_start(year):
    """Sessions start on the second Monday in January."""
    d = dt.date(year, 1, 8)
    return d + dt.timedelta(days=(7 - d.weekday()) % 7)


def number_of(bill_id):
    m = re.search(r"(\d+)$", bill_id or "")
    return m.group(1) if m else None


# ---- reading a bill's history ----
PASS = re.compile(r"^(Third reading, passed|Passed final passage)[^;]*; yeas, (\d+); nays, (\d+); absent, (\d+); excused, (\d+)")
REFER = re.compile(r"(?:referred to|refer to)\s+(.+?)\.?$", re.I)


def read_history(lines, origin):
    """lines: [(date, text)] sorted oldest first. Works out how far the bill got."""
    info = {"passedHouse": False, "passedSenate": False, "committee": False, "governor": None, "law": None,
            "committees": []}
    chamber = origin
    for date, text in lines:
        m = PASS.match(text)
        if m:
            total = sum(int(x) for x in m.groups()[1:])
            where = "House" if total > 70 else "Senate"  # 98 representatives vs. 49 senators
            info["passed" + where] = True
            chamber = "Senate" if where == "House" else "House"
            continue
        if re.search(r"Majority;.*do pass|Majority; do pass", text):
            info["committee"] = True
        r = REFER.search(text)
        if r and "Rules" not in r.group(1):
            name = r.group(1).strip()
            if not any(c["name"] == name and c["chamber"] == chamber for c in info["committees"]):
                info["committees"].append({"chamber": chamber, "name": name})
        if text.startswith("Governor signed"):
            info["governor"] = info["governor"] or "signed"
        elif text.startswith("Governor partially vetoed"):
            info["governor"] = "partial"
        elif text.startswith("Governor vetoed"):
            info["governor"] = "vetoed"
        c = re.match(r"Chapter (\d+), (\d{4}) Laws( PV)?", text)
        if c:
            info["law"] = f"Chapter {c.group(1)}, {c.group(2)} Laws" + (" (partially vetoed)" if c.group(3) else "")
    if info["governor"] in ("signed", "partial") or info["law"]:
        stage = 4
    elif info["passedHouse"] and info["passedSenate"]:
        stage = 3
    elif info["passedHouse"] or info["passedSenate"]:
        stage = 2
    elif info["committee"]:
        stage = 1
    else:
        stage = 0
    info["stage"] = stage
    return info


def roll_calls(biennium, number):
    out = []
    for rc in get("GetRollCalls", biennium=biennium, billNumber=number):
        motion = txt(rc, "Motion")
        if not re.search(r"final passage|concur|conference|override", motion, re.I):
            continue
        votes = {"Y": [], "N": [], "A": [], "E": []}
        for v in rc.iter(NS + "Vote"):
            code = (txt(v, "VOte") or txt(v, "Vote") or "?")[:1].upper()
            if code in votes:
                votes[code].append("wa" + txt(v, "MemberId"))
        out.append({"chamber": txt(rc, "Agency"), "date": txt(rc, "VoteDate")[:10], "motion": motion, **votes})
    out.sort(key=lambda v: v["date"])
    return out


def sponsors(biennium, bill_id):
    prime, others = None, []
    for s in get("GetSponsors", biennium=biennium, billId=bill_id):
        entry = {"id": "wa" + txt(s, "Id"), "name": txt(s, "Name")}
        if txt(s, "Type") == "Primary" and not prime:
            prime = entry
        else:
            others.append(entry["id"])
    return prime, others


def bill_url(number, year):
    return f"https://app.leg.wa.gov/billsummary?BillNumber={number}&Year={year}&Initiative=false"


def main():
    today = dt.date.today()
    current = biennium_of(today.year)
    start_year = int(current[:4])
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    party = {m["id"]: m["party"][:1] for m in json.loads(WA.read_text())["members"]} if WA.exists() else {}

    # Every bill (not resolution or memorial) introduced so far this biennium
    listing = {}
    for year in range(start_year, min(today.year, start_year + 1) + 1):
        for b in get("GetLegislationByYear", year=year):
            kind = b.find(NS + "ShortLegislationType")
            if kind is not None and txt(kind, "ShortLegislationType") == "B":
                listing[txt(b, "BillNumber")] = {"origin": txt(b, "OriginalAgency"), "year": year}
    print(f"{current}: {len(listing)} bills introduced", flush=True)

    # Every status change this biennium, a quarter at a time (one request each)
    history = {}
    d = dt.date(start_year, 1, 1)
    end = min(today, dt.date(start_year + 1, 12, 31))
    while d <= end:
        q_end = min(dt.date(d.year + (d.month + 2) // 12, (d.month + 2) % 12 + 1, 1) - dt.timedelta(days=1), end)
        for s in get("GetLegislativeStatusChangesByDateRange", biennium=current,
                     beginDate=d.isoformat(), endDate=q_end.isoformat()):
            n = number_of(txt(s, "BillId"))
            if n in listing:
                history.setdefault(n, []).append((txt(s, "ActionDate")[:10], re.sub(r"\s+", " ", txt(s, "HistoryLine")),
                                                  txt(s, "BillId")))
        d = q_end + dt.timedelta(days=1)

    tracked = {}
    for n, lines in history.items():
        lines.sort(key=lambda x: x[0])
        info = read_history([(a, b) for a, b, _ in lines], listing[n]["origin"])
        if info["stage"] >= 1:
            tracked[n] = (info, lines)
    print(f"  {len(tracked)} got out of committee or further; fetching details…", flush=True)

    def fetch(n):
        info, lines = tracked[n]
        key = f"{current}/{n}"
        last = lines[-1][0] if lines else ""
        hit = cache.get(key)
        if hit and hit.get("last") == last and hit.get("v") == CACHE_VERSION:
            return key, hit
        versions = list(get("GetLegislation", biennium=current, billNumber=n))
        if not versions:
            return key, None
        v = versions[-1]  # latest substitute/engrossed version
        # Substitute versions list the committee as sponsor; the original version lists the legislators
        original = ("HB " if listing[n]["origin"] == "House" else "SB ") + n
        prime, others = sponsors(current, original)
        votes = roll_calls(current, n) if info["stage"] >= 2 else []
        return key, {"v": CACHE_VERSION, "last": last, "label": txt(v, "BillId"), "short": txt(v, "ShortDescription"),
                     "long": txt(v, "LongDescription"), "prime": prime, "others": others, "votes": votes}

    failed = 0
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        for i, (key, rec) in enumerate(pool.map(lambda n: _safe(fetch, n), tracked), 1):
            if rec is None:
                failed += 1
            elif rec is not False:
                cache[key] = rec
            if i % 200 == 0:
                print(f"  {i}/{len(tracked)}", flush=True)
                CACHE.write_text(json.dumps(cache))
    CACHE.write_text(json.dumps(cache))

    def record(n, info, lines, extra, biennium, year, origin):
        cos = extra.get("others", [])
        prime = extra.get("prime") or {}
        parties = [party.get(i) for i in cos + ([prime["id"]] if prime.get("id") else [])]
        hist = [{"date": a, "text": b} for a, b, *_ in reversed(lines)][:25]
        return {
            "id": f"{biennium}/{n}", "number": n, "label": extra.get("label") or n, "short": extra.get("short", ""),
            "oneLine": extra.get("long", ""), "origin": origin, "sponsor": prime,
            "cosponsors": {"count": len(cos), "D": parties.count("D") - (party.get(prime.get("id")) == "D"),
                           "R": parties.count("R") - (party.get(prime.get("id")) == "R"), "ids": cos},
            "bipartisan": "D" in parties and "R" in parties,
            "stage": info["stage"], "passedHouse": info["passedHouse"], "passedSenate": info["passedSenate"],
            "governor": info["governor"], "law": info["law"], "committees": info["committees"],
            "latest": hist[0] if hist else {}, "history": hist, "votes": extra.get("votes", []),
            "url": bill_url(n, year),
        }

    sessions = []
    bills = [record(n, info, lines, cache.get(f"{current}/{n}", {}), current, listing[n]["year"], listing[n]["origin"])
             for n, (info, lines) in tracked.items() if f"{current}/{n}" in cache]
    bills.sort(key=lambda b: b["latest"].get("date", ""), reverse=True)
    stages = [0] * 5
    for n, lines in history.items():
        stages[read_history([(a, b) for a, b, _ in sorted(lines)], listing[n]["origin"])["stage"]] += 1
    stages[0] += len(listing) - len(history)
    session_end = dt.date(start_year + 1, 3, 31)
    sessions.append({"biennium": current, "label": f"{start_year}–{str(start_year + 1)[2:]} session",
                     "status": "ended" if today > session_end else "active",
                     "introduced": len(listing), "stageCounts": stages, "bills": bills})

    # Bills pre-filed for the next session (December, before it convenes)
    pre = [b for b in get("GetPrefiledLegislation")
           if txt(b.find(NS + "ShortLegislationType"), "ShortLegislationType") == "B"]
    if pre:
        nb = txt(pre[0], "Biennium")
        year = int(nb[:4]) if nb != current else start_year + 1
        pre_bills = []

        def pre_fetch(b):
            prime, others = sponsors(nb, txt(b, "BillId"))
            return b, prime, others

        with cf.ThreadPoolExecutor(max_workers=8) as pool:
            for b, prime, others in pool.map(lambda b: _safe(pre_fetch, b, (b, None, [])), pre):
                n = txt(b, "BillNumber")
                prime = prime or {"id": "wa" + txt(b, "PrimeSponsorID"), "name": txt(b, "Sponsor").strip("()")}
                date = next((x for x in (txt(b, "IntroducedDate")[:10], txt(b.find(NS + "CurrentStatus"), "ActionDate")[:10])
                             if x and not x.startswith("0001")), "")
                info = {"stage": 0, "passedHouse": False, "passedSenate": False, "governor": None, "law": None, "committees": []}
                rec = record(n, info, [(date, "Pre-filed for introduction.")], {
                    "label": txt(b, "BillId"), "short": txt(b, "ShortDescription"), "long": txt(b, "LongDescription"),
                    "prime": prime, "others": others}, nb, year, txt(b, "OriginalAgency"))
                rec["prefiled"] = True
                pre_bills.append(rec)
        pre_bills.sort(key=lambda b: int(b["number"]))
        sessions.insert(0, {"biennium": nb, "label": f"{year} session", "status": "prefiled",
                            "starts": session_start(year).isoformat(), "introduced": len(pre_bills),
                            "stageCounts": [len(pre_bills), 0, 0, 0, 0], "bills": pre_bills})

    OUT.write_text(json.dumps({"updated": today.isoformat(), "pulledAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "sessions": sessions}))
    print(f"Wrote {sum(len(s['bills']) for s in sessions)} Washington bills to {OUT}"
          + (f" ({failed} couldn't be fetched; run again to retry)" if failed else ""))


def _safe(fn, arg, fallback=None):
    try:
        return fn(arg)
    except RuntimeError:
        return fallback if fallback is not None else (f"x/{arg}", None)


if __name__ == "__main__":
    main()
