"""Charging cost plans for a weekly Seattle to Corvallis round trip (charging only, no lodging).

One search covers the whole round trip: Seattle -> chargers south -> Corvallis -> chargers north -> Seattle.
It tracks the clock, so Tesla time-of-day prices and Portland rush hour both count:
  - in the Portland zone (route miles 158 to 191) the car drives at rush speed in the rush windows,
  - charging takes time (kWh / charge rate),
  - at a charger up to 40 miles before Portland the car may wait for the rush to end.
The search minimises money plus planner weights for rush delay and waiting (weights are not costs).
Home charging is free (solar); the car leaves home at 100 %.
EVCS plan: the monthly fee buys the 200 kWh, so plan kWh cost nothing extra in the search.

Run: python3 scripts/commute_plan.py
Self-check: python3 scripts/commute_plan.py --test
"""
import functools
import heapq
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyse_tesla import price_at  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = DATA / "commute_plans.json"
VEHICLES = json.loads((DATA / "vehicles.json").read_text())["vehicles"]
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

A = {
    "speed_mph": 64,
    "portland_zone_miles": [158.0, 191.0],      # Vancouver I-205 split to Wilsonville, route miles from Seattle
    "rush_windows_h": [[6.5, 9.5], [15.0, 18.5]],  # weekday, both directions, ASSUMED (no traffic data used)
    "rush_mph": 25,                             # ASSUMED average speed in the zone during rush
    "value_of_time_usd_h": 20.0,                # planner weight only: 1 h of commute time (driving, charging, waiting)
    "traffic_extra_usd_h": 10.0,                # planner weight only: extra for 1 h of rush-hour delay
    "wait_window_miles": 40,
    "stop_weight_usd": 1.0,                     # planner weight only: avoids tiny extra stops
    "min_stop_kwh": 3.0,
    "min_miles_between_stops": 20,              # no two charging stops on one leg closer than this
    "stop_overhead_h": 10 / 60,                 # exit, park, plug in, start, return to I-5
    "max_detour_miles": 2.5,
    "reserve_frac": 0.10,                       # keep 10 % at every point
    "return_depart_h": 3 * 24 + 14.0,           # Thu 14:00 from Corvallis (hours from Mon 00:00)
    "latest_arrival_h": 3 * 24 + 22.0,          # Thu 22:00 in Seattle
    "membership_usd_month": 12.99,
    "evcs_prepaid_usd_kwh": 0.30,               # $60 / 200 kWh, shown per kWh
    "evcs_standard_usd_kwh": 0.59,
    "evcs_subscription_usd_month": 60.0,
    "evcs_allowance_kwh_month": 200.0,
    "tesla_nonmember_factor": 1.37,             # owner: non-members pay 37 % more than members
    "evcs_assumed_max_kw": 150,                 # ASSUMED, Cowlitz Crossing power not known
    "allow_chargepoint": True,                  # False: on the road only Tesla and EVCS
    "assume_shared_stalls": True,               # plan with the shared power (Lake Oswego 62 kW, not 125 kW)
    "stay_charger": "albany_tesla",             # T_MON Tue and Wed: "albany_tesla" or "corvallis_chargepoint"
    "trips_per_month": round(52 / 12, 2),       # one round trip per week
    "albany_stop": "albany_winco",
    "stay_local_miles_day": 20,                 # T_MON: Tue and Wed, plus Corvallis to Albany and back
}


def haversine_mi(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(d))


def load_route():
    pts = json.loads((DATA / "i5_route.json").read_text())["points_lat_lon"]
    cum = [0.0]
    for p, q in zip(pts, pts[1:]):
        cum.append(cum[-1] + haversine_mi(p, q))
    return pts, cum


def locate(pts, cum, lat, lon):
    """Route mile of the nearest route point, and the distance off the route."""
    i = min(range(len(pts)), key=lambda k: haversine_mi((lat, lon), pts[k]))
    return cum[i], haversine_mi((lat, lon), pts[i])


def car_cfg(car):
    """Usable kWh, kWh per mile by leg ("out" = southbound, "in" = northbound), charge curve [[soc %, kW], ...]."""
    c = VEHICLES["tesla" if car == "T" else "lightning"]
    effs = {"out": 1.0 / c["miles_per_kwh_southbound"], "in": 1.0 / c["miles_per_kwh_northbound"]}
    return c["usable_kwh"], effs, c["charge_curve_kw"]


@functools.lru_cache(maxsize=None)
def _charge_table(curve, B, station_kw):
    """Hours to charge from 0 to each 0.1 kWh step: car curve by state of charge, capped by station power."""
    out, h = [0.0], 0.0
    for k in range(int(B * 10)):
        pct = (k + 0.5) / (B * 10) * 100
        for (p0, k0), (p1, k1) in zip(curve, curve[1:]):
            if pct <= p1:
                kw = k0 + (k1 - k0) * (pct - p0) / (p1 - p0)
                break
        h += 0.1 / min(kw, station_kw)
        out.append(h)
    return out


def charge_hours(curve, B, soc_kwh, kwh, station_kw):
    """Hours to add kwh starting at soc_kwh. shortcut: station power is its rating (V2 or shared stalls give less)."""
    t = _charge_table(tuple(map(tuple, curve)), B, station_kw)
    at = lambda x: t[min(len(t) - 1, max(0, round(x * 10)))]
    return at(soc_kwh + kwh) - at(soc_kwh)


def clock(t):
    m = int(round(t * 60))
    return f"{(m // 60) % 24:02d}:{m % 60:02d}"


def when(t):
    return f"{DAYS[int(round(t * 60)) // 1440 % 7]} {clock(t)}"


def rush_end(t):
    h = t % 24
    for lo, hi in A["rush_windows_h"]:
        if lo <= h < hi:
            return t + (hi - h)
    return None


def travel(a, b, t):
    """Drive from route mile a to b, starting at hour t. Returns (t_end, rush_delay_h, zone_times or None)."""
    S, (Z0, Z1) = A["speed_mph"], A["portland_zone_miles"]
    lo, hi = min(a, b), max(a, b)
    inzone = max(0.0, min(hi, Z1) - max(lo, Z0))
    pre = max(0.0, min(b, Z0) - a) if a < b else max(0.0, a - max(b, Z1))
    t += pre / S
    delay, zone = 0.0, None
    if inzone > 0:
        t_in = t
        n = math.ceil(inzone)
        step = inzone / n
        for _ in range(n):
            sp = A["rush_mph"] if rush_end(t) is not None else S
            t += step / sp
            delay += step / sp - step / S
        zone = (t_in, t, delay)
    t += (hi - lo - inzone - pre) / S
    return t, delay, zone


def chargers(car, evcs, member, pts, cum):
    out = []
    tag, mult = ("Tesla", 1.0) if car == "T" else (("Tesla membership", 1.0) if member
                                                   else ("Tesla, non-member", A["tesla_nonmember_factor"]))
    for s in json.loads((DATA / "pricing-tesla.json").read_text())["sites"]:
        if "lat" not in s:
            continue
        m, off = locate(pts, cum, s["lat"], s["lon"])
        out.append({"id": s["id"], "name": f"{s['name']} ({tag})", "mile": m, "off": off, "kw": s.get("max_kw") or 150,
                    "kind": "tesla", "site": s, "mult": mult})
    for s in json.loads((DATA / "extra_stations.json").read_text())["stations"]:
        m, off = locate(pts, cum, s["lat"], s["lon"])
        kw = s.get("max_kw_shared") if A["assume_shared_stalls"] and s.get("max_kw_shared") else s.get("max_kw")
        node = {"id": s["id"], "name": s["name"], "mile": m, "off": off, "kw": kw or A["evcs_assumed_max_kw"],
                "kind": "flat", "usd": s["usd_per_kwh"], "fee": s.get("session_fee_usd", 0.0)}
        if s["network"] != "EVCS" and not A["allow_chargepoint"]:
            continue
        if s["network"] == "EVCS":
            node.update(name="Cowlitz Crossing EVCS, Ridgefield (EVCS plan)", kind="evcs") if evcs else \
                node.update(name="Cowlitz Crossing EVCS, Ridgefield (pay as you go)", usd=A["evcs_standard_usd_kwh"])
        out.append(node)
    return [c for c in out if c["off"] <= A["max_detour_miles"]]


def price(node, t):
    """(real marginal $/kWh, shown $/kWh, session fee)."""
    if node["kind"] == "tesla":
        p = price_at(node["site"], int(t) % 24) * node["mult"]
        return p, p, 0.0
    if node["kind"] == "evcs":
        return 0.0, A["evcs_prepaid_usd_kwh"], 0.0
    return node["usd"], node["usd"], node["fee"]


def search(car, depart_t, evcs, member, stay, pts, cum, C, cap=None, vot=None):
    vot = A["value_of_time_usd_h"] if vot is None else vot
    traffic_w = A["traffic_extra_usd_h"] if vot else 0.0  # money_only (vot 0): no planner weights at all
    stop_w = A["stop_weight_usd"] if vot else 0.0
    B, effs, curve = car_cfg(car)
    R = A["reserve_frac"] * B
    S = A["speed_mph"]
    if cap is None:
        cap = A["evcs_allowance_kwh_month"] / A["trips_per_month"]
    cap = cap if evcs else 0.0
    ch = chargers(car, evcs, member, pts, cum)
    seq = [{"kind": "start", "mile": 0.0, "leg": "out"}]
    seq += [dict(c, mile=min(c["mile"], C), leg="out") for c in sorted(ch, key=lambda c: c["mile"])]
    seq.append({"kind": "corvallis", "mile": C, "leg": "out"})
    seq += [dict(c, mile=min(c["mile"], C), leg="in") for c in sorted(ch, key=lambda c: -c["mile"])]
    seq.append({"kind": "home", "mile": 0.0, "leg": "in"})
    corv = next(k for k, n in enumerate(seq) if n["kind"] == "corvallis")
    e = [0.0]  # energy from the start to each point, along the sequence
    for p, q in zip(seq, seq[1:]):
        e.append(e[-1] + abs(p["mile"] - q["mile"]) * effs[q["leg"]])

    stay_entries = []
    if stay:
        alb = next(s for s in json.loads((DATA / "pricing-tesla.json").read_text())["sites"] if s["id"] == A["albany_stop"])
        d_alb = C - locate(pts, cum, alb["lat"], alb["lon"])[0]
        kwh = (A["stay_local_miles_day"] + 2 * d_alb) * effs["in"]
        if A["stay_charger"] == "corvallis_chargepoint":  # First Alt ChargePoint, 62 kW, during the work day
            fa = next(s for s in json.loads((DATA / "extra_stations.json").read_text())["stations"]
                      if s["id"] == "first_alternative_corvallis_chargepoint")
            cid, where, hour, p, fee = fa["id"], f"{fa['name']}, daytime", 12.0, fa["usd_per_kwh"], fa.get("session_fee_usd", 0.0)
        else:
            cid, where, hour, p, fee = alb["id"], f"{alb['name']} (Tesla), evening", 18.5, price_at(alb, 18), 0.0
        for day in (1, 2):  # Tue, Wed
            stay_entries.append({"type": "stay", "leg": "in", "charger_id": cid, "where": where, "t": day * 24 + hour, "kwh": kwh,
                                 "shown": p, "cost": kwh * p + fee, "real": kwh * p + fee, "tesla": False})

    heap = [(0.0, 0, 0, B, 0.0, depart_t, ())]
    seen = set()
    cnt = 0
    while heap:
        obj, _, i, soc, used, t, log = heapq.heappop(heap)
        key = (i, round(soc), round(used / 2), round(t * 4))
        if key in seen:
            continue
        seen.add(key)
        node = seq[i]
        if node["kind"] == "home":
            return {"log": log, "soc_end": soc, "t_end": t, "B": B, "effs": effs, "t0": depart_t}
        opts = []  # (soc, used, t, extra objective, log entries)
        if node["kind"] == "start":
            opts.append((soc, used, t, 0.0, ()))
        elif node["kind"] == "corvallis":
            ent = [{"type": "arrive", "leg": "out", "t": t}]
            s2 = soc
            if car == "L":
                ent.append({"type": "charge", "leg": "out", "charger_id": None,  # campground outlet, not a listed charger
                            "where": "Corvallis campground (free top-up to 100 %)",
                            "t": t, "kwh": B - soc, "shown": 0.0, "cost": 0.0, "real": 0.0, "tesla": False})
                s2 = B
            ent += stay_entries
            opts.append((s2, used, max(t, A["return_depart_h"]), sum(x["real"] for x in stay_entries), tuple(ent)))
        else:
            opts.append((soc, used, t, 0.0, ()))
            eff = effs[node["leg"]]
            soc_arr = soc - node["off"] * eff
            room = B - soc_arr
            prev = [x["mile"] for x in log if x["type"] == "charge" and x["leg"] == node["leg"] and "mile" in x]
            too_close = bool(prev) and abs(prev[-1] - node["mile"]) < A["min_miles_between_stops"]
            last = corv if (car == "L" and node["leg"] == "out") else len(seq) - 1
            cands = {room} | {f * B - soc_arr for f in (0.5, 0.6, 0.7, 0.8, 0.9) if f * B > soc_arr}
            for j in range(i + 1, last + 1):
                need = e[j] - e[i] + R + node["off"] * eff - soc_arr
                if 0 < need < room:
                    cands.add(need)
            if node["kind"] == "evcs" and cap - used > 0:
                cands.add(cap - used)  # use up the plan kWh; more than that is billed at the standard rate
            # round up, so a "just enough" amount still reaches its target above the reserve
            for amt in sorted({min(math.ceil(c * 10) / 10, room) for c in cands}):
                if amt < A["min_stop_kwh"] or soc_arr < 0 or too_close:
                    continue
                t1 = t + node["off"] / S
                real, shown, fee = price(node, t1)
                ch_h = charge_hours(curve, B, soc_arr, amt, node["kw"])
                t3 = t1 + ch_h + A["stop_overhead_h"] + node["off"] / S
                s2 = soc_arr + amt - node["off"] * eff
                within = min(amt, max(0.0, cap - used)) if node["kind"] == "evcs" else 0.0
                over = amt - within if node["kind"] == "evcs" else 0.0
                u2 = used + within
                cost = amt * shown + fee
                if node["kind"] == "evcs":  # plan kWh at the $0.30 share, the rest at the standard rate
                    real = over * A["evcs_standard_usd_kwh"] / amt
                    cost = within * A["evcs_prepaid_usd_kwh"] + over * A["evcs_standard_usd_kwh"]
                    shown = cost / amt
                ent = {"type": "charge", "leg": node["leg"], "charger_id": node["id"], "where": node["name"], "t": t1, "kwh": amt,
                       "shown": shown, "cost": cost, "real": amt * real + fee, "mile": node["mile"],
                       "evcs": node["kind"] == "evcs", "evcs_kwh": within,
                       "detour_kwh": 2 * node["off"] * eff, "leave": t3, "charge_min": ch_h * 60,
                       "soc_after_pct": (soc_arr + amt) / B * 100}
                opts.append((s2, u2, t3, ent["real"] + stop_w, (ent,)))
                Z0, Z1 = A["portland_zone_miles"]
                d = Z0 - node["mile"] if node["leg"] == "out" else node["mile"] - Z1
                if -(Z1 - Z0) < d <= A["wait_window_miles"]:  # before Portland or inside the zone
                    t_zone = t3 + max(d, 0.0) / S
                    end = rush_end(t_zone)
                    if end is not None:
                        w = end - t_zone
                        opts.append((s2, u2, t3 + w, ent["real"] + stop_w,
                                     (dict(ent, wait_h=w, leave=t3 + w),)))
        nxt = seq[i + 1]
        for s2, u2, t2, add, ent in opts:
            t_new, delay, zone = travel(node["mile"], nxt["mile"], t2)
            s3 = s2 - abs(node["mile"] - nxt["mile"]) * effs[nxt["leg"]]
            if s3 < R - 1e-6 or (nxt["leg"] == "in" and t_new > A["latest_arrival_h"]):
                continue
            z = ({"type": "zone", "leg": nxt["leg"], "t_in": zone[0], "t_out": zone[1], "delay": zone[2]},) if zone else ()
            cnt += 1
            spent = t_new - (t2 if node["kind"] == "corvallis" else t)  # time on the road, at chargers, waiting
            heapq.heappush(heap, (obj + add + spent * vot + delay * traffic_w, cnt, i + 1, s3, u2, t_new,
                                  log + ent + z))
    raise RuntimeError("no feasible plan")


def leg_notes(log, leg):
    notes = []
    for x in log:
        if x.get("leg") != leg:
            continue
        if x["type"] in ("charge", "stay"):
            s = f"{when(x['t'])} {x['where']}: {x['kwh']:.1f} kWh"
            s += " free" if x["shown"] == 0 else f" at ${x['shown']:.2f} = ${x['cost']:.2f}"
            if x.get("charge_min"):
                s += f", {round(x['charge_min'])} min to {round(x['soc_after_pct'])} %"
            if x.get("wait_h"):
                s += f", wait {round(x['wait_h'] * 60)} min for the rush to end"
            notes.append(s)
        elif x["type"] == "arrive":
            notes.append(f"Arrive Corvallis {when(x['t'])}")
    zones = [x for x in log if x["type"] == "zone" and x["leg"] == leg]
    if zones:
        d = sum(z["delay"] for z in zones)
        txt = f"Portland {when(zones[0]['t_in'])} to {clock(zones[-1]['t_out'])}"
        txt += f", rush hour, about {round(d * 60)} min extra" if d > 1 / 60 else ", no rush"
        notes.append(txt)
    return notes


def plan(code, label, car, depart_t, pts, cum, C, evcs=False, member=True, stay=False, cap=None, vot=None):
    r = search(car, depart_t, evcs, member, stay, pts, cum, C, cap, vot)
    log, B, effs = r["log"], r["B"], r["effs"]
    stops = [x for x in log if x["type"] in ("charge", "stay")]
    out_usd = sum(x["cost"] for x in stops if x["leg"] == "out")
    in_usd = sum(x["cost"] for x in stops if x["leg"] == "in")
    stay_kwh = sum(x["kwh"] for x in stops if x["type"] == "stay")
    detour = sum(x.get("detour_kwh", 0.0) for x in stops)
    consumed = C * (effs["out"] + effs["in"]) + stay_kwh + detour
    paid = sum(x["kwh"] for x in stops)
    assert abs(B + paid - consumed - r["soc_end"]) < 1.0, "energy ledger does not balance"
    evcs_kwh = sum(x.get("evcs_kwh", 0.0) for x in stops)  # plan kWh only; extra kWh are in the cost at $0.59
    fixed = (A["membership_usd_month"] if (car == "L" and member) else 0.0) \
        + (A["evcs_subscription_usd_month"] if evcs else 0.0)
    per_trip = out_usd + in_usd
    monthly = (per_trip - evcs_kwh * A["evcs_prepaid_usd_kwh"]) * A["trips_per_month"] + fixed
    return {
        "plan": code, "label": label, "car": "Tesla Model S" if car == "T" else "Lightning",
        "trip_kwh": round(consumed, 1),
        "outbound_usd": round(out_usd, 2), "outbound_notes": leg_notes(log, "out"),
        "inbound_usd": round(in_usd, 2),
        "inbound_notes": leg_notes(log, "in") + [f"Arrive Seattle {when(r['t_end'])}, home charge free (solar)"],
        "trip_charging_usd": round(per_trip, 2),
        "evcs_kwh_trip": round(evcs_kwh, 1),
        "evcs_kwh_month": round(evcs_kwh * A["trips_per_month"], 1),
        "fixed_monthly_usd": round(fixed, 2),
        "monthly_total_usd": round(monthly, 2),
        "seattle_arrival": when(r["t_end"]),
        "outbound_hours": round(next(x["t"] for x in log if x["type"] == "arrive") - r["t0"], 2),
        "inbound_hours": round(r["t_end"] - A["return_depart_h"], 2),
        "charge_minutes": round(sum(x.get("charge_min", 0.0) for x in stops)),
        "stops": [{"leg": "southbound" if x["leg"] == "out" else "northbound", "type": x["type"],
                   "charger_id": x["charger_id"],
                   "where": x["where"], "arrive": when(x["t"]), "kwh": round(x["kwh"], 1),
                   "usd_per_kwh": round(x["shown"], 3), "cost_usd": round(x["cost"], 2),
                   "evcs_plan_kwh": round(x.get("evcs_kwh", 0.0), 1),
                   "charge_minutes": round(x.get("charge_min", 0.0)),
                   "battery_after_pct": round(x["soc_after_pct"]) if "soc_after_pct" in x else None,
                   "wait_minutes": round(x.get("wait_h", 0.0) * 60)} for x in stops],
        "portland": [{"leg": "southbound" if z["leg"] == "out" else "northbound", "enter": when(z["t_in"]),
                      "exit": when(z["t_out"]), "rush_delay_minutes": round(z["delay"] * 60)}
                     for z in log if z["type"] == "zone"],
    }


def run():
    pts, cum = load_route()
    C = cum[-1]
    mon, tue = 18.0, 24 + 4.0
    plans = [
        plan("T_TUE", "Tesla, leave Tue 04:00", "T", tue, pts, cum, C),
        plan("T_TUE_EVCS", "Tesla + EVCS plan, leave Tue 04:00", "T", tue, pts, cum, C, evcs=True),
        plan("T_MON", "Tesla, leave Mon 18:00, Albany Tue and Wed", "T", mon, pts, cum, C, stay=True),
        plan("T_MON_EVCS", "Tesla + EVCS plan, leave Mon 18:00, Albany Tue and Wed", "T", mon, pts, cum, C,
             evcs=True, stay=True),
        # Lightning: member=True pays the Tesla membership, otherwise Tesla non-member rates apply
        plan("L_MON_EVCS", "Lightning + EVCS plan, leave Mon 18:00", "L", mon, pts, cum, C, evcs=True),
        plan("L_MON", "Lightning, no EVCS plan, leave Mon 18:00", "L", mon, pts, cum, C),
    ]
    plans.sort(key=lambda p: p["monthly_total_usd"])
    return {"route_miles": round(C, 1), "assumptions": A, "plans": plans,
            "mixed_month": mixed_month(pts, cum, C),
            "mixed_month_truck_twice": mixed_month(pts, cum, C, truck_trips=2),
            "mixed_month_cheapest": mixed_month(pts, cum, C, vot=0.0),  # money only, time not valued
            "mixed_month_truck_twice_cheapest": mixed_month(pts, cum, C, truck_trips=2, vot=0.0),
            "mixed_month_lake_oswego_125kw": with_setting("assume_shared_stalls", False, pts, cum, C),
            "mixed_month_tesla_evcs_only": with_setting("allow_chargepoint", False, pts, cum, C),
            "mixed_month_truck_twice_tesla_evcs_only": with_setting("allow_chargepoint", False, pts, cum, C,
                                                                    truck_trips=2)}


def with_setting(key, value, pts, cum, C, **kw):
    """The monthly mix with one assumption changed, e.g. no ChargePoint stations."""
    old, A[key] = A[key], value
    try:
        return mixed_month(pts, cum, C, **kw)
    finally:
        A[key] = old


def mixed_month(pts, cum, C, truck_trips=1, vot=None):
    """Monthly mix: Tesla Mon 18:00 most weeks, Tesla Tue 04:00 once, Lightning Mon 18:00 once.
    One EVCS account: each Tesla trip may use an even share of the 200 kWh; the Lightning trips share what is left."""
    n = A["trips_per_month"]
    mix = [("T_MON", "Tesla, leave Mon 18:00, Albany Tue and Wed", "T", 18.0, True, n - 1 - truck_trips),
           ("T_TUE", "Tesla, leave Tue 04:00", "T", 28.0, False, 1),
           ("L_MON", "Lightning, leave Mon 18:00", "L", 18.0, False, truck_trips)]
    share = A["evcs_allowance_kwh_month"] / n
    rows = []
    for evcs in (False, True):
        for member in (False, True):
            trips, energy, used, hours = [], 0.0, 0.0, 0.0
            for code, label, car, dep, stay, k in mix:  # Lightning last, so it gets the rest of the allowance
                cap = share if car == "T" else max(0.0, A["evcs_allowance_kwh_month"] - used) / k
                p = plan(code, label, car, dep, pts, cum, C, evcs=evcs, stay=stay, cap=cap,
                         member=member, vot=vot)
                p["trips_per_month"] = round(k, 2)
                trips.append(p)
                energy += k * (p["trip_charging_usd"] - p["evcs_kwh_trip"] * A["evcs_prepaid_usd_kwh"])
                used += k * p["evcs_kwh_trip"]
                hours += k * (p["outbound_hours"] + p["inbound_hours"])
            assert used <= A["evcs_allowance_kwh_month"] + 1
            fees = (A["evcs_subscription_usd_month"] if evcs else 0.0) + (A["membership_usd_month"] if member else 0.0)
            rows.append({"evcs_plan": evcs, "tesla_membership": member, "trips": trips,
                         "evcs_kwh_used": round(used, 1), "energy_usd": round(energy, 2),
                         "fees_usd": round(fees, 2), "month_usd": round(energy + fees, 2),
                         "commute_hours_month": round(hours, 1)})
    return sorted(rows, key=lambda r: r["month_usd"])


ROADS = {  # id: (description, ChargePoint on the road allowed, Lake Oswego shared at 62 kW)
    "lake_oswego_62kw": ("Tesla, EVCS and ChargePoint; Lake Oswego shared, 62 kW", True, True),
    "lake_oswego_125kw": ("Tesla, EVCS and ChargePoint; Lake Oswego alone, 125 kW", True, False),
    "no_lake_oswego": ("Tesla and EVCS only on the road, no ChargePoint", False, True),
}
WEEKDAY = {"albany_tesla": "Tue and Wed evening at Albany WinCo (Tesla)",
           "corvallis_chargepoint": "Tue and Wed daytime at First Alt Corvallis ChargePoint (62 kW, $0.26 + $0.99)"}
SUBS = {(False, False): "none", (True, False): "evcs_plan", (False, True): "tesla_membership",
        (True, True): "evcs_plan_and_tesla_membership"}


def _scenario(spec):
    """One scenario (runs in a worker process): set the assumptions, plan the month for all four options."""
    road, truck, weekday, vot = spec
    A["allow_chargepoint"], A["assume_shared_stalls"] = ROADS[road][1], ROADS[road][2]
    A["stay_charger"] = weekday
    pts, cum = load_route()
    rows = mixed_month(pts, cum, cum[-1], truck_trips=truck, vot=vot)
    best = rows[0]["month_usd"]
    keep = ("plan", "label", "trips_per_month", "trip_kwh", "outbound_usd", "inbound_usd", "trip_charging_usd",
            "outbound_hours", "inbound_hours", "charge_minutes", "seattle_arrival", "stops", "portland",
            "outbound_notes", "inbound_notes")
    options = [{"rank": k, "subscriptions": SUBS[(r["evcs_plan"], r["tesla_membership"])],
                "month_usd": r["month_usd"], "more_than_best_usd": round(r["month_usd"] - best, 2),
                "fees_usd": r["fees_usd"], "charging_usd": r["energy_usd"],
                "commute_hours_month": r["commute_hours_month"], "evcs_plan_kwh_used": r["evcs_kwh_used"],
                "trips": [{f: t[f] for f in keep} for t in r["trips"]]}
               for k, r in enumerate(rows, 1)]
    return {"id": f"{road}__truck_{truck}x__{weekday}__{'time_valued' if vot else 'money_only'}",
            "dimensions": {"road_chargers": road, "truck_trips_per_month": truck, "weekday_charging": weekday,
                           "planner": "time_valued" if vot else "money_only"},
            "road_chargers": ROADS[road][0], "weekday_charging": WEEKDAY[weekday],
            "tesla_monday_trips_per_month": round(A["trips_per_month"] - 1 - truck, 2),
            "tesla_tuesday_trips_per_month": 1, "truck_trips_per_month": truck,
            "value_of_time_usd_h": vot, "best": options[0]["subscriptions"], "options": options}


def compare_all():
    """Every scenario and subscription option, with full trip detail -> data/commute_comparison.json."""
    import datetime
    from concurrent.futures import ProcessPoolExecutor
    specs = [(r, t, w, v) for r in ROADS for t in (1, 2) for w in WEEKDAY for v in (A["value_of_time_usd_h"], 0.0)]
    with ProcessPoolExecutor() as ex:
        scenarios = list(ex.map(_scenario, specs))
    summary = [{"scenario": sc["id"], **sc["dimensions"], "best": sc["best"],
                **{o["subscriptions"]: {"month_usd": o["month_usd"], "commute_hours_month": o["commute_hours_month"]}
                   for o in sc["options"]}} for sc in scenarios]
    out = {"generated": datetime.date.today().isoformat(),
           "how_to_read": ("Each scenario is one month: Tesla Monday trips (Tue and Wed in Corvallis, 20 extra miles a "
                           "day plus the drive to Albany and back), one Tesla Tuesday 04:00 trip, and 1 or 2 Lightning "
                           "trips. dimensions: road_chargers, truck_trips_per_month, weekday_charging (where the Tesla "
                           "charges on Tue and Wed), planner (time_valued counts commute time at value_of_time_usd_h; "
                           "money_only minimises money and may wait out rush hour). Options are ranked by month_usd. "
                           "EVCS plan kWh show at $0.30 per kWh per stop, but month_usd counts the $60 fee once. "
                           "Home charging is free (solar)."),
           "dimensions": {"road_chargers": {k: v[0] for k, v in ROADS.items()}, "truck_trips_per_month": [1, 2],
                          "weekday_charging": WEEKDAY, "planner": ["time_valued", "money_only"],
                          "subscriptions": list(SUBS.values())},
           "assumptions": A, "vehicles": VEHICLES, "summary": summary, "scenarios": scenarios}
    path = DATA / "commute_comparison.json"
    path.write_text(json.dumps(out, indent=2) + "\n")
    return path


def charger_ids():
    """All station ids across the station files. They share one id space, so other files can link to them."""
    ids = [s["id"] for s in json.loads((DATA / "pricing-tesla.json").read_text())["sites"]]
    ids += [s["id"] for s in json.loads((DATA / "extra_stations.json").read_text())["stations"]]
    ids += [s["id"] for s in json.loads((DATA / "corridor_chargers.json").read_text())["stations"]]
    assert len(ids) == len(set(ids)), "duplicate charger id"
    return set(ids)


def self_test():
    ids = charger_ids()
    pts, cum = load_route()
    C = cum[-1]
    assert 240 < C < 275
    assert clock(18.5) == "18:30" and clock(18.9999) == "19:00" and when(24 + 4) == "Tue 04:00"
    _, d_rush, z = travel(150, 200, 7.0)
    _, d_free, _ = travel(150, 200, 12.0)
    assert d_rush > 0.3 and d_free == 0 and z is not None
    Bt, _, ct = car_cfg("T")
    Bl, _, cl = car_cfg("L")
    m_t = charge_hours(ct, Bt, 0.1 * Bt, 0.7 * Bt, 250) * 60
    m_l = charge_hours(cl, Bl, 0.15 * Bl, 0.65 * Bl, 350) * 60
    assert 25 < m_t < 35 and 28 < m_l < 40, (m_t, m_l)  # Tesla 10-80 %, Lightning 15-80 %
    assert charge_hours(ct, Bt, 0.1 * Bt, 30, 62) >= 30 / 62 - 0.01  # capped by the station
    t_n, _, _ = travel(200, 150, 12.0)
    assert abs(t_n - 12.0 - 50 / A["speed_mph"]) < 1e-9
    for car, dep in (("T", 18.0), ("L", 18.0)):  # one plan per car; plan() checks the energy ledger
        p = plan("TEST", "test", car, dep, pts, cum, C, evcs=True, member=False)
        assert p["evcs_kwh_month"] <= A["evcs_allowance_kwh_month"] + 1
        assert p["monthly_total_usd"] >= 0 and p["inbound_hours"] > C / A["speed_mph"]
        cheap = plan("TEST", "test", car, dep, pts, cum, C, evcs=True, member=False, vot=0.0)
        assert cheap["trip_charging_usd"] <= p["trip_charging_usd"] + 0.01, "money_only must not cost more"
        assert all(s["charger_id"] in ids for s in p["stops"] if s["charger_id"] is not None)
    print("self-test passed")


if __name__ == "__main__":
    if "--test" in sys.argv:
        self_test()
        sys.exit(0)
    if "--compare" in sys.argv:
        print("wrote", compare_all())
        sys.exit(0)
    res = run()
    OUT.write_text(json.dumps(res, indent=2) + "\n")
    print(f"route {res['route_miles']} mi -> {OUT}")
    for p in res["plans"]:
        print(f"\n{p['plan']} ({p['label']}): out ${p['outbound_usd']}, in ${p['inbound_usd']}, "
              f"fixed ${p['fixed_monthly_usd']}, month ${p['monthly_total_usd']}, {p['trip_kwh']} kWh")
        for n in p["outbound_notes"]:
            print("   OUT", n)
        for n in p["inbound_notes"]:
            print("   IN ", n)
