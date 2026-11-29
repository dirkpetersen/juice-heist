"""Download all EV stations for WA and OR from the NREL/NLR alt-fuel station API.

Raw pages go to temp/afdc/ (git-ignored). Re-running resumes from the saved pages.
Key: set NREL_API_KEY, otherwise the public DEMO_KEY is used (about 30 requests per hour).
Run: python3 scripts/fetch_afdc.py
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "temp" / "afdc"
API = "https://developer.nlr.gov/api/alt-fuel-stations/v1.json"
PAGE = 200
STATES = ["WA", "OR"]


def get(state, offset, key):
    q = urllib.parse.urlencode({"api_key": key, "fuel_type": "ELEC", "state": state,
                                "limit": PAGE, "offset": offset})
    with urllib.request.urlopen(f"{API}?{q}", timeout=60) as r:
        return json.load(r)


def main():
    key = os.environ.get("NREL_API_KEY", "DEMO_KEY")
    RAW.mkdir(parents=True, exist_ok=True)
    for state in STATES:
        offset = 0
        while True:
            f = RAW / f"{state}_{offset:05d}.json"
            if not f.exists():
                try:
                    page = get(state, offset, key)
                except urllib.error.HTTPError as e:
                    print(f"stopped at {state} offset {offset}: HTTP {e.code} (rate limit?). Re-run later.")
                    sys.exit(1)
                f.write_text(json.dumps(page))
            page = json.loads(f.read_text())
            n = len(page.get("fuel_stations", []))
            print(f"{state} offset {offset}: {n} stations")
            if n < PAGE:
                break
            offset += PAGE
    print("done")


if __name__ == "__main__":
    main()
