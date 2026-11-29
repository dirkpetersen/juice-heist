"""Filter downloaded AFDC pages to EVCS, EV Connect, IONNA and Walmart stations near the I-5 corridor.

Input: temp/afdc/*.json (from scripts/fetch_afdc.py)
Output: data/corridor-chargers.json
Run: python3 scripts/filter_corridor.py
Self-check: python3 scripts/filter_corridor.py --test
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "temp" / "afdc"
OUT = ROOT / "data" / "corridor-chargers.json"

# Route line from data/i5-route.json (OSRM driving route, Seattle to Corvallis)
ROUTE = json.loads((ROOT / "data" / "i5-route.json").read_text())["points_lat_lon"]
I5 = [tuple(p) for p in ROUTE]
MAX_MILES = 1.0
MI_PER_DEG_LAT = 69.0
MI_PER_DEG_LON = 69.0 * 0.6947  # cos(46 deg), the middle of the route
NETWORKS = ("evcs", "walmart", "ev connect", "evconnect", "ionna")  # Tesla comes from data/pricing-tesla.json


def _to_miles(lat, lon):
    return lat * MI_PER_DEG_LAT, lon * MI_PER_DEG_LON


def _dist_to_segment_miles(p, a, b):
    (py, px), (ay, ax), (by, bx) = _to_miles(*p), _to_miles(*a), _to_miles(*b)
    dx, dy = bx - ax, by - ay
    t = 0 if dx == dy == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return ((ax + t * dx - px) ** 2 + (ay + t * dy - py) ** 2) ** 0.5


def in_corridor(s):
    lat, lon = s.get("latitude"), s.get("longitude")
    if lat is None or lon is None:
        return False
    p = (lat, lon)
    if not (I5_BOX[0] <= lat <= I5_BOX[1] and I5_BOX[2] <= lon <= I5_BOX[3]):
        return False  # quick reject outside the route's bounding box
    return any(_dist_to_segment_miles(p, I5[i], I5[i + 1]) <= MAX_MILES for i in range(len(I5) - 1))


# bounding box of the route, with a small margin (lat_min, lat_max, lon_min, lon_max)
I5_BOX = (min(p[0] for p in I5) - 0.02, max(p[0] for p in I5) + 0.02,
          min(p[1] for p in I5) - 0.02, max(p[1] for p in I5) + 0.02)


def wanted(s):
    net = (s.get("ev_network") or "").lower()
    return any(n in net for n in NETWORKS) and (s.get("ev_dc_fast_num") or 0) > 0


def keep(s):
    return wanted(s) and in_corridor(s)


def summarise(s):
    return {
        "id": f"afdc_{s['id']}",  # one id space with pricing-tesla and extra_stations, so files can link
        "afdc_id": s.get("id"),
        "name": s.get("station_name"),
        "network": s.get("ev_network"),
        "address": s.get("street_address"),
        "city": s.get("city"),
        "state": s.get("state"),
        "zip": s.get("zip"),
        "lat": s.get("latitude"),
        "lon": s.get("longitude"),
        "dc_fast_ports": s.get("ev_dc_fast_num"),
        "level2_ports": s.get("ev_level2_evse_num"),
        "connectors": s.get("ev_connector_types"),
        "access": s.get("access_code"),
        "status": s.get("status_code"),
    }


def self_test():
    # test points use route vertices so they sit on the line
    on = I5[len(I5) // 2]
    a = {"ev_network": "EVCS", "latitude": on[0], "longitude": on[1], "ev_dc_fast_num": 2}
    b = {"ev_network": "Tesla", "latitude": on[0], "longitude": on[1], "ev_dc_fast_num": 2}
    c = {"ev_network": "EVCS", "latitude": 40.0, "longitude": -122.7, "ev_dc_fast_num": 2}
    d = {"ev_network": "EVCS", "latitude": on[0], "longitude": on[1], "ev_dc_fast_num": 0}
    e = {"ev_network": "EVCS", "latitude": 47.6, "longitude": -122.1, "ev_dc_fast_num": 2}  # Bellevue, far from I-5
    near = {"ev_network": "EVCS", "latitude": on[0], "longitude": on[1] + 0.01, "ev_dc_fast_num": 2}  # about 0.5 mi east
    far = {"ev_network": "EVCS", "latitude": on[0], "longitude": on[1] + 0.05, "ev_dc_fast_num": 2}  # about 2.4 mi east
    cp = {"ev_network": "ChargePoint Network", "latitude": on[0], "longitude": on[1], "ev_dc_fast_num": 2}
    assert not keep(cp)  # network not wanted
    assert keep(a) and not keep(b) and not keep(c) and not keep(d) and not keep(e)
    assert keep(near) and not keep(far)
    wm = {"ev_network": "Walmart", "latitude": on[0], "longitude": on[1], "ev_dc_fast_num": 2}
    evc = {"ev_network": "EV Connect", "latitude": on[0], "longitude": on[1], "ev_dc_fast_num": 2}
    ion = {"ev_network": "IONNA Rechargery", "latitude": on[0], "longitude": on[1], "ev_dc_fast_num": 4}
    assert keep(wm) and keep(evc) and keep(ion)
    print("self-test passed")


def main():
    stations = {}
    for f in sorted(RAW.glob("*.json")):
        for s in json.loads(f.read_text()).get("fuel_stations", []):
            stations[s["id"]] = s  # de-duplicate across pages
    hits = [summarise(s) for s in stations.values() if keep(s)]
    hits.sort(key=lambda h: (h["city"] or "", h["name"] or ""))
    OUT.write_text(json.dumps({"stations_scanned": len(stations), "count": len(hits), "stations": hits}, indent=2) + "\n")
    print(f"scanned {len(stations)} stations, kept {len(hits)} -> {OUT}")


if __name__ == "__main__":
    if "--test" in sys.argv:
        self_test()
    else:
        main()
