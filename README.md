# Political Dashboard

A plain-English view of who represents you and what's moving, in the U.S. Congress and the Washington State Legislature.

**Live at [patdayton.com/politics](https://patdayton.com/politics/)** (invite only; see [Who can log in](#who-can-log-in)).

![Overview tab](docs/images/overview.png)

## What's in it

| National | State (Washington) |
|---|---|
| **Overview:** party balance, seat maps, members by state | **WA House / WA Senate:** district map, your district, every legislator and their committees |
| **Senate / House:** every member, when they're up for election, lame ducks | **WA Bills:** where every bill ended up and how your own legislators voted |
| **Committees:** what each committee does and who sits on it | |
| **Bills:** what's moving, how far it got, and what's in the news | |
| **Iran War:** a timeline of the war's major events with gas, Brent crude and the Dow on the same timeline | |
| **Real Estate:** home prices, wages, mortgage rates, the Fed rate, inflation, affordability, housing starts and homeownership since 1970, with major events | |

Click any member to see their bills and committees:

![Member panel](docs/images/member-drawer.png)

The Bills tab shows every bill that has moved this Congress, with a one-line summary. An **In the news** card at the top shows the bills getting the most coverage:

![Bills tab](docs/images/bills.png)

Pick your legislative district once, and the WA tabs highlight it on the map and show how your legislators voted on each bill:

<p>
  <img src="docs/images/wa-map.png" alt="Washington district map" width="49%">
  <img src="docs/images/wa-bill-votes.png" alt="How your legislators voted" width="49%">
</p>

It works on phones too, and has a light/dark toggle (it follows your device setting until you pick one):

<p align="center"><img src="docs/images/phone.png" alt="Bill details on a phone" width="300"></p>

## How it's built

There's no server or framework, so there's little that can break:

- **`index.html`** is the whole app: one page of HTML, CSS and plain JavaScript.
- **`data/*.json`** holds the data the page loads, made by the scripts below.
- **`scripts/`** fetches and cleans up the data:

| Script | Makes | Source |
|---|---|---|
| `fetch.py` | members, committees, lame ducks, WA legislators, WA district map | [unitedstates/congress-legislators](https://github.com/unitedstates/congress-legislators), Wikipedia, [WA Legislature web services](https://wslwebservices.leg.wa.gov/), U.S. Census |
| `fetch_bills.py` | Congress bills and summaries | [Congress.gov API](https://api.congress.gov/) (needs a free key) |
| `fetch_news.py` | news coverage per bill | Google News search |
| `fetch_wa_bills.py` | WA bills and roll-call votes | WA Legislature web services |
| `fetch_markets.py` | gas, Brent crude and Dow prices for the Iran War tab | EIA weekly gasoline survey, Yahoo Finance (BZ=F, ^DJI) |
| `fetch_housing.py` | housing series since 1970 for the Real Estate tab | Census (new-home prices, housing starts, homeownership, household income), Freddie Mac PMMS, Federal Reserve H.15, BLS (CPI, median weekly earnings) |

### The Iran War timeline

`data/iran-war.json` is **curated by hand**, not fetched. Each event has a date, a type, a short summary and source links. The factual base is Wikipedia's *Timeline of the 2026 Iran war*; Breaking Points episodes and Robert Pape's analysis are linked on the events they covered. To add an event, copy an entry, keep `date` as `YYYY-MM-DD`, and use one of these types:

- `war`, `oil` → shown as **War & shipping**
- `diplomacy`, `politics` → shown as **Diplomacy & politics**
- `market`, `fed` → shown as **Markets & Fed**

Mark the biggest turning points `"weight": "major"` and they get a guide line through the charts. The prices refresh nightly with the other data.

### The Real Estate tab

`scripts/fetch_housing.py` downloads every series from free government sources, with no API keys. It doesn't use FRED, which blocks some networks. It writes `data/housing.json` and derives two things:

- **Prices and wages in today's dollars:** scaled by CPI-U to the latest month.
- **Medians, not averages:** prices, pay and income are medians, and the affordability baseline is the long-run median. Wages use BLS median weekly earnings of full-time workers, which start in 1979.
- **Years of income:** median new-home price ÷ median household income (from 1970), and ÷ median full-time earnings × 52 (from 1979). The chart marks 3× household income, the usual affordability benchmark.
- **Payment share:** principal and interest on the median new home with 20% down at that month's 30-year rate, divided by monthly median household income. Taxes and insurance are left out, and income is held flat after the latest Census year.

Home prices are the **median** sale price of **new** homes (Census, smoothed with a 3-month rolling median), the only free national sale-price series going back to the 1960s. Existing homes usually sell for somewhat less. The BLS API allows 25 requests a day without a key, and the script uses 6.

The events in `data/real-estate.json` are **curated by hand**, like the Iran War timeline. Types: `fed` (**Fed & rates**), `policy` (**Law & policy**) and `shock` (**Crises & shocks**). `recessions` holds the NBER recession dates that are shaded on the charts.

### Hosting

```
visitor ──► patdayton.com (Cloudflare)
              ├─ /politics/*  ──► Cloudflare Access login ──► Worker serving the static site
              └─ everything else ──► redirect to patdayton.medium.com
```

- **DNS:** Cloudflare, free plan. The domain is still registered at Squarespace, which points its nameservers to Cloudflare.
- **Site:** a [Cloudflare Worker with static assets](https://developers.cloudflare.com/workers/static-assets/) (`wrangler.jsonc`), served only at `patdayton.com/politics/*`. The public `workers.dev` address is turned off, so the login can't be bypassed.
- **Login:** [Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/applications/), free for up to 50 users.
- **Blog redirect:** a Cloudflare redirect rule sends every other path to Medium. It skips `/politics` and `/cdn-cgi`; the second one is needed for the login to work.
- **Daily refresh:** GitHub Actions (`.github/workflows/deploy.yml`).

Total cost: **$0/month**.

## Deploying

### Automatic (normal)

Every push to `main` deploys the site as it is in the repo. Every day at about 4–5am Pacific, GitHub Actions also re-fetches all the data and deploys it.

- You can also trigger it yourself: GitHub → **Actions** → *Refresh data and deploy* → **Run workflow**.
- If one data source is down, that day's deploy keeps the previous data for it and shows a warning in the run log.

The workflow uses three repository secrets (Settings → Secrets and variables → Actions):

| Secret | What it is |
|---|---|
| `CLOUDFLARE_API_TOKEN` | Cloudflare token named `patdayton-deploy`. It can only deploy Workers, edit Access lists and manage routes on patdayton.com |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account ID (not secret, but kept with the token) |
| `CONGRESS_API_KEY` | free key from [api.data.gov](https://api.data.gov/signup/) for Congress.gov |

### From your Mac

You'll need Node (`brew install node`) and the Cloudflare token saved at `~/.config/cloudflare/token`.

```sh
sh scripts/deploy.sh          # build + deploy what's in data/ right now
```

To refresh the data first:

```sh
python3 scripts/fetch.py           # members, committees, WA legislators   (~1 min)
python3 scripts/fetch_bills.py     # Congress bills (key in ~/.config/congress-dashboard/api-key)
python3 scripts/fetch_news.py      # news coverage (~8 min; run after fetch_bills)
python3 scripts/fetch_wa_bills.py  # WA bills and votes
sh scripts/deploy.sh
```

### Running it locally

```sh
python3 -m http.server 8765
# open http://localhost:8765
```

## Who can log in

People log in at [patdayton.com/politics](https://patdayton.com/politics/):

1. They type their email address.
2. They enter the 6-digit code Cloudflare emails them.
3. They stay logged in for 30 days on that device.

They don't need a Cloudflare account. Only addresses on the **Invited people** list get a code. Anyone else sees "code sent", but nothing arrives.

### Add or remove people

```sh
python3 scripts/access.py list
python3 scripts/access.py add friend@example.com another@example.com
python3 scripts/access.py remove friend@example.com
```

**Or in the dashboard:**

1. Go to [one.dash.cloudflare.com](https://one.dash.cloudflare.com) → **Access controls** → **Policies** → **Invited people** → **Edit**.
2. Add or remove an **Emails** rule.
3. Save.

**Removing someone only takes effect when their current login expires (up to 30 days).** To cut them off immediately, go to **Team & Resources → Users**, find them, and click **Revoke session**.

You can also allow a whole domain with the rule "Emails ending in" (for example `@example.com`).

### Reusing the login for another app

The **Invited people** list is shared, so a new app can use it without listing everyone again:

1. Give the app its own path in its `wrangler.jsonc`, e.g. `patdayton.com/recipes/*`.
2. In Zero Trust → Access → Applications, add a **Self-hosted** app for `patdayton.com/recipes` and attach the **Invited people** policy.
3. Add `and not starts_with(http.request.uri.path, "/recipes")` to the Medium redirect rule (Rules → Redirect Rules).

## Secrets: where they live

None of these are in this repo, and `.gitignore` keeps local caches out too.

| Secret | On your Mac | In GitHub |
|---|---|---|
| Cloudflare API token | `~/.config/cloudflare/token` (only you can read it) | `CLOUDFLARE_API_TOKEN` secret |
| Congress.gov API key | `~/.config/congress-dashboard/api-key` (only you can read it) | `CONGRESS_API_KEY` secret |

If a token ever leaks, roll it in Cloudflare (Profile → API Tokens → ⋯ → Roll). Then save the new one in both places.
