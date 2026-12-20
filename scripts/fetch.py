#!/usr/bin/env python3
"""Download current members of Congress and write a slim data/members.json.

Source: https://github.com/unitedstates/congress-legislators (public domain, no API key).
Run: python3 scripts/fetch.py
"""
import datetime as dt
import json
import pathlib
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "legislators-current.json"
OUT = ROOT / "data" / "members.json"
BASE = "https://unitedstates.github.io/congress-legislators/"
SOURCES = ["legislators-current.json", "committees-current.json", "committee-membership-current.json"]
DESCRIPTIONS = ROOT / "data" / "committee-descriptions.json"
COMMITTEES_OUT = ROOT / "data" / "committees.json"

# Non-voting House seats
TERRITORIES = {"DC", "PR", "GU", "VI", "AS", "MP"}


def download():
    RAW.parent.mkdir(parents=True, exist_ok=True)
    for name in SOURCES:
        with urllib.request.urlopen(BASE + name, timeout=60) as r:
            (RAW.parent / name).write_bytes(r.read())


def years_between(start, end):
    return (end - start).days / 365.25


def build():
    today = dt.date.today()
    people = json.loads(RAW.read_text())
    members = []
    for p in people:
        terms = p["terms"]
        cur = terms[-1]
        chamber = "senate" if cur["type"] == "sen" else "house"
        same = [t for t in terms if t["type"] == cur["type"]]
        first_in_chamber = same[0]["start"]
        served = sum(
            years_between(
                dt.date.fromisoformat(t["start"]),
                min(dt.date.fromisoformat(t["end"]), today),
            )
            for t in terms
            if dt.date.fromisoformat(t["start"]) <= today
        )
        bday = p.get("bio", {}).get("birthday")
        age = None
        if bday:
            b = dt.date.fromisoformat(bday)
            age = today.year - b.year - ((today.month, today.day) < (b.month, b.day))
        name = p["name"]
        members.append({
            "id": p["id"]["bioguide"],
            "name": name.get("official_full") or f'{name["first"]} {name["last"]}',
            "last": name["last"],
            "chamber": chamber,
            "state": cur["state"],
            "district": cur.get("district"),
            "party": cur.get("party", "Unknown"),
            "rank": cur.get("state_rank"),
            "class": cur.get("class"),
            "voting": not (chamber == "house" and cur["state"] in TERRITORIES),
            "since": first_in_chamber,
            "termEnd": cur["end"],
            "yearsInCongress": round(served, 1),
            "age": age,
            "gender": p.get("bio", {}).get("gender"),
            "phone": cur.get("phone"),
            "office": cur.get("office") or cur.get("address"),
            "url": cur.get("url"),
            "contact": cur.get("contact_form"),
            "wikipedia": p["id"].get("wikipedia"),
        })
    members.sort(key=lambda m: (m["chamber"], m["state"], m["district"] or 0, m["last"]))
    OUT.write_text(json.dumps({"updated": today.isoformat(), "pulledAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "members": members}, indent=1))
    s = sum(m["chamber"] == "senate" for m in members)
    print(f"Wrote {len(members)} members ({s} senate, {len(members) - s} house) to {OUT}")


def role(title):
    t = (title or "").lower()
    if not t:
        return None
    if "ranking" in t:
        return "Ranking Member"
    if "vice" in t:
        return "Vice Chair"
    if "cochair" in t or "co-chair" in t:
        return "Co-Chair"
    if "ex officio" in t:
        return "Ex Officio"
    if "chair" in t:
        return "Chair"
    return title


def kind(c):
    n = c["name"]
    if c["type"] == "joint":
        return "Commission" if "Commission" in n else "Joint"
    if "Caucus" in n:
        return "Caucus"
    if "Subcommittee" in n:
        return "Select subcommittee"
    if "Select" in n:
        return "Select"
    if "Special" in n:
        return "Special"
    if c["thomas_id"] == "SLIA":
        return "Permanent"
    return "Standing"


SHORT_NAMES = {
    "HSQJ": "January 6 (Select Subcommittee)",
    "HSZS": "China Competition (Select)",
    "JCSE": "Helsinki Commission",
    "JSEC": "Economic",
    "SCNC": "International Narcotics Control Caucus",
}


def short_name(name):
    for pre in ("House Permanent Select Committee on ", "House Select Committee on ", "House Select Subcommittee to ",
                "Senate Select Committee on ", "Senate Special Committee on ", "House Committee on the ",
                "Senate Committee on the ", "House Committee on ", "Senate Committee on ", "Committee on ",
                "United States Senate Caucus on ", "Joint Committee of Congress on the ", "Joint Committee on ",
                "Commission on "):
        if name.startswith(pre):
            rest = name[len(pre):]
            return rest[0].upper() + rest[1:]
    return name.replace("House ", "", 1).replace(" Committee", "") if name.startswith("House ") else name


def build_committees():
    raw = RAW.parent
    committees = json.loads((raw / "committees-current.json").read_text())
    membership = json.loads((raw / "committee-membership-current.json").read_text())
    desc = json.loads(DESCRIPTIONS.read_text())

    def roster(key):
        return [{
            "id": m.get("bioguide"),
            "name": m["name"],
            "side": m.get("party"),  # "majority" / "minority"
            "rank": m.get("rank"),
            "role": role(m.get("title")),
        } for m in sorted(membership.get(key, []), key=lambda m: (m.get("party") != "majority", m.get("rank") or 999))]

    out = []
    for c in committees:
        cid = c["thomas_id"]
        out.append({
            "id": cid,
            "name": c["name"],
            "short": SHORT_NAMES.get(cid) or short_name(c["name"]),
            "chamber": c["type"],
            "kind": kind(c),
            "description": desc.get(cid) or (c.get("jurisdiction") or "").split(". ")[0],
            "url": c.get("url"),
            "members": roster(cid),
            "subcommittees": [
                {"id": cid + s["thomas_id"], "name": s["name"], "members": roster(cid + s["thomas_id"])}
                for s in c.get("subcommittees", [])
            ],
        })
    order = {"house": 0, "senate": 1, "joint": 2}
    out.sort(key=lambda c: (order[c["chamber"]], c["kind"] != "Standing", c["short"]))
    COMMITTEES_OUT.write_text(json.dumps(out, indent=1))
    missing = [c["id"] for c in out if c["id"] not in desc]
    print(f"Wrote {len(out)} committees, {sum(len(c['subcommittees']) for c in out)} subcommittees to {COMMITTEES_OUT}"
          + (f" (no description for {missing})" if missing else ""))


# ---------- Lame ducks: members leaving at the end of this Congress ----------
# Source: Wikipedia's 2026 election pages (retirements, defeats, resignations sections).
WIKI_PAGES = {
    "house": "2026_United_States_House_of_Representatives_elections",
    "senate": "2026_United_States_Senate_elections",
}
DEPARTING_OUT = ROOT / "data" / "departing.json"
STATES = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR", "California": "CA", "Colorado": "CO",
    "Connecticut": "CT", "Delaware": "DE", "Florida": "FL", "Georgia": "GA", "Hawaii": "HI", "Idaho": "ID",
    "Illinois": "IL", "Indiana": "IN", "Iowa": "IA", "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA",
    "Maine": "ME", "Maryland": "MD", "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN",
    "Mississippi": "MS", "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
    "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY", "North Carolina": "NC",
    "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA",
    "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD", "Tennessee": "TN", "Texas": "TX",
    "Utah": "UT", "Vermont": "VT", "Virginia": "VA", "Washington": "WA", "West Virginia": "WV",
    "Wisconsin": "WI", "Wyoming": "WY",
}


def clean_wikitext(s):
    import re
    s = re.sub(r"<ref[^>]*/>", "", s)
    s = re.sub(r"<ref[^>]*>.*?</ref>", "", s, flags=re.S)
    s = re.sub(r"<ref[^>]*>.*$", "", s)  # ref cut off at end of line
    s = re.sub(r"\{\{efn[^{}]*\}\}", "", s)
    s = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", s)
    s = s.replace("''", "")
    return re.sub(r"\s+", " ", s).strip()


def norm(s):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if c.isalnum() or c == " ")


def parse_house(text):
    import re
    out, section = [], None
    for line in text.splitlines():
        h = re.match(r"^(=+)\s*(.*?)\s*=+\s*$", line)
        if h:
            title = h.group(2).lower()
            if len(h.group(1)) == 2:
                section = {"retirements": "retire", "nomination withdrawn": "withdrew", "resignations": "resigned",
                           "incumbents defeated": "defeated"}.get(title)
            elif section in ("defeated", "lost-primary", "lost-general"):
                if "primary" in title:
                    section = "lost-primary"
                elif "general" in title:
                    section = "lost-general"
            continue
        m = re.match(r"^#\{\{ushr\|(\w\w)\|(\w+)\|X\}\}:\s*(.*)$", line)
        if not m or section in (None, "defeated"):
            continue
        state, rest = m.group(1), m.group(3)
        name_m = re.search(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", rest)
        if not name_m:
            continue
        name = name_m.group(1)
        detail = clean_wikitext(rest)
        if section == "retire":
            reason = "Ran for another office" if ("retired to" in detail or "previously" in detail) else "Retiring"
        else:
            reason = {"withdrew": "Withdrew from race", "resigned": "Resigned",
                      "lost-primary": "Lost primary", "lost-general": "Lost re-election"}[section]
        detail = detail.replace("Incumbent ", "")
        out.append({"chamber": "house", "state": state, "name": name, "reason": reason, "detail": detail})
    return out


def parse_senate(text):
    import re
    out, section, election, state = [], None, None, None
    for line in text.splitlines():
        h = re.match(r"^(=+)\s*(.*?)\s*=+\s*$", line)
        if h:
            t = h.group(2).lower()
            section = {"retirements": "Retiring", "defeats": "defeat", "post-election changes": "Resigning early"}.get(t)
            if len(h.group(1)) == 2 and t != "gains and holds":
                section = None
            continue
        if not section:
            continue
        if line.startswith("!"):
            if "Primary" in line:
                election = "Lost primary"
            elif "General" in line:
                election = "Lost re-election"
            st = re.search(r"\[\[[^|\]]*\|([^\]]*)\]\]", line) or re.match(r"^!\s*([A-Z][A-Za-z ]+?)\s*(?:<br|$)", line)
            if st:
                state = STATES.get(re.sub(r"\s*\(.*\)", "", st.group(1)).strip())
            continue
        names = re.findall(r"\{\{sortname\|([^|}]*)\|([^|}]*)", line)
        if names and state:
            first, last = names[0]
            reason = election if section == "defeat" else section
            out.append({"chamber": "senate", "state": state, "name": f"{first} {last}", "reason": reason, "detail": ""})
            state = None  # the next sortname on the row is the successor
        elif names and not state and out and not out[-1]["detail"]:
            succ = " ".join(names[0])
            out[-1]["detail"] = ("Lost to " if out[-1]["reason"].startswith("Lost") else "Successor: ") + succ
    return out


def build_departing():
    raw = RAW.parent
    members = json.loads(OUT.read_text())["members"]
    entries = []
    for chamber, page in WIKI_PAGES.items():
        path = raw / f"wiki-{chamber}-2026.txt"
        try:
            url = f"https://en.wikipedia.org/w/index.php?title={page}&action=raw"
            req = urllib.request.Request(url, headers={"User-Agent": "congress-dashboard/0.1 (personal project)"})
            with urllib.request.urlopen(req, timeout=60) as r:
                path.write_bytes(r.read())
        except Exception as e:  # keep going with the last download if Wikipedia is unreachable
            print(f"Couldn't download {page}: {e}")
            if not path.exists():
                continue
        text = path.read_text()
        entries += parse_house(text) if chamber == "house" else parse_senate(text)

    departing, unmatched = {}, []
    for e in entries:
        cands = [m for m in members if m["chamber"] == e["chamber"] and m["state"] == e["state"]]
        toks = norm(e["name"]).split()
        hits = [m for m in cands if norm(m["last"]) in norm(e["name"])]
        if not hits:  # e.g. Wikipedia "Darline Graham" vs. legal last name "Graham Nordone"
            hits = [m for m in cands if toks and all(t in norm(m["name"]).split() for t in toks)]
        if len(hits) > 1:
            hits = [m for m in hits if toks and toks[0] in norm(m["name"])] or hits
        if len(hits) == 1:
            departing[hits[0]["id"]] = {"reason": e["reason"], "detail": e["detail"]}
        else:
            unmatched.append(f'{e["name"]} ({e["state"]}, {e["reason"]})')
    DEPARTING_OUT.write_text(json.dumps(departing, indent=1))
    print(f"Wrote {len(departing)} departing members to {DEPARTING_OUT}")
    if unmatched:
        print("  Not in current member list (already gone or name mismatch): " + "; ".join(unmatched))


# ---------- Washington State Legislature ----------
# Source: the Legislature's free web services (wslwebservices.leg.wa.gov), no key needed.
# The sponsor list covers everyone who served this biennium, including people who left partway
# through, so we build the current roster from active committee memberships instead: every
# sitting legislator is on at least one committee.
WA_API = "https://wslwebservices.leg.wa.gov/CommitteeService.asmx/"
WA_OUT = ROOT / "data" / "wa.json"
WA_SEATS = {"House": 98, "Senate": 49}


def build_wa():
    import urllib.parse
    import xml.etree.ElementTree as ET
    ns = "{http://WSLWebServices.leg.wa.gov/}"

    def get(op, **params):
        url = WA_API + op + ("?" + urllib.parse.urlencode(params) if params else "")
        with urllib.request.urlopen(url, timeout=60) as r:
            root = ET.fromstring(r.read())
        return [{c.tag.replace(ns, ""): (c.text or "").strip() for c in item} for item in root]

    committees, members = [], {}
    for c in get("GetActiveCommittees"):
        roster = get("GetActiveCommitteeMembers", agency=c["Agency"], committeeName=c["Name"])
        chamber = "wa-" + c["Agency"].lower()
        committees.append({"id": "wa-" + c["Id"], "name": c["Name"], "chamber": chamber,
                           "members": ["wa" + m["Id"] for m in roster]})
        for m in roster:
            mid = "wa" + m["Id"]
            members.setdefault(mid, {
                "id": mid,
                "name": f'{m["FirstName"]} {m["LastName"]}'.strip() or m["Name"],
                "last": m["LastName"],
                "chamber": chamber,
                "state": "WA",
                "district": int(m["District"]) if m["District"].isdigit() else None,
                "party": {"D": "Democrat", "R": "Republican"}.get(m["Party"][:1], m["Party"]),
                "voting": True,
                "phone": m["Phone"],
                "email": m["Email"],
                "committees": [],
            })["committees"].append("wa-" + c["Id"])
    # The Lieutenant Governor presides over the Senate and sits on Senate Rules, but isn't a senator.
    presiding = [m for m in members.values() if m["district"] is None]
    for m in presiding:
        del members[m["id"]]

    # Seats still short: fall back to the biennium sponsor list, flagged as unconfirmed.
    year = dt.date.today().year
    start = year if year % 2 else year - 1
    url = f"https://wslwebservices.leg.wa.gov/SponsorService.asmx/GetSponsors?biennium={start}-{str(start + 1)[2:]}"
    with urllib.request.urlopen(url, timeout=60) as r:
        sponsors = [{c.tag.replace(ns, ""): (c.text or "").strip() for c in item} for item in ET.fromstring(r.read())]
    for ch, per_district in (("House", 2), ("Senate", 1)):
        chamber = "wa-" + ch.lower()
        for district in range(1, 50):
            seated = [m for m in members.values() if m["chamber"] == chamber and m["district"] == district]
            if len(seated) >= per_district:
                continue
            for s in sponsors:
                mid = "wa" + s["Id"]
                if s["Agency"] == ch and s["District"] == str(district) and mid not in members:
                    members[mid] = {
                        "id": mid, "name": s["Name"], "last": s["LastName"], "chamber": chamber, "state": "WA",
                        "district": district, "party": {"D": "Democrat", "R": "Republican"}.get(s["Party"][:1], s["Party"]),
                        "voting": True, "phone": s["Phone"], "email": s["Email"], "committees": [], "unconfirmed": True,
                    }
                    print(f"  Note: {s['Name']} (WA {ch}, LD {district}) is on no committee; kept but flagged as unconfirmed")

    committees.sort(key=lambda c: (c["chamber"], c["name"]))
    WA_OUT.write_text(json.dumps({
        "updated": dt.date.today().isoformat(), "pulledAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "presiding": [{"name": m["name"], "title": "Lieutenant Governor, President of the Senate"} for m in presiding],
        "members": sorted(members.values(), key=lambda m: (m["chamber"], m["district"] or 0, m["last"])),
        "committees": committees,
    }, indent=1))
    print(f"Wrote {len(members)} Washington legislators and {len(committees)} committees to {WA_OUT}")


# ---------- Washington legislative district map ----------
# Source: U.S. Census Bureau TIGERweb, 2026 state legislative districts (upper chamber). Washington
# elects one senator and two representatives from each of the same 49 districts, so one map serves both.
WA_MAP_SRC = ("https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Legislative/MapServer/1/query"
              "?where=STATE%3D%2753%27&outFields=BASENAME&returnGeometry=true&outSR=4326"
              "&maxAllowableOffset=0.003&f=geojson")
WA_MAP_OUT = ROOT / "data" / "wa-districts.json"


def build_wa_map():
    import math
    raw = RAW.parent / "wa-districts.geojson"
    with urllib.request.urlopen(WA_MAP_SRC, timeout=120) as r:
        raw.write_bytes(r.read())
    feats = json.loads(raw.read_text())["features"]

    # Simple equirectangular projection, scaled for Washington's latitude.
    kx = math.cos(math.radians(47.3))
    lons = [p[0] for f in feats for poly in polys(f) for ring in poly for p in ring]
    lats = [p[1] for f in feats for poly in polys(f) for ring in poly for p in ring]
    lon0, lat1 = min(lons), max(lats)
    scale = 1000 / ((max(lons) - lon0) * kx)

    def xy(p):
        return ((p[0] - lon0) * kx * scale, (lat1 - p[1]) * scale)

    districts = {}
    for f in feats:
        n = f["properties"]["BASENAME"]
        parts, best = [], (0, 0, 0)
        for poly in polys(f):
            for i, ring in enumerate(poly):
                pts = [xy(p) for p in ring]
                parts.append("M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + "Z")
                if i == 0:  # area-weighted centroid of the largest outer ring, for the label
                    a = cx = cy = 0.0
                    for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
                        c = x0 * y1 - x1 * y0
                        a += c; cx += (x0 + x1) * c; cy += (y0 + y1) * c
                    if abs(a) > abs(best[0]):
                        best = (a, cx / (3 * a), cy / (3 * a))
        districts[n] = {"d": "".join(parts), "x": round(best[1], 1), "y": round(best[2], 1), "area": round(abs(best[0]) / 2)}

    for n, (town, pop) in biggest_towns(feats).items():
        if n in districts:
            districts[n]["town"] = town
            districts[n]["townPop"] = pop

    height = (lat1 - min(lats)) * scale
    # Puget Sound close-up (roughly Olympia to Everett, Tacoma included), where most districts are small
    px0, py0 = xy((-123.15, 48.1))
    px1, py1 = xy((-121.65, 46.9))
    WA_MAP_OUT.write_text(json.dumps({
        "viewBox": [0, 0, 1000, round(height)],
        "puget": [round(px0), round(py0), round(px1 - px0), round(py1 - py0)],
        "districts": districts,
    }))
    print(f"Wrote {len(districts)} district shapes to {WA_MAP_OUT}")


def polys(f):
    g = f["geometry"]
    return [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]


# Incorporated cities and towns with 2020 Census populations (TIGERweb, Census 2020 vintage)
WA_PLACES_SRC = ("https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/tigerWMS_Census2020/MapServer/26/query"
                 "?where=STATE%3D%2753%27&outFields=BASENAME,POP100,INTPTLAT,INTPTLON&returnGeometry=true"
                 "&outSR=4326&maxAllowableOffset=0.001&f=geojson")


def biggest_towns(district_feats):
    """For each district, the incorporated city/town with the most residents inside it.

    Cities often straddle district lines (Seattle spans about seven), so each city's population is
    split across districts in proportion to how much of its land falls in each, estimated by
    sampling a grid of points over the city. Returns {district: (name, estimated residents)}.
    """
    raw = RAW.parent / "wa-places.geojson"
    with urllib.request.urlopen(WA_PLACES_SRC, timeout=120) as r:
        raw.write_bytes(r.read())
    places = json.loads(raw.read_text())["features"]

    def inside(x, y, poly_list):  # even-odd rule across all rings handles holes
        hit = False
        for poly in poly_list:
            for ring in poly:
                j = len(ring) - 1
                for i in range(len(ring)):
                    xi, yi = ring[i][0], ring[i][1]
                    xj, yj = ring[j][0], ring[j][1]
                    if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                        hit = not hit
                    j = i
        return hit

    def bbox(poly_list):
        xs = [p[0] for poly in poly_list for ring in poly for p in ring]
        ys = [p[1] for poly in poly_list for ring in poly for p in ring]
        return min(xs), min(ys), max(xs), max(ys)

    dists = [(f["properties"]["BASENAME"], polys(f), bbox(polys(f))) for f in district_feats]

    def district_of(x, y):
        for n, pl, (x0, y0, x1, y1) in dists:
            if x0 <= x <= x1 and y0 <= y <= y1 and inside(x, y, pl):
                return n
        return None

    best = {}
    for p in places:
        props, pl = p["properties"], polys(p)
        x0, y0, x1, y1 = bbox(pl)
        steps = 24
        counts, total = {}, 0
        for i in range(steps):
            for j in range(steps):
                x = x0 + (i + 0.5) * (x1 - x0) / steps
                y = y0 + (j + 0.5) * (y1 - y0) / steps
                if inside(x, y, pl):
                    total += 1
                    n = district_of(x, y)
                    if n:
                        counts[n] = counts.get(n, 0) + 1
        if not total:  # tiny or oddly shaped town: use its official interior point
            n = district_of(float(props["INTPTLON"]), float(props["INTPTLAT"]))
            counts, total = ({n: 1}, 1) if n else ({}, 1)
        for n, c in counts.items():
            est = round(props["POP100"] * c / total)
            if est > best.get(n, ("", 0))[1]:
                best[n] = (props["BASENAME"], est)
    return best


if __name__ == "__main__":
    download()
    build()
    build_committees()
    build_departing()
    build_wa()
    build_wa_map()
