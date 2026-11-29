"""Build the dashboard map and its price list.

Writes:
  data/corridor_map.svg   the map shown on the Pages landing page
  data/prices_now.json    the price list shown under the map

Tesla prices come from data/pricing-tesla.json for the given hour.
EVCS, EV Connect, IONNA and Walmart stations come from data/corridor_chargers.json.
Stations the owner named, with their prices, come from data/extra_stations.json.

Run: python3 scripts/make_map.py            (uses the current Pacific hour)
     python3 scripts/make_map.py --hour 9
Self-check: python3 scripts/make_map.py --test
"""
import datetime
import json
import math
import sys
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyse_tesla import price_at  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

W = 420
HEAD, MAP_H, FOOT = 64, 820, 118
TOTAL_H = HEAD + MAP_H + FOOT
PAD_Y = 26
LAT_TOP, LAT_BOT = 47.75, 44.45
LON_LEFT, LON_RIGHT = -123.45, -122.15
COS = math.cos(math.radians(46))
K = (MAP_H - 2 * PAD_Y) / (LAT_TOP - LAT_BOT)   # px per degree of latitude
LON_PX = K * COS                                 # px per degree of longitude
X0 = (W - (LON_RIGHT - LON_LEFT) * LON_PX) / 2   # centre the route horizontally
TOTAL_STATIONS = 5375                            # EV stations in WA and OR per AFDC

CITIES = [  # name, lat, lon, label side
    ("Seattle", 47.606, -122.33, "r"), ("Tacoma", 47.25, -122.44, "r"), ("Olympia", 47.04, -122.90, "l"),
    ("Centralia", 46.72, -122.96, "l"), ("Kelso", 46.15, -122.91, "l"), ("Portland", 45.52, -122.68, "r"),
    ("Salem", 44.94, -123.03, "r"), ("Albany", 44.63, -123.10, "r"), ("Corvallis", 44.56, -123.26, "r"),
]

NETWORK_COLOURS = {  # ring colour per network
    "chargepoint": "#2b6cb0", "evcs": "#7b3fa0", "ev connect": "#0f8b8d",
    "evconnect": "#0f8b8d", "ionna": "#e76f00", "walmart": "#0071ce",
}
DEFAULT_RING = "#666666"


def xy(lat, lon):
    x = X0 + (lon - LON_LEFT) * LON_PX
    y = HEAD + PAD_Y + (LAT_TOP - lat) * K
    return round(x, 1), round(y, 1)


def price_colour(price):
    if price is None:
        return "#9aa0a6"
    if price < 0.25:
        return "#1a9641"
    if price < 0.40:
        return "#a6d96a"
    if price < 0.50:
        return "#fdae61"
    return "#d7191c"


def text_on(colour):
    return "#111111" if colour in ("#a6d96a", "#fdae61", "#9aa0a6") else "#ffffff"


def ring_colour(network):
    net = (network or "").lower()
    for key, col in NETWORK_COLOURS.items():
        if key in net:
            return col
    return DEFAULT_RING


def badge(x, y, price, ring, dashed=False):
    """Round price badge, cents inside. Dashed ring marks an unconfirmed station."""
    fill = price_colour(price)
    cents = "n/a" if price is None else str(round(price * 100))
    dash = ' stroke-dasharray="3 2"' if dashed else ""
    return (f'<circle cx="{x}" cy="{y}" r="11.5" fill="{fill}" stroke="{ring}" stroke-width="2.5"{dash}/>'
            f'<text x="{x}" y="{y + 3.5}" text-anchor="middle" font-size="9.5" font-weight="700" '
            f'fill="{text_on(fill)}">{cents}</text>')


def tesla_rows(hour):
    sites = json.loads((DATA / "pricing-tesla.json").read_text())["sites"]
    rows = []
    for s in sites:
        rows.append({"id": s["id"], "name": s["name"], "host": s["host"], "usd_per_kwh": price_at(s, hour),
                     "lat": s.get("lat"), "lon": s.get("lon")})
    return rows


def other_rows():
    stations = json.loads((DATA / "corridor_chargers.json").read_text())
    groups = {}
    for st in stations["stations"]:
        key = (st["city"], st["network"], round(st["lat"], 3), round(st["lon"], 3))
        g = groups.setdefault(key, {"id": st["id"], "station_ids": [], "city": st["city"], "network": st["network"],
                                    "dc_ports": 0, "lat": st["lat"], "lon": st["lon"], "usd_per_kwh": None})
        g["station_ids"].append(st["id"])
        g["dc_ports"] += st.get("dc_fast_ports") or 0
    return stations["stations_scanned"], list(groups.values())


def build_svg(hour):
    route = json.loads((DATA / "i5_route.json").read_text())["points_lat_lon"]
    extra = json.loads((DATA / "extra_stations.json").read_text())["stations"]
    tesla = tesla_rows(hour)
    scanned, others = other_rows()

    pts = " ".join(f"{x},{y}" for x, y in (xy(la, lo) for la, lo in route))
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {TOTAL_H}" width="100%" '
         f'font-family="-apple-system, system-ui, Helvetica, Arial, sans-serif">']
    o.append(f'<rect width="{W}" height="{TOTAL_H}" fill="#f3f6f9"/>')
    o.append(f'<rect width="{W}" height="{HEAD}" fill="#1f3b57"/>')
    o.append(f'<text x="18" y="28" font-size="17" font-weight="700" fill="#ffffff">I-5 charging, Seattle to Corvallis</text>')
    o.append(f'<text x="18" y="48" font-size="12" fill="#cfe0ef">Prices at {hour:02d}:00 Pacific, cents per kWh</text>')

    o.append(f'<polyline points="{pts}" fill="none" stroke="#c8d9ea" stroke-width="11" '
             f'stroke-linejoin="round" stroke-linecap="round"/>')
    o.append(f'<polyline points="{pts}" fill="none" stroke="#2f5d8a" stroke-width="4" '
             f'stroke-linejoin="round" stroke-linecap="round"/>')

    for name, lat, lon, side in CITIES:
        x, y = xy(lat, lon)
        dx = 10 if side == "r" else -10
        anchor = "start" if side == "r" else "end"
        o.append(f'<circle cx="{x}" cy="{y}" r="3.5" fill="#333"/>')
        o.append(f'<text x="{x + dx}" y="{y + 4}" font-size="11.5" font-weight="600" fill="#333" '
                 f'text-anchor="{anchor}">{name}</text>')

    for st in others:
        x, y = xy(st["lat"], st["lon"])
        o.append(f'<circle cx="{x}" cy="{y}" r="5.5" fill="#ffffff" stroke="{ring_colour(st["network"])}" '
                 f'stroke-width="2.5"/>')

    labelled = set()
    for s in tesla:
        if s["lat"] is None:
            continue
        x, y = xy(s["lat"], s["lon"])
        o.append(badge(x, y, s["usd_per_kwh"], "#ffffff"))
        city = s["name"].split(",")[0].strip()
        if city in labelled:
            continue  # one name per city, so clusters stay readable
        labelled.add(city)
        if x > 270:
            tx, anchor = x - 15, "end"
        else:
            tx, anchor = x + 15, "start"
        o.append(f'<text x="{tx}" y="{y + 3.5}" font-size="10.5" font-weight="600" fill="#222" '
                 f'text-anchor="{anchor}" stroke="#f3f6f9" stroke-width="3" paint-order="stroke">{escape(city)}</text>')

    for st in extra:
        x, y = xy(st["lat"], st["lon"])
        o.append(badge(x, y, st["usd_per_kwh"], ring_colour(st["network"]), st.get("unconfirmed", False)))
        short = st["name"].split(",")[1].split("(")[0].strip() if "," in st["name"] else st["name"]
        tx, anchor = (x - 15, "end") if x > 270 else (x + 15, "start")
        o.append(f'<text x="{tx}" y="{y + 3.5}" font-size="10.5" font-weight="600" fill="#1f3b57" '
                 f'text-anchor="{anchor}" stroke="#f3f6f9" stroke-width="3" paint-order="stroke">{escape(short)}</text>')

    fy = HEAD + MAP_H + 18
    price_items = [("#1a9641", "under 25"), ("#a6d96a", "25 to 39"), ("#fdae61", "40 to 49"),
                   ("#d7191c", "50 and up"), ("#9aa0a6", "no price")]
    for i, (col, label) in enumerate(price_items):
        x = 18 + i * 80
        o.append(f'<circle cx="{x + 6}" cy="{fy}" r="6" fill="{col}"/>')
        o.append(f'<text x="{x + 16}" y="{fy + 4}" font-size="10.5" fill="#333">{label}</text>')
    ny = fy + 26
    net_items = [("ChargePoint", NETWORK_COLOURS["chargepoint"]), ("EVCS", NETWORK_COLOURS["evcs"]),
                 ("EV Connect", NETWORK_COLOURS["ev connect"]), ("IONNA", NETWORK_COLOURS["ionna"]),
                 ("Walmart", NETWORK_COLOURS["walmart"])]
    for i, (label, col) in enumerate(net_items):
        x = 18 + i * 80
        o.append(f'<circle cx="{x + 6}" cy="{ny}" r="5.5" fill="#ffffff" stroke="{col}" stroke-width="2.5"/>')
        o.append(f'<text x="{x + 16}" y="{ny + 4}" font-size="10.5" fill="#333">{label}</text>')
    o.append(f'<text x="18" y="{ny + 30}" font-size="10.5" fill="#555">Tesla badges: band rates from the Tesla app. '
             f'Other networks: no price data.</text>')
    o.append(f'<text x="18" y="{ny + 46}" font-size="10.5" fill="#555">Station list: {scanned:,} of {TOTAL_STATIONS:,} '
             f'downloaded so far (Oregon not yet loaded).</text>')
    o.append("</svg>")
    return "\n".join(o) + "\n"


def build_prices(hour):
    scanned, others = other_rows()
    now = datetime.datetime.now(ZoneInfo("America/Los_Angeles")).isoformat(timespec="minutes")
    return {
        "hour": hour,
        "built": now,
        "tesla": [{"id": t["id"], "name": t["name"], "host": t["host"], "usd_per_kwh": t["usd_per_kwh"]} for t in tesla_rows(hour)],
        "stations_scanned": scanned,
        "stations_total": TOTAL_STATIONS,
        "other": [{"id": o["id"], "station_ids": o["station_ids"], "city": o["city"], "network": o["network"], "dc_ports": o["dc_ports"]} for o in others],
        "owner_named": [{"id": e["id"], "name": e["name"], "usd_per_kwh": e["usd_per_kwh"]}
                        for e in json.loads((DATA / "extra_stations.json").read_text())["stations"]],
    }


def self_test():
    assert xy(LAT_TOP, LON_LEFT)[1] == HEAD + PAD_Y
    assert price_colour(0.20) == "#1a9641" and price_colour(0.45) == "#fdae61" and price_colour(None) == "#9aa0a6"
    svg = build_svg(8)
    assert svg.startswith("<svg") and svg.rstrip().endswith("</svg>")
    assert "Prices at 08:00 Pacific" in svg
    prices = build_prices(8)
    assert prices["hour"] == 8 and len(prices["tesla"]) == 21
    print("self-test passed")


if __name__ == "__main__":
    if "--test" in sys.argv:
        self_test()
        sys.exit(0)
    if "--hour" in sys.argv:
        hour = int(sys.argv[sys.argv.index("--hour") + 1])
    else:
        hour = datetime.datetime.now(ZoneInfo("America/Los_Angeles")).hour
    (DATA / "corridor_map.svg").write_text(build_svg(hour))
    (DATA / "prices_now.json").write_text(json.dumps(build_prices(hour), indent=2) + "\n")
    print(f"wrote map and prices for {hour:02d}:00 Pacific")
