#!/usr/bin/env python3
"""Measure recent news coverage of moving bills and write data/news.json.

Source: Google News search RSS feeds (free, no key). For each candidate bill it searches the
bill's name as an exact phrase over the last WINDOW_DAYS and counts the stories returned. The
feed returns at most 100 stories, so bills that hit the cap are also counted over the last two
days, which separates "big story this week" from "steady coverage".

These feeds are public but unofficial, so the script is gentle (about one request a second) and
caches results for a day.

Run after fetch_bills.py:  python3 scripts/fetch_news.py [--max 400]
"""
import argparse
import datetime as dt
import email.utils
import json
import pathlib
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
BILLS = ROOT / "data" / "bills.json"
OUT = ROOT / "data" / "news.json"
CACHE = ROOT / "data" / "raw" / "news-cache.json"
FEED = "https://news.google.com/rss/search"
WINDOW_DAYS = 14
CAP = 100
GAP = 1.0

_last = [0.0]


def search(phrase, days):
    """Returns the list of stories (title, source, link, date) for an exact phrase, or None on failure."""
    q = f'"{phrase}" when:{days}d'
    url = FEED + "?" + urllib.parse.urlencode({"q": q, "hl": "en-US", "gl": "US", "ceid": "US:en"})
    for attempt in range(4):
        wait = GAP - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (python-script)"})
            with urllib.request.urlopen(req, timeout=30) as r:
                root = ET.fromstring(r.read())
        except (OSError, ET.ParseError):
            time.sleep(5 * (attempt + 1))
            continue
        out = []
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            source = (it.findtext("source") or "").strip()
            if source and title.endswith(" - " + source):
                title = title[: -len(source) - 3]
            try:
                when = email.utils.parsedate_to_datetime(it.findtext("pubDate") or "").date().isoformat()
            except (TypeError, ValueError):
                when = ""
            out.append({"title": title, "source": source, "url": it.findtext("link") or "", "date": when})
        return out
    return None


def query_name(title):
    """'Pit River Land Transfer Act of 2026' → 'Pit River Land Transfer Act' (news rarely includes the year)."""
    name = re.sub(r"\s+of\s+(19|20)\d\d$", "", title.strip())
    return re.sub(r'["“”]', "", name)


def worth_checking(b, since):
    name = query_name(b["title"])
    # Needs a real short title ("… Act"), not "To amend…" boilerplate, and enough words to be specific
    return (b["latest"].get("actionDate", "") >= since and len(name.split()) >= 3
            and not name.lower().startswith(("to ", "a bill", "providing ", "making ")))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=400, help="most bills to check per run")
    args = ap.parse_args()

    data = json.loads(BILLS.read_text())
    today = dt.date.today()
    since = (today - dt.timedelta(days=45)).isoformat()
    cands = [b for b in data["bills"] if worth_checking(b, since)]
    cands.sort(key=lambda b: (b["stage"], b["latest"].get("actionDate", ""), b["cosponsors"]["count"]), reverse=True)
    cands = cands[:args.max]

    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    stale = [b for b in cands if cache.get(b["id"], {}).get("checked") != today.isoformat()
             or cache[b["id"]].get("source") != "google-news"]
    print(f"{len(cands)} bills to check for news coverage; {len(stale)} not checked today (~{len(stale) * 3 // 2 // 60 + 1} min)…",
          flush=True)

    for i, b in enumerate(stale, 1):
        name = query_name(b["title"])
        stories = search(name, WINDOW_DAYS)
        if stories is None:
            print(f"  Google News isn't responding; stopping after {i - 1} bills (rerun later to continue)", flush=True)
            break
        recent = len(search(name, 2) or []) if len(stories) >= CAP else None
        seen, heads = set(), []
        for s in stories:  # Google returns the most relevant first; skip duplicate headlines
            key = s["title"].lower()
            if key not in seen:
                seen.add(key)
                heads.append(s)
        cache[b["id"]] = {"checked": today.isoformat(), "source": "google-news", "count": len(stories),
                          "recent": recent, "headlines": heads[:4]}
        if i % 25 == 0 or len(stories) >= 50:
            print(f"  {i}/{len(stale)}  {b['label']} {name}: {len(stories)}{'+' if len(stories) >= CAP else ''} stories"
                  + (f" ({recent} in 2 days)" if recent is not None else ""), flush=True)
            CACHE.write_text(json.dumps(cache))
    CACHE.write_text(json.dumps(cache))

    # Still tied at the cap over two days? Count the last day too, so today's biggest story leads
    for b in cands:
        c = cache.get(b["id"], {})
        if (c.get("recent") or 0) >= CAP and c.get("dayChecked") != today.isoformat():
            day = search(query_name(b["title"]), 1)
            if day is not None:
                c["day"], c["dayChecked"] = len(day), today.isoformat()
    CACHE.write_text(json.dumps(cache))

    def score(b):
        c = cache.get(b["id"], {})
        return (c.get("count", 0), c.get("recent") or 0, c.get("day") or 0)

    ranked = sorted((b for b in cands if cache.get(b["id"], {}).get("count", 0) > 0), key=score, reverse=True)
    items = [{"id": b["id"], "count": cache[b["id"]]["count"], "capped": cache[b["id"]]["count"] >= CAP,
              "recent": cache[b["id"]].get("recent"), "day": cache[b["id"]].get("day"), "headlines": cache[b["id"]]["headlines"]} for b in ranked]
    OUT.write_text(json.dumps({"updated": today.isoformat(), "pulledAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "windowDays": WINDOW_DAYS, "source": "Google News",
                               "items": items}))
    print(f"Wrote news coverage for {len(items)} bills to {OUT}"
          + (f"; most covered: {ranked[0]['label']} {query_name(ranked[0]['title'])}" if ranked else ""))


if __name__ == "__main__":
    main()
