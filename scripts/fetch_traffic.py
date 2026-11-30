"""Download predicted drive times on I-5 from TomTom (historic traffic), for the commute model.

The route is cut into sections. For each section and each 30-minute departure slot, TomTom
gives the drive time from its historic traffic (we ask for a date at least a week ahead, so
live incidents do not count) and the drive time with no traffic.

  southbound: Monday 10:00 to Tuesday 14:00 (the Monday evening and Tuesday early trips)
  northbound: Thursday 08:00 to Friday 00:00 (the return)

Writes data/traffic-tomtom.json. About 450 requests (free tier: 2,500 a day).
Key: env TOMTOM_KEY, or the file temp/TOMTOM_KEY.

Run: python3 scripts/fetch_traffic.py
Self-check: python3 scripts/fetch_traffic.py --test   (no network)
"""
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from commute_plan import load_route  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "traffic-tomtom.json"
TZ = ZoneInfo("America/Los_Angeles")
URL = ("https://api.tomtom.com/routing/1/calculateRoute/{a}:{b}/json?key={key}&departAt={when}"
       "&traffic=true&routeType=fastest&travelMode=car&computeTravelTimeFor=all")
STEP_H = 0.5
# id, route mile where the section ends (the first starts at mile 0). "portland" must match
# A["portland_zone_miles"] in commute_plan.py.
SECTIONS = [("seattle_tacoma", 32.0), ("tacoma_olympia", 60.0), ("olympia_vancouver", 158.0),
            ("portland", 191.0), ("wilsonville_corvallis", None)]
WINDOWS = {"southbound": (10.0, 38.0), "northbound": (3 * 24 + 8.0, 4 * 24.0)}  # hours from Monday 00:00
MAX_REQUESTS = 600   # owner: stay in the TomTom free tier (2,500 requests a day); one run is about 450


def n_requests():
    return len(SECTIONS) * sum(int((hi - lo) / STEP_H) + 1 for lo, hi in WINDOWS.values())


def point_at(pts, cum, mile):
    i = min(range(len(cum)), key=lambda k: abs(cum[k] - mile))
    return pts[i]


def sections(pts, cum):
    out, start = [], 0.0
    for sid, end in SECTIONS:
        end = cum[-1] if end is None else end
        out.append({"id": sid, "from_mile": round(start, 1), "to_mile": round(end, 1),
                    "from": point_at(pts, cum, start), "to": point_at(pts, cum, end)})
        start = end
    return out


def base_monday(today=None):
    """The Monday at least 7 days ahead, so TomTom uses historic traffic only."""
    today = today or datetime.datetime.now(TZ).date()
    d = today + datetime.timedelta(days=7)
    return d + datetime.timedelta(days=(7 - d.weekday()) % 7)


def stamp(monday, h):
    t = datetime.datetime.combine(monday, datetime.time(), TZ) + datetime.timedelta(hours=h)
    return t.isoformat(timespec="seconds")


def get(url, tries=5):
    for k in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return json.load(r)["routes"][0]["summary"]
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503) or k == tries - 1:
                raise
            time.sleep(2 ** k)


def key():
    k = os.environ.get("TOMTOM_KEY") or (ROOT / "temp" / "TOMTOM_KEY").read_text()
    return k.strip()


def fetch():
    assert n_requests() <= MAX_REQUESTS, f"{n_requests()} requests is above the free tier budget {MAX_REQUESTS}"
    k = key()
    pts, cum = load_route()
    secs = sections(pts, cum)
    monday = base_monday()
    out = {"source": "TomTom Routing API, historic traffic (departAt a week or more ahead)",
           "fetched": datetime.datetime.now(TZ).isoformat(timespec="minutes"),
           "monday": monday.isoformat(), "step_h": STEP_H, "legs": {}}
    for leg, (lo, hi) in WINDOWS.items():
        slots = [lo + i * STEP_H for i in range(int((hi - lo) / STEP_H) + 1)]
        rows = []
        for s in secs:
            a, b = (s["from"], s["to"]) if leg == "southbound" else (s["to"], s["from"])
            mins, free, miles = [], None, None
            for h in slots:
                r = get(URL.format(a=f"{a[0]},{a[1]}", b=f"{b[0]},{b[1]}", key=k, when=stamp(monday, h)))
                mins.append(round(r["travelTimeInSeconds"] / 60, 1))
                free, miles = r["noTrafficTravelTimeInSeconds"] / 60, r["lengthInMeters"] / 1609.34
                time.sleep(0.25)  # stay under the free tier rate limit
            rows.append({"id": s["id"], "from_mile": s["from_mile"], "to_mile": s["to_mile"],
                         "tomtom_miles": round(miles, 1), "free_minutes": round(free, 1), "minutes": mins})
            print(f"{leg} {s['id']}: {min(mins)} to {max(mins)} min (free {free:.0f})")
        out["legs"][leg] = {"start_h": lo, "sections": rows}
    OUT.write_text(json.dumps(out, indent=1) + "\n")
    return OUT


def self_test():
    assert base_monday(datetime.date(2026, 11, 29)) == datetime.date(2026, 12, 7)  # Sunday -> Monday 8 days later
    assert base_monday(datetime.date(2026, 11, 30)) == datetime.date(2026, 12, 7)  # Monday -> a week later
    assert stamp(datetime.date(2026, 12, 7), 3 * 24 + 16.5) == "2026-12-10T16:30:00-08:00"
    pts, cum = load_route()
    secs = sections(pts, cum)
    assert secs[0]["from_mile"] == 0 and secs[-1]["to_mile"] == round(cum[-1], 1)
    assert [s["id"] for s in secs].index("portland") == 3
    assert n_requests() == 450 and n_requests() <= MAX_REQUESTS
    print("self-test passed")


if __name__ == "__main__":
    if "--test" in sys.argv:
        self_test()
    else:
        print(f"wrote {fetch()}")
