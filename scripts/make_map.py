"""Build the dashboard map and its price list.

Writes:
  data/corridor_map.svg   the map shown on the Pages landing page
  data/prices-now.json    the price list shown under the map

Tesla prices come from data/prices-tesla.json for the given hour.
EVCS, EV Connect, IONNA and Walmart stations come from data/corridor-chargers.json.
Stations the owner named, with their prices, come from data/extra-stations.json.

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

CITIES = [  # name, lat, lon; label side is chosen by label_side()
    ("Seattle", 47.606, -122.33), ("Tacoma", 47.25, -122.44), ("Olympia", 47.04, -122.90),
    ("Centralia", 46.72, -122.96), ("Kelso", 46.15, -122.91), ("Portland", 45.52, -122.68),
    ("Salem", 44.94, -123.03), ("Albany", 44.63, -123.10), ("Corvallis", 44.56, -123.26),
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


BADGE_R, DOT_R, CITY_R, GAP = 12.75, 6.75, 3.5, 1.5   # outer radius incl. stroke; GAP between circles
CITY_ROOM = 10   # free space kept around a city dot, so its name fits beside it


def badge(x, y, price, ring, dashed=False):
    """Round price badge, cents inside. Dashed ring marks an unconfirmed station."""
    fill = price_colour(price)
    cents = "n/a" if price is None else str(round(price * 100))
    dash = ' stroke-dasharray="3 2"' if dashed else ""
    return (f'<circle cx="{x}" cy="{y}" r="11.5" fill="{fill}" stroke="{ring}" stroke-width="2.5"{dash}/>'
            f'<text x="{x}" y="{y + 3.5}" text-anchor="middle" font-size="9.5" font-weight="700" '
            f'fill="{text_on(fill)}">{cents}</text>')


def spread(marks):
    """Move circles apart until none overlaps another. Marks with "fixed" (cities) stay.

    Each mark has x, y, r. Positions change in place. Deterministic, so the map
    does not move between hourly builds.
    """
    for _ in range(400):
        moved = False
        for i, a in enumerate(marks):
            for b in marks[i + 1:]:
                dx, dy = b["x"] - a["x"], b["y"] - a["y"]
                d = math.hypot(dx, dy)
                need = a["r"] + b["r"] + GAP
                if d >= need - 0.01:
                    continue
                if d < 0.01:  # same spot: push along a fixed direction
                    dx, dy, d = 1.0, 0.6, math.hypot(1.0, 0.6)
                push = need - d + 0.02
                ux, uy = dx / d, dy / d
                if a.get("fixed") or b.get("fixed"):
                    m = b if a.get("fixed") else a
                    sign = 1 if m is b else -1
                    m["x"] += sign * ux * push
                    m["y"] += sign * uy * push
                else:
                    a["x"] -= ux * push / 2
                    a["y"] -= uy * push / 2
                    b["x"] += ux * push / 2
                    b["y"] += uy * push / 2
                moved = True
        for m in marks:
            m["x"] = min(max(m["x"], m["r"] + 2), W - m["r"] - 2)
        if not moved:
            break
    for m in marks:
        m["x"], m["y"] = round(m["x"], 1), round(m["y"], 1)
    return marks


def overlaps(marks):
    return [(a.get("tip", ""), b.get("tip", "")) for i, a in enumerate(marks) for b in marks[i + 1:]
            if math.hypot(a["x"] - b["x"], a["y"] - b["y"]) < a["r"] + b["r"] - 0.05]


def label_side(m, text, size, marks, boxes):
    """Pick right, left, above or below for a label: the place whose text box hits the fewest circles and labels."""
    w, h = len(text) * size * 0.6, size
    r = CITY_R if m["kind"] == "city" else m["r"]
    best = None
    for side in ("r", "l", "t", "b", "tr", "tl", "br", "bl"):
        x0 = {"r": m["x"] + r + 3, "l": m["x"] - r - 3 - w}.get(side[-1], m["x"] - w / 2)
        yc = {"t": m["y"] - r - h / 2 - 2, "b": m["y"] + r + h / 2 + 2}.get(side[0], m["y"])
        box = (x0, yc - h / 2, x0 + w, yc + h / 2)
        hits = sum(1 for c in marks if c is not m and box[0] - c["r"] < c["x"] < box[2] + c["r"]
                   and box[1] - c["r"] < c["y"] < box[3] + c["r"])
        hits += sum(1 for b in boxes if box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3])
        hits += 5 * (box[0] < 2 or box[2] > W - 2)  # off the map
        hits += 0.5 * (side != "r" and side != "l")  # prefer beside the circle
        if best is None or hits < best[0]:
            best = (hits, side, box)
    boxes.append(best[2])
    return best[1]


def cents_text(p):
    return "no price" if p is None else f"{round(p * 100)} cents per kWh"


def tesla_rows(hour):
    sites = json.loads((DATA / "prices-tesla.json").read_text())["sites"]
    rows = []
    for s in sites:
        rows.append({"id": s["id"], "name": s["name"], "host": s["host"], "usd_per_kwh": price_at(s, hour),
                     "lat": s.get("lat"), "lon": s.get("lon"), "max_kw": s.get("max_kw"),
                     "min": s.get("min_usd_per_kwh"), "max": s.get("max_usd_per_kwh")})
    return rows


def other_rows():
    stations = json.loads((DATA / "corridor-chargers.json").read_text())
    groups = {}
    for st in stations["stations"]:
        key = (st["city"], st["network"], round(st["lat"], 3), round(st["lon"], 3))
        g = groups.setdefault(key, {"id": st["id"], "station_ids": [], "city": st["city"], "network": st["network"],
                                    "dc_ports": 0, "lat": st["lat"], "lon": st["lon"], "usd_per_kwh": None,
                                    "name": st.get("name", ""), "address": st.get("address", "")})
        g["station_ids"].append(st["id"])
        g["dc_ports"] += st.get("dc_fast_ports") or 0
    return stations["stations_scanned"], list(groups.values())


def build_svg(hour):
    route = json.loads((DATA / "i5-route.json").read_text())["points_lat_lon"]
    extra = json.loads((DATA / "extra-stations.json").read_text())["stations"]
    tesla = tesla_rows(hour)
    scanned, others = other_rows()

    pts = " ".join(f"{x},{y}" for x, y in (xy(la, lo) for la, lo in route))
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {TOTAL_H}" width="100%" '
         f'font-family="-apple-system, system-ui, Helvetica, Arial, sans-serif">']
    o.append(f'<rect width="{W}" height="{TOTAL_H}" fill="#f3f6f9"/>')
    o.append(f'<rect width="{W}" height="{HEAD}" fill="#1f3b57"/>')
    o.append(f'<text x="18" y="28" font-size="17" font-weight="700" fill="#ffffff">I-5 charging, Seattle to Corvallis</text>')
    o.append(f'<text x="18" y="48" font-size="12" fill="#cfe0ef">Prices at {hour % 12 or 12} {'am' if hour < 12 else 'pm'} Pacific, cents per kWh</text>')

    o.append(f'<polyline points="{pts}" fill="none" stroke="#c8d9ea" stroke-width="11" '
             f'stroke-linejoin="round" stroke-linecap="round"/>')
    o.append(f'<polyline points="{pts}" fill="none" stroke="#2f5d8a" stroke-width="4" '
             f'stroke-linejoin="round" stroke-linecap="round"/>')

    marks = []
    for name, lat, lon in CITIES:
        x, y = xy(lat, lon)
        marks.append({"kind": "city", "x": x, "y": y, "r": CITY_ROOM, "fixed": True, "name": name})
    for st in others:
        x, y = xy(st["lat"], st["lon"])
        tip = f'{st["name"] or st["city"]} ({st["network"]})\n{st["address"]}, {st["city"]}\n{st["dc_ports"]} DC fast ports. No price data.'
        marks.append({"kind": "other", "x": x, "y": y, "x0": x, "y0": y, "r": DOT_R, "id": st["id"],
                      "ring": ring_colour(st["network"]), "tip": tip})
    labelled = {c[0] for c in CITIES}  # the city dot already names these
    for s in tesla:
        if s["lat"] is None:
            continue
        x, y = xy(s["lat"], s["lon"])
        city = s["name"].split(",")[0].strip()
        rng = f'\nToday {round(s["min"] * 100)} to {round(s["max"] * 100)} cents' if s["min"] is not None else ""
        kw = f', up to {s["max_kw"]} kW' if s["max_kw"] else ""
        tip = f'Tesla {s["name"]}\n{s["host"]}{kw}\nNow {cents_text(s["usd_per_kwh"])}{rng}'
        marks.append({"kind": "tesla", "x": x, "y": y, "x0": x, "y0": y, "r": BADGE_R, "id": s["id"],
                      "price": s["usd_per_kwh"], "label": None if city in labelled else city, "tip": tip})
        labelled.add(city)  # one name per city, so clusters stay readable
    for st in extra:
        x, y = xy(st["lat"], st["lon"])
        short = st["name"].split(",")[1].split("(")[0].strip() if "," in st["name"] else st["name"]
        kw = f', up to {st["max_kw"]} kW' if st.get("max_kw") else ""
        note = f'\n{st["max_kw_note"]}' if st.get("max_kw_note") else ""
        tip = f'{st["name"]} ({st["network"]}{kw})\nYour price: {cents_text(st["usd_per_kwh"])}{note}'
        marks.append({"kind": "extra", "x": x, "y": y, "x0": x, "y0": y, "r": BADGE_R, "id": st["id"],
                      "price": st["usd_per_kwh"], "ring": ring_colour(st["network"]),
                      "dashed": st.get("unconfirmed", False), "label": short, "owner": True, "tip": tip})
    spread(marks)
    assert not overlaps(marks), overlaps(marks)

    for m in marks:  # thin line from a moved circle back to its true location
        if m["kind"] != "city" and math.hypot(m["x"] - m["x0"], m["y"] - m["y0"]) > 2:
            o.append(f'<line x1="{m["x0"]}" y1="{m["y0"]}" x2="{m["x"]}" y2="{m["y"]}" stroke="#555" '
                     f'stroke-width="1" opacity=".6"/><circle cx="{m["x0"]}" cy="{m["y0"]}" r="1.6" fill="#555"/>')
    boxes = []
    for m in marks:
        if m["kind"] == "city":
            m["side"] = label_side(m, m["name"], 11.5, marks, boxes)
        elif m.get("label"):
            m["side"] = label_side(m, m["label"], 10.5, marks, boxes)
    for m in marks:
        x, y = m["x"], m["y"]
        if m["kind"] == "city":
            o.append(f'<circle cx="{x}" cy="{y}" r="{CITY_R}" fill="#333"/>')
            continue
        o.append(f'<g class="mark" data-id="{escape(m["id"])}"><title>{escape(m["tip"])}</title>')
        if m["kind"] == "other":
            o.append(f'<circle cx="{x}" cy="{y}" r="5.5" fill="#ffffff" stroke="{m["ring"]}" stroke-width="2.5"/>')
        else:
            o.append(badge(x, y, m["price"], m.get("ring", "#ffffff"), m.get("dashed", False)))
        o.append('</g>')
    for m in marks:  # labels last, so no circle covers one
        text = m["name"] if m["kind"] == "city" else m.get("label")
        if not text:
            continue
        size, gap = (11.5, 3) if m["kind"] == "city" else (10.5, 3)
        side, x, y = m["side"], m["x"], m["y"]
        r = CITY_R if m["kind"] == "city" else m["r"]
        tx, anchor = {"r": (x + r + gap, "start"), "l": (x - r - gap, "end")}.get(side[-1], (x, "middle"))
        ty = {"t": y - r - size / 2 - 2, "b": y + r + size / 2 + 2}.get(side[0], y)
        fill = "#1f3b57" if m.get("owner") else "#333" if m["kind"] == "city" else "#222"
        o.append(f'<text x="{round(tx, 1)}" y="{round(ty + size * 0.35, 1)}" font-size="{size}" font-weight="600" '
                 f'fill="{fill}" text-anchor="{anchor}" stroke="#f3f6f9" stroke-width="3" paint-order="stroke" '
                 f'pointer-events="none">{escape(text)}</text>')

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
                        for e in json.loads((DATA / "extra-stations.json").read_text())["stations"]],
    }


def self_test():
    assert xy(LAT_TOP, LON_LEFT)[1] == HEAD + PAD_Y
    assert price_colour(0.20) == "#1a9641" and price_colour(0.45) == "#fdae61" and price_colour(None) == "#9aa0a6"
    pair = spread([{"x": 10, "y": 10, "r": 5}, {"x": 10, "y": 10, "r": 5}, {"x": 12, "y": 10, "r": 3, "fixed": True}])
    assert not overlaps(pair) and pair[2]["x"] == 12
    svg = build_svg(8)
    assert "<title>" in svg
    assert svg.startswith("<svg") and svg.rstrip().endswith("</svg>")
    assert "Prices at 8 am Pacific" in svg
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
    (DATA / "prices-now.json").write_text(json.dumps(build_prices(hour), indent=2) + "\n")
    print(f"wrote map and prices for {hour:02d}:00 Pacific")
