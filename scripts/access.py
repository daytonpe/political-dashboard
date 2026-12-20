#!/usr/bin/env python3
"""Manage who can log in to patdayton.com/politics (and any other app that uses the same list).

    python3 scripts/access.py list
    python3 scripts/access.py add friend@example.com another@example.com
    python3 scripts/access.py remove friend@example.com

It edits the "Invited people" policy in Cloudflare Access. People on the list log in by typing their
email and entering the one-time code Cloudflare sends them. Nobody else ever receives a code.

The Cloudflare API token is read from CLOUDFLARE_API_TOKEN or ~/.config/cloudflare/token
(never from this folder, so it can't be committed by accident).
"""
import json
import os
import pathlib
import sys
import urllib.error
import urllib.request

ACCOUNT_ID = "59d424609a27ffbf2c357d3eda41e878"  # not secret: it identifies the account, it can't unlock it
POLICY_NAME = "Invited people"
API = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/access/policies"


def token():
    t = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    f = pathlib.Path.home() / ".config" / "cloudflare" / "token"
    if not t and f.exists():
        t = f.read_text().strip()
    if not t:
        sys.exit("No Cloudflare token. Save it to ~/.config/cloudflare/token (see README).")
    return t


def call(method, url, body=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {token()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["result"]
    except urllib.error.HTTPError as e:
        sys.exit(f"Cloudflare said no ({e.code}): {e.read().decode()[:300]}")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("list", "add", "remove"):
        sys.exit(__doc__)
    cmd, emails = sys.argv[1], [e.strip().lower() for e in sys.argv[2:]]
    policy = next((p for p in call("GET", API) if p["name"] == POLICY_NAME), None)
    if not policy:
        sys.exit(f'No Access policy named "{POLICY_NAME}" in this account.')
    current = [r["email"]["email"].lower() for r in policy["include"] if "email" in r]
    others = [r for r in policy["include"] if "email" not in r]  # keep any non-email rules untouched

    if cmd == "add":
        bad = [e for e in emails if "@" not in e]
        if bad or not emails:
            sys.exit(f"Give one or more email addresses{': not valid: ' + ', '.join(bad) if bad else ''}")
        new = current + [e for e in emails if e not in current]
    elif cmd == "remove":
        new = [e for e in current if e not in emails]
        missing = [e for e in emails if e not in current]
        if missing:
            print("Not on the list (skipped):", ", ".join(missing))
    else:
        new = current

    if new != current:
        if not new and not others:
            sys.exit("Refusing to empty the list: that would lock everyone out.")
        call("PUT", f"{API}/{policy['id']}", {
            "name": policy["name"], "decision": policy["decision"],
            "session_duration": policy.get("session_duration", "720h"),
            "include": [{"email": {"email": e}} for e in new] + others,
            "exclude": policy.get("exclude", []), "require": policy.get("require", []),
        })
        print("Updated.")
    print(f"{len(new)} people can log in:")
    for e in new:
        print("  " + e)


if __name__ == "__main__":
    main()
