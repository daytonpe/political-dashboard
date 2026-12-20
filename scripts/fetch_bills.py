#!/usr/bin/env python3
"""Download bills that are moving in the current Congress and write data/bills.json.

Source: the official Congress.gov API (Library of Congress). Needs a free key from
https://api.data.gov/signup/ saved in ONE of:
  - the CONGRESS_API_KEY environment variable, or
  - the file ~/.config/congress-dashboard/api-key
Never put the key inside this project folder: the local web server shares every file in it.

Run: python3 scripts/fetch_bills.py            (first run takes a while; later runs reuse a cache)
     python3 scripts/fetch_bills.py --max 50   (cap how many bills get full details)

"Tracked" bills are bills and joint resolutions (the kinds that can become law) that either
  - had real action in the last 30 days (not just being introduced or referred), or
  - have passed at least one chamber, gone to the President, or become law.
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import html
import http.client
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "bills.json"
CACHE = ROOT / "data" / "raw" / "bills-cache.json"
KEY_FILE = pathlib.Path.home() / ".config" / "congress-dashboard" / "api-key"
API = "https://api.congress.gov/v3"
TYPES = ["hr", "s", "hjres", "sjres"]  # simple and concurrent resolutions can't become law
LABEL = {"hr": "H.R.", "s": "S.", "hjres": "H.J.Res.", "sjres": "S.J.Res."}
RECENT_DAYS = 30

# Latest-action wording that only means "a bill exists": introduced, referred, remarks
QUIET = re.compile(r"^(Introduced|Referred to|Read twice and referred|Sponsor introductory remarks|"
                   r"Submitted in the|Read the first time|Committee on .* referred to)", re.I)
# Latest-action wording that implies the bill already passed a chamber (or more)
BEYOND_CHAMBER = re.compile(r"Passed/agreed to in|Received in the (House|Senate)|Held at the desk|"
                            r"Presented to President|Signed by President|Became Public Law|Vetoed|"
                            r"Message on (House|Senate) action|Resolving differences|Pocket", re.I)
REPORTED = re.compile(r"Reported (\(Amended\) |with an amendment|with amendments|without amendment|"
                      r"favorably|by )|Ordered to be Reported|reported .*with", re.I)
COMMITTEE_ACTIVITY = re.compile(r"Hearings? held|Mark-?up|Ordered to be Reported|Subcommittee Consideration|"
                                r"Committee Consideration", re.I)


# A chamber's own same-day wording, plus the Library of Congress wording that's added a day or so later
HOUSE_PASSED = (r"Passed/agreed to in House|Passed House|On passage Passed|"
                r"On motion to suspend the rules and pass the (bill|resolution).*Agreed to")
SENATE_PASSED = r"Passed/agreed to in Senate|Passed Senate"


def stage_of(law, president, house, senate, committee):
    if law:
        return 5
    if president:
        return 4
    if house and senate:
        return 3
    if house or senate:
        return 2
    return 1 if committee else 0


def refine(rec):
    """Re-check passage using the saved action history (for bills cached before a fix to the patterns)."""
    texts = [a["text"] for a in rec["actions"]]
    has = lambda pat: any(re.search(pat, t, re.I) for t in texts)
    rec["passedHouse"] = rec["passedHouse"] or has(HOUSE_PASSED)
    rec["passedSenate"] = rec["passedSenate"] or has(SENATE_PASSED)
    rec["stage"] = max(rec["stage"], stage_of(False, False, rec["passedHouse"], rec["passedSenate"], rec["stage"] >= 1))
    return rec


def one_line(summary, official_title=""):
    """A one-sentence description: the opening 'This bill …' sentence of the CRS summary, else the official title."""
    m = re.search(r"\bThis (bill|joint resolution|act)\b", summary or "")
    if m:
        rest = summary[m.start():]
        # End at the first real sentence break (skip "e.g.", "i.e.", "U.S.", "No.")
        end = re.search(r"(?<!\be\.g)(?<!\bi\.e)(?<!\bU\.S)(?<!\bNo)\.(?=\s+[A-Z(]|$)", rest)
        sentence = rest[: end.start() + 1] if end else rest
        sentence = re.sub(r"^This (bill|act) ", "", sentence)
        sentence = sentence[0].upper() + sentence[1:]
    elif official_title:
        # "A bill to amend X to do Y, and for other purposes." → "Amends X to do Y."
        t = re.sub(r"^(A bill|A joint resolution|To)\s+(to\s+)?", "", official_title.strip(), flags=re.I)
        t = re.sub(r",? and for other purposes\.?$", "", t, flags=re.I).rstrip(".")
        verb, _, rest = t.partition(" ")
        verb = {"amend": "Amends", "require": "Requires", "provide": "Provides", "establish": "Establishes",
                "authorize": "Authorizes", "reauthorize": "Reauthorizes", "prohibit": "Prohibits",
                "direct": "Directs", "improve": "Improves", "expedite": "Expedites", "designate": "Designates",
                "extend": "Extends", "repeal": "Repeals", "modify": "Modifies", "make": "Makes"}.get(verb.lower(), verb[:1].upper() + verb[1:])
        sentence = f"{verb} {rest}".strip() + "."
    else:
        return ""
    return sentence if len(sentence) <= 220 else sentence[:220].rsplit(" ", 1)[0] + "…"


def current_congress(today):
    # A new Congress starts January 3 of each odd year (the 1st began in 1789)
    year = today.year if (today.year % 2 == 0 or (today.month, today.day) >= (1, 3)) else today.year - 1
    return (year - 1789) // 2 + 1


def load_key():
    key = os.environ.get("CONGRESS_API_KEY", "").strip()
    if not key and KEY_FILE.exists():
        key = KEY_FILE.read_text().strip()
    return key


class Api:
    def __init__(self, key):
        self.key, self.calls = key, 0

    def get(self, path, **params):
        params = {"format": "json", **params, "api_key": self.key}
        url = f"{API}{path}?{urllib.parse.urlencode(params)}"
        # The service often hangs on one request and answers the next instantly: give up early, retry often
        for attempt, timeout in enumerate([10, 10, 15, 15, 20, 30, 30, 60, 60, 90]):
            try:
                self.calls += 1
                # The service rejects Python's default client name, so identify the script plainly
                req = urllib.request.Request(url, headers={"User-Agent": "python-script/1.0", "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return {}
                if e.code in (429, 500, 502, 503, 504):
                    wait = 60 if e.code == 429 else 5 * (attempt + 1)
                    print(f"  API busy ({e.code}); waiting {wait}s…", flush=True)
                    time.sleep(wait)
                    continue
                raise SystemExit(f"Congress.gov API error {e.code} on {path}. If it's 403, check your API key.")
            except (OSError, http.client.HTTPException, ValueError):  # timeouts, dropped or garbled responses
                time.sleep(1 + attempt)
        raise RuntimeError(f"Couldn't reach the Congress.gov API for {path} after several tries.")

    def all_pages(self, path, item_key, **params):
        out, offset = [], 0
        while True:
            for round_ in range(4):  # a page that fails every quick retry gets a few more chances after a pause
                try:
                    page = self.get(path, limit=250, offset=offset, **params)
                    break
                except RuntimeError:
                    if round_ == 3:
                        raise
                    print(f"  {path} (offset {offset}) keeps failing; pausing 30s before trying again…", flush=True)
                    time.sleep(30)
            items = page.get(item_key, [])
            out += items
            total = page.get("pagination", {}).get("count", len(out))
            offset += len(items)
            if total > 1000 and items:  # progress for the long bill-list scans
                print(f"    {min(offset, total)}/{total}", flush=True)
            if not items or offset >= total:
                return out, total


def clean_html(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def committee_id(system_code):
    """Congress.gov 'hsba00' → our 'HSBA'; subcommittee 'hsba15' → 'HSBA15'."""
    c = (system_code or "").upper()
    return c[:4] if c.endswith("00") else c


def process(kind, detail, actions, summaries, cosponsors):
    """Turn raw API responses for one bill into the compact record the page uses."""
    b = detail["bill"]
    texts = [a.get("text", "") for a in actions]
    has = lambda pat: any(re.search(pat, t, re.I) for t in texts)
    origin = b.get("originChamber", "House")
    passed_house = has(HOUSE_PASSED) or (origin == "House" and has(r"Received in the Senate"))
    passed_senate = has(SENATE_PASSED) or (origin == "Senate" and has(r"Received in the House"))
    laws = b.get("laws") or []
    became_law = bool(laws) or has(r"Became Public Law")
    to_president = became_law or has(r"Presented to President")
    vetoed = has(r"Vetoed by President")
    reported = any(REPORTED.search(t) for t in texts)
    committee_activity = reported or any(COMMITTEE_ACTIVITY.search(t) for t in texts)

    stage = stage_of(became_law, to_president, passed_house, passed_senate, committee_activity)

    committees, seen = [], set()
    for a in actions:
        for c in a.get("committees", []) or []:
            cid = committee_id(c.get("systemCode"))
            if cid and cid not in seen:
                seen.add(cid)
                committees.append({"id": cid, "name": c.get("name", "")})

    # One line per distinct action; the Library of Congress repeats some chamber actions verbatim
    timeline, seen_t = [], set()
    for a in actions:
        key = (a.get("actionDate"), a.get("text"))
        if key in seen_t or not a.get("text"):
            continue
        seen_t.add(key)
        timeline.append({"date": a.get("actionDate"), "text": a.get("text"),
                         "chamber": (a.get("sourceSystem") or {}).get("name", "")})
    timeline.sort(key=lambda a: a["date"] or "", reverse=True)

    summary = ""
    if summaries:
        latest = max(summaries, key=lambda s: (s.get("actionDate") or "", s.get("updateDate") or ""))
        summary = clean_html(latest.get("text"))
        if len(summary) > 1600:
            summary = summary[:1600].rsplit(" ", 1)[0] + "…"

    party = {"D": 0, "R": 0, "I": 0}
    for c in cosponsors:
        p = (c.get("party") or "I")[:1]
        party[p if p in party else "I"] += 1
    sp = (b.get("sponsors") or [{}])[0]
    number = b.get("number")
    return {
        "id": f"{kind}{number}",
        "label": f"{LABEL[kind]} {number}",
        "title": b.get("title", ""),
        "introduced": b.get("introducedDate"),
        "origin": origin,
        "policyArea": (b.get("policyArea") or {}).get("name"),
        "sponsor": {"id": sp.get("bioguideId"), "name": sp.get("fullName", ""), "party": (sp.get("party") or "")[:1]},
        "cosponsors": {"count": len(cosponsors), **party},
        "latest": b.get("latestAction") or {},
        "stage": stage,
        "passedHouse": passed_house,
        "passedSenate": passed_senate,
        "vetoed": vetoed,
        "law": ", ".join(f'{l.get("type", "Public Law")} {l.get("number")}' for l in laws) or None,
        "committees": committees,
        "summary": summary,
        "actions": timeline[:40],
        "url": b.get("legislationUrl") or f"https://www.congress.gov/bill/{b.get('congress')}th-congress/",
        "updated": b.get("updateDate"),
    }


def is_candidate(item, since):
    text = (item.get("latestAction") or {}).get("text", "")
    date = (item.get("latestAction") or {}).get("actionDate", "")
    return bool(BEYOND_CHAMBER.search(text)) or (date >= since and not QUIET.search(text))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=1500, help="most bills to fetch full details for in one run")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    key = load_key()
    if not key:
        sys.exit("No Congress.gov API key found. Get a free one at https://api.data.gov/signup/ and save it to\n"
                 f"  {KEY_FILE}\nor set CONGRESS_API_KEY. (Don't put it inside the project folder.)")
    api = Api(key)
    today = dt.date.today()
    congress = current_congress(today)
    since = (today - dt.timedelta(days=RECENT_DAYS)).isoformat()

    print(f"Scanning the {congress}th Congress's bills…", flush=True)
    listing, totals = [], {}
    for kind in TYPES:
        items, total = api.all_pages(f"/bill/{congress}/{kind}", "bills", sort="updateDate desc")
        totals[kind] = total
        listing += [(kind, i) for i in items]
        print(f"  {LABEL[kind]}: {total} introduced", flush=True)

    cands = [(k, i) for k, i in listing if is_candidate(i, since)]
    cands.sort(key=lambda ki: (ki[1].get("latestAction") or {}).get("actionDate", ""), reverse=True)
    if len(cands) > args.max:
        print(f"  {len(cands)} candidates; fetching details for the {args.max} with the most recent action "
              f"(raise --max to get more)")
        cands = cands[:args.max]

    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    todo = [(k, i) for k, i in cands if cache.get(f'{k}{i["number"]}', {}).get("listUpdate") != i.get("updateDate")]
    print(f"{len(cands)} bills to track; {len(cands) - len(todo)} unchanged since last run, fetching {len(todo)}…", flush=True)

    failed = []

    def fetch(ki):
        try:
            return fetch_one(ki)
        except RuntimeError:  # skip this bill for now; the next run will try it again
            failed.append(f"{LABEL[ki[0]]} {ki[1]['number']}")
            return None

    def fetch_one(ki):
        kind, item = ki
        path = f"/bill/{congress}/{kind}/{item['number']}"
        detail = api.get(path)
        if not detail.get("bill"):
            return None
        actions = api.all_pages(path + "/actions", "actions")[0]
        summaries = api.get(path + "/summaries").get("summaries", [])
        cos = api.all_pages(path + "/cosponsors", "cosponsors")[0] if detail["bill"].get("cosponsors", {}).get("count") else []
        return f"{kind}{item['number']}", {"listUpdate": item.get("updateDate"),
                                           "record": process(kind, detail, actions, summaries, cos)}

    done = 0
    with cf.ThreadPoolExecutor(max_workers=args.workers) as pool:
        for result in pool.map(fetch, todo):
            done += 1
            if result:
                cache[result[0]] = result[1]
            if done % 50 == 0:
                print(f"  {done}/{len(todo)} ({api.calls} API calls so far)", flush=True)
                CACHE.write_text(json.dumps(cache))  # save progress in case the run is interrupted
    CACHE.write_text(json.dumps(cache))

    wanted = {f'{k}{i["number"]}' for k, i in cands}
    # Bills without a CRS summary yet: fetch the official title instead, once
    need = [k for k in wanted if k in cache and not cache[k]["record"]["summary"] and "officialTitle" not in cache[k]["record"]]
    if need:
        print(f"Fetching official titles for {len(need)} bills that don't have a summary yet…", flush=True)

        def title_of(k):
            kind = re.match(r"[a-z]+", k).group()
            try:
                titles = api.get(f"/bill/{congress}/{kind}/{k[len(kind):]}/titles").get("titles", [])
            except RuntimeError:
                return k, None
            official = [t for t in titles if "Official Title as Introduced" in (t.get("titleType") or "")] or \
                       [t for t in titles if "Official" in (t.get("titleType") or "")]
            return k, (official[0]["title"] if official else "")

        with cf.ThreadPoolExecutor(max_workers=args.workers) as pool:
            for k, t in pool.map(title_of, need):
                if t is not None:
                    cache[k]["record"]["officialTitle"] = t
        CACHE.write_text(json.dumps(cache))

    bills = [refine(v["record"]) for k, v in cache.items() if k in wanted]
    for b in bills:
        b["oneLine"] = one_line(b["summary"], b.get("officialTitle", ""))
    # Keep bills that are actually moving: recent real action, or past one chamber
    bills = [b for b in bills if b["stage"] >= 2 or (b["latest"].get("actionDate", "") >= since and b["stage"] >= 1)
             or (b["latest"].get("actionDate", "") >= since and not QUIET.search(b["latest"].get("text", "")))]
    bills.sort(key=lambda b: b["latest"].get("actionDate", ""), reverse=True)

    end_year = 1789 + (congress - 1) * 2 + 2
    OUT.write_text(json.dumps({
        "updated": today.isoformat(),
        "pulledAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "congress": congress,
        "congressEnds": f"{end_year}-01-03",
        "recentDays": RECENT_DAYS,
        "introduced": totals,
        "bills": bills,
    }))
    if failed:
        print(f"Couldn't fetch {len(failed)} bills (run again to retry): {', '.join(failed[:20])}")
    print(f"Wrote {len(bills)} tracked bills to {OUT} ({api.calls} API calls)")


if __name__ == "__main__":
    main()
