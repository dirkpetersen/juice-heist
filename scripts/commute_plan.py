"""Charging cost plans for a weekly Seattle to Corvallis round trip (charging only, no lodging).

One search covers the whole round trip: Seattle -> chargers south -> Corvallis -> chargers north -> Seattle.
It tracks the clock, so Tesla time-of-day prices and Portland rush hour both count:
  - traffic: with data/traffic-tomtom.json (scripts/fetch_traffic.py), each route section takes the TomTom
    predicted time for the moment the car enters it; without it, the Portland zone (route miles 158 to 191)
    is driven at an assumed rush speed in assumed rush windows,
  - charging takes time (kWh / charge rate),
  - at a charger up to 40 miles before Portland the car may wait for the rush to end.
The search minimises money plus planner weights for rush delay and waiting (weights are not costs).
Home charging is free (solar); the car leaves home at 100 %. Road stops charge to 80 % at most and add at most 50 kWh.
EVCS plan: the monthly fee buys the 200 kWh, so plan kWh cost nothing extra in the search.

Run: python3 scripts/commute_plan.py
Self-check: python3 scripts/commute_plan.py --test
"""
import functools
import heapq
import itertools
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyse_tesla import price_at  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = DATA / "commute-plans.json"
VEHICLES = json.loads((DATA / "vehicles.json").read_text())["vehicles"]
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

A = {
    "speed_mph": 64,
    "portland_zone_miles": [158.0, 191.0],      # Vancouver I-205 split to Wilsonville, route miles from Seattle
    "rush_windows_h": [[6.5, 9.5], [15.0, 18.5]],  # weekday, both directions, ASSUMED (no traffic data used)
    "rush_mph": 25,                             # ASSUMED average speed in the zone during rush
    "traffic_source": "tomtom" if (DATA / "traffic-tomtom.json").exists() else "assumed",
    "rush_delay_min": 5,                        # tomtom: Portland counts as rush above this delay (minutes)
    "value_of_time_usd_h": 20.0,                # planner weight only, not a cost: makes the search prefer short trips
    "traffic_extra_usd_h": 10.0,                # planner weight only: extra for 1 h of rush-hour delay
    "wait_window_miles": 40,
    "stop_weight_usd": 1.0,                     # planner weight only: avoids tiny extra stops
    "min_gap_between_stops_h": 1.5,             # owner: with 2 stops on a leg, at least 90 min from leaving one to the next
    "min_stop_minutes": 5,                      # owner: a road charging stop lasts at least 5 min
    "min_stop_kwh": 10.0,                       # a real stop; smaller ones only add 10 min overhead
    "min_miles_between_stops": 20,              # no two charging stops on one leg closer than this
    "stop_overhead_h": 10 / 60,                 # exit, park, plug in, start, return to I-5
    "max_detour_miles": 2.5,
    "reserve_frac": 0.10,                       # keep 10 % at every point
    "max_soc_frac": 0.80,                       # owner: road stops never charge above 80 % (home and campground: 100 %)
    "max_stop_kwh": 50.0,                       # owner: more than 50 kWh at once slows charging
    "max_stops_per_leg": 1,                     # owner option: exactly 1 or 2 road charging stops each way
                                                # (Tuesday early trip south: always one stop after Portland, to 100 %, to sleep)
    "return_depart_h": 3 * 24 + 14.0,           # Thu 14:00 from Corvallis (hours from Mon 00:00)
    "latest_arrival_h": 3 * 24 + 22.0,          # Thu 22:00 in Seattle
    "tesla_monday_albany_by_h": 23.0,           # owner: Tesla Monday trip reaches Albany by Mon 23:00
    "lightning_corvallis_by_h": 23.0,           # owner: Lightning Monday trip reaches Corvallis by Mon 23:00
    "membership_usd_month": 12.99,
    "evcs_prepaid_usd_kwh": 0.30,               # $60 / 200 kWh, shown per kWh
    "evcs_standard_usd_kwh": 0.59,
    "evcs_subscription_usd_month": 60.0,
    "evcs_allowance_kwh_month": 200.0,
    "tesla_nonmember_factor": 1.37,             # owner: non-members pay 37 % more than members
    "evcs_assumed_max_kw": 150,                 # ASSUMED, Cowlitz Crossing power not known
    "allow_chargepoint": True,                  # False: on the road only Tesla and EVCS
    "assume_shared_stalls": True,               # plan with the shared power (Lake Oswego 62 kW, not 125 kW)
    "stay_charger": "albany_tesla",             # T_MON in Corvallis: "albany_tesla", "corvallis_chargepoint" or "none"
    "stay_session_h": 0.5,                      # owner: one 30 min fast charge in Corvallis (Tue), not one each day
    "trips_per_month": round(52 / 12, 2),       # one round trip per week
    "albany_stop": "albany_winco",
    "season": "summer",                         # "summer" or "winter" (scenario dimension)
    "winter_energy_factor": 1.25,               # ASSUMED: winter uses 25 % more kWh per mile (cold, heating; Tesla has no heat pump)
    "winter_charge_factor": 0.85,               # ASSUMED: winter charge power 15 % lower (cold battery; less after a long drive)
    "stay_local_miles_day": 20,                 # T_MON: Tue and Wed, plus Corvallis to Albany and back
}


def haversine_mi(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(d))


def load_route():
    pts = json.loads((DATA / "i5-route.json").read_text())["points_lat_lon"]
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
    e, k = (A["winter_energy_factor"], A["winter_charge_factor"]) if A["season"] == "winter" else (1.0, 1.0)
    effs = {"out": e / c["miles_per_kwh_southbound"], "in": e / c["miles_per_kwh_northbound"]}
    return c["usable_kwh"], effs, [[p, kw * k] for p, kw in c["charge_curve_kw"]]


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


def kwh_in(curve, B, soc_kwh, room, station_kw, hours):
    """kWh added in `hours` from soc_kwh, at most room (0.1 kWh steps)."""
    t = _charge_table(tuple(map(tuple, curve)), B, station_kw)
    a = k = max(0, round(soc_kwh * 10))
    end = min(len(t) - 1, round((soc_kwh + room) * 10))
    while k < end and t[k + 1] - t[a] <= hours:
        k += 1
    return (k - a) / 10


def clock(t):
    """Owner: 12-hour clock on the site, for example "11 pm" or "7:30 am"."""
    m = int(round(t * 60))
    h, mm = (m // 60) % 24, m % 60
    return f"{h % 12 or 12}{f':{mm:02d}' if mm else ''} {'am' if h < 12 else 'pm'}"


def when(t):
    return f"{DAYS[int(round(t * 60)) // 1440 % 7]} {clock(t)}"


@functools.lru_cache(maxsize=1)
def _tomtom():
    return json.loads((DATA / "traffic-tomtom.json").read_text())


def traffic():
    return _tomtom() if A["traffic_source"] == "tomtom" else None


def section_minutes(sec, start_h, step_h, t):
    """TomTom minutes for a section entered at hour t; no-traffic time outside the fetched window."""
    x = (t - start_h) / step_h
    m = sec["minutes"]
    if x < 0 or x > len(m) - 1:
        return sec["free_minutes"]
    i = min(int(x), len(m) - 2)
    return m[i] + (m[i + 1] - m[i]) * (x - i)


def rush_end(t, south=True):
    T = traffic()
    if T is not None:  # rush = Portland delay above rush_delay_min; it ends at the first slot below that
        L = T["legs"]["southbound" if south else "northbound"]
        pdx = next(s for s in L["sections"] if s["id"] == "portland")
        late = lambda h: section_minutes(pdx, L["start_h"], T["step_h"], h) - pdx["free_minutes"] > A["rush_delay_min"]
        if not late(t):
            return None
        h = L["start_h"] + math.ceil((t - L["start_h"]) / T["step_h"]) * T["step_h"]
        while h < t + 6:
            if not late(h):
                return h
            h += T["step_h"]
        return None
    h = t % 24
    for lo, hi in A["rush_windows_h"]:
        if lo <= h < hi:
            return t + (hi - h)
    return None


def travel(a, b, t):
    """Drive from route mile a to b, starting at hour t. Returns (t_end, traffic_delay_h, Portland zone times or None)."""
    T = traffic()
    if T is not None:
        L = T["legs"]["southbound" if b >= a else "northbound"]
        secs = L["sections"] if b >= a else L["sections"][::-1]
        lo, hi = min(a, b), max(a, b)
        delay, zone = 0.0, None
        for s in secs:
            part = max(0.0, min(hi, s["to_mile"]) - max(lo, s["from_mile"]))
            if part <= 0:
                continue
            f = part / (s["to_mile"] - s["from_mile"])
            m = section_minutes(s, L["start_h"], T["step_h"], t)
            dt, d = f * m / 60, f * max(0.0, m - s["free_minutes"]) / 60
            if s["id"] == "portland":
                zone = (t, t + dt, d)
            t += dt
            delay += d
        return t, delay, zone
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
    for s in json.loads((DATA / "prices-tesla.json").read_text())["sites"]:
        if "lat" not in s:
            continue
        m, off = locate(pts, cum, s["lat"], s["lon"])
        out.append({"id": s["id"], "name": f"{s['name']} ({tag})", "mile": m, "off": off, "kw": s.get("max_kw") or 150,
                    "kind": "tesla", "site": s, "mult": mult})
    for s in json.loads((DATA / "extra-stations.json").read_text())["stations"]:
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


def search(car, depart_t, evcs, member, stay, pts, cum, C, cap=None, steps_h=4, max_stops=None,
           sleep=False):
    vot, traffic_w, stop_w = A["value_of_time_usd_h"], A["traffic_extra_usd_h"], A["stop_weight_usd"]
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

    use_day, stay_st, by = 0.0, None, None
    if car == "L":
        by = A["lightning_corvallis_by_h"]
    if stay:  # T_MON: Tue and Wed local driving, one fast charge session (or none)
        alb = next(s for s in json.loads((DATA / "prices-tesla.json").read_text())["sites"] if s["id"] == A["albany_stop"])
        d_alb = C - locate(pts, cum, alb["lat"], alb["lon"])[0]
        use_day = (A["stay_local_miles_day"] + 2 * d_alb) * effs["in"]
        by = A["tesla_monday_albany_by_h"] + d_alb / S  # Albany is d_alb miles before Corvallis, no traffic late evening
        if A["stay_charger"] == "corvallis_chargepoint":  # First Alt ChargePoint, 62 kW, during the work day
            fa = next(s for s in json.loads((DATA / "extra-stations.json").read_text())["stations"]
                      if s["id"] == "first_alternative_corvallis_chargepoint")
            stay_st = (fa["id"], f"{fa['name']}, daytime", 24 + 12.0, fa["usd_per_kwh"],
                       fa.get("session_fee_usd", 0.0), fa.get("max_kw") or 62)
        elif A["stay_charger"] == "albany_tesla":
            stay_st = (alb["id"], f"{alb['name']} (Tesla), evening", 24 + 18.5, price_at(alb, 18), 0.0,
                       alb.get("max_kw") or 150)

    top = A["max_soc_frac"] * B  # road stops only
    heap = [(0.0, 0, 0, B, 0.0, depart_t, ())]
    seen = set()
    cnt = 0
    while heap:
        obj, _, i, soc, used, t, log = heapq.heappop(heap)
        key = (i, round(soc), round(used / 2), round(t * steps_h), sum(1 for x in log if "mile" in x))
        if key in seen:
            continue
        seen.add(key)
        node = seq[i]
        n_leg = lambda leg: sum(1 for x in log if x.get("leg") == leg and "mile" in x)  # road stops only
        if node["kind"] == "home":
            if max_stops and n_leg("in") < max_stops["in"]:
                continue
            return {"log": log, "soc_end": soc, "soc0": B, "t_end": t, "B": B, "effs": effs, "t0": depart_t}
        opts = []  # (soc, used, t, extra objective, log entries)
        if node["kind"] == "start":
            opts.append((soc, used, t, 0.0, ()))
        elif node["kind"] == "corvallis":
            if by is not None and t > by:
                continue  # owner: too late on Monday evening
            if max_stops and n_leg("out") < (1 if sleep else max_stops["out"]):
                continue
            ent = [{"type": "arrive", "leg": "out", "t": t}]
            s2 = soc
            if car == "L":
                ent.append({"type": "charge", "leg": "out", "charger_id": None,  # campground outlet, not a listed charger
                            "where": "Corvallis campground (free top-up to 100 %)",
                            "t": t, "kwh": B - soc, "shown": 0.0, "cost": 0.0, "real": 0.0, "tesla": False})
                s2 = B
            add = 0.0
            if stay:
                mid = s2 - use_day  # Tuesday driving, then the session
                ent.append({"type": "stay_use", "leg": "in", "kwh": 2 * use_day})
                if stay_st:
                    cid, where, t_st, p, fee, kw = stay_st
                    amt = kwh_in(curve, B, mid, min(top - mid, A["max_stop_kwh"]), kw, A["stay_session_h"])
                    if amt > 0:
                        cost = amt * p + fee
                        ent.append({"type": "stay", "leg": "in", "charger_id": cid, "where": where, "t": t_st,
                                    "kwh": amt, "shown": p, "cost": cost, "real": cost, "tesla": False,
                                    "charge_min": charge_hours(curve, B, mid, amt, kw) * 60,
                                    "soc_before_pct": mid / B * 100, "soc_after_pct": (mid + amt) / B * 100})
                        mid, add = mid + amt, cost
                s2 = mid - use_day  # Wednesday driving
                if soc - use_day < R or s2 < R:
                    s2 = None  # the battery would go below the reserve in Corvallis
            if s2 is not None:
                opts.append((s2, used, max(t, A["return_depart_h"]), add, tuple(ent)))
        else:
            opts.append((soc, used, t, 0.0, ()))
            eff = effs[node["leg"]]
            soc_arr = soc - node["off"] * eff
            room = min(top - soc_arr, A["max_stop_kwh"])
            prev = [x["mile"] for x in log if x["type"] == "charge" and x["leg"] == node["leg"] and "mile" in x]
            too_close = bool(prev) and abs(prev[-1] - node["mile"]) < A["min_miles_between_stops"]
            left = [x["leave"] for x in log if x["type"] == "charge" and x["leg"] == node["leg"] and "leave" in x]
            too_close = too_close or bool(left) and t + node["off"] / S - left[-1] < A["min_gap_between_stops_h"]
            sleep_here = sleep and node["leg"] == "out"
            if sleep_here:  # owner: one stop after Portland, charge to 100 % and sleep
                room = B - soc_arr
                too_close = bool(prev) or node["mile"] < A["portland_zone_miles"][1]
            elif max_stops and len(prev) >= max_stops[node["leg"]]:
                too_close = True
            last = corv if (car == "L" and node["leg"] == "out") else len(seq) - 1
            cands = {room} | {f * B - soc_arr for f in (0.5, 0.6, 0.7, 0.8) if f * B > soc_arr}
            for j in range(i + 1, last + 1):
                need = e[j] - e[i] + R + node["off"] * eff - soc_arr
                if 0 < need < room:
                    cands.add(need)
            if node["kind"] == "evcs" and cap - used > 0:
                cands.add(cap - used)
            if sleep_here:
                cands = {room}  # use up the plan kWh; more than that is billed at the standard rate
            # round up, so a "just enough" amount still reaches its target above the reserve
            for amt in sorted({min(math.ceil(c * 10) / 10, room) for c in cands}):
                if amt < A["min_stop_kwh"] or soc_arr < 0 or too_close:
                    continue
                t1 = t + node["off"] / S
                real, shown, fee = price(node, t1)
                ch_h = charge_hours(curve, B, soc_arr, amt, node["kw"])
                if ch_h * 60 < A["min_stop_minutes"]:
                    continue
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
                       "soc_before_pct": soc_arr / B * 100, "soc_after_pct": (soc_arr + amt) / B * 100}
                opts.append((s2, u2, t3, ent["real"] + stop_w, (ent,)))
                Z0, Z1 = A["portland_zone_miles"]
                d = Z0 - node["mile"] if node["leg"] == "out" else node["mile"] - Z1
                if -(Z1 - Z0) < d <= A["wait_window_miles"]:  # before Portland or inside the zone
                    t_zone = t3 + max(d, 0.0) / S
                    end = rush_end(t_zone, node["leg"] == "out")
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
            if delay > 1e-3:
                z += ({"type": "traffic", "leg": nxt["leg"], "delay": delay},)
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
                s += f", {round(x['charge_min'])} min, {round(x['soc_before_pct'])} % to {round(x['soc_after_pct'])} %"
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


def plan(code, label, car, depart_t, pts, cum, C, evcs=False, member=True, stay=False, cap=None):
    sleep = code.startswith("T_TUE")  # owner: Tuesday early trip, one stop after Portland to 100 %
    n = A["max_stops_per_leg"]
    # exactly n stops each way; when that is not possible (the Lightning south needs more than 50 kWh at one
    # stop), the nearest other count on that leg
    tries = sorted(itertools.product((1, 2), (1, 2)), key=lambda x: (abs(x[0] - n) + abs(x[1] - n), x))
    r = None
    # winter: the Tesla may not reach past Portland above the reserve; then no sleep stop, normal stops
    for sleep in ((True, False) if sleep else (False,)):
        for limit in tries:
            for steps in (4, 60):  # 15 min time steps can drop the only path home in time: retry with 1 min
                try:
                    r = search(car, depart_t, evcs, member, stay, pts, cum, C, cap, steps_h=steps,
                               max_stops=dict(zip(("out", "in"), limit)), sleep=sleep)
                    break
                except RuntimeError:
                    pass
            if r:
                break
        if r:
            break
    if r is None:
        raise RuntimeError("no feasible plan")
    log, B, effs = r["log"], r["B"], r["effs"]
    stops = [x for x in log if x["type"] in ("charge", "stay")]
    out_usd = sum(x["cost"] for x in stops if x["leg"] == "out")
    in_usd = sum(x["cost"] for x in stops if x["leg"] == "in")
    stay_kwh = sum(x["kwh"] for x in log if x["type"] == "stay_use")
    detour = sum(x.get("detour_kwh", 0.0) for x in stops)
    consumed = C * (effs["out"] + effs["in"]) + stay_kwh + detour
    paid = sum(x["kwh"] for x in stops)
    assert abs(r["soc0"] + paid - consumed - r["soc_end"]) < 1.0, "energy ledger does not balance"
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
        "depart_seattle": when(r["t0"]), "depart_corvallis": when(A["return_depart_h"]),
        "stops_allowed": {"southbound": 1 if sleep else limit[0], "northbound": limit[1]}, "sleep_stop": sleep,
        "seattle_arrival": when(r["t_end"]),
        "outbound_hours": round(next(x["t"] for x in log if x["type"] == "arrive") - r["t0"], 2),
        "inbound_hours": round(r["t_end"] - A["return_depart_h"], 2),
        "charge_minutes": round(sum(x.get("charge_min", 0.0) for x in stops)),
        "stops": [{"leg": "southbound" if x["leg"] == "out" else "northbound", "type": x["type"],
                   "charger_id": x["charger_id"],
                   "where": x["where"], "arrive": when(x["t"]),
                   "arrive_h": round(x["t"], 3), "leave_h": round(x["leave"], 3) if "leave" in x else None, "kwh": round(x["kwh"], 1),
                   "usd_per_kwh": round(x["shown"], 3), "cost_usd": round(x["cost"], 2),
                   "evcs_plan_kwh": round(x.get("evcs_kwh", 0.0), 1),
                   "charge_minutes": round(x.get("charge_min", 0.0)),
                   "battery_before_pct": round(x["soc_before_pct"]) if "soc_before_pct" in x else None,
                   "battery_after_pct": round(x["soc_after_pct"]) if "soc_after_pct" in x else None,
                   "wait_minutes": round(x.get("wait_h", 0.0) * 60)} for x in stops],
        "traffic_delay_minutes": {lg: round(sum(x["delay"] for x in log if x["type"] == "traffic" and x["leg"] == k) * 60)
                                  for k, lg in (("out", "southbound"), ("in", "northbound"))},
        "portland": [{"leg": "southbound" if z["leg"] == "out" else "northbound", "enter": when(z["t_in"]),
                      "exit": when(z["t_out"]), "rush_delay_minutes": round(z["delay"] * 60)}
                     for z in log if z["type"] == "zone"],
    }


def run():
    pts, cum = load_route()
    C = cum[-1]
    d = saved_departs()
    plans = [
        plan_trip("T_TUE", "Tesla", "T", False, d["T_TUE"], pts, cum, C),
        plan_trip("T_TUE_EVCS", "Tesla + EVCS plan", "T", False, d["T_TUE"], pts, cum, C, evcs=True),
        plan_trip("T_MON", "Tesla, Albany Tue and Wed", "T", True, d["T_MON"], pts, cum, C),
        plan_trip("T_MON_EVCS", "Tesla + EVCS plan, Albany Tue and Wed", "T", True, d["T_MON"], pts, cum, C, evcs=True),
        # Lightning: member=True pays the Tesla membership, otherwise Tesla non-member rates apply
        plan_trip("L_MON_EVCS", "Lightning + EVCS plan", "L", False, d["L_MON"], pts, cum, C, evcs=True),
        plan_trip("L_MON", "Lightning, no EVCS plan", "L", False, d["L_MON"], pts, cum, C),
    ]
    plans.sort(key=lambda p: p["monthly_total_usd"])
    return {"route_miles": round(C, 1), "assumptions": A, "plans": plans,
            "departures": {k: [when(a), when(b)] for k, (a, b) in d.items()},
            "mixed_month": mixed_month(pts, cum, C),
            "mixed_month_truck_twice": mixed_month(pts, cum, C, truck_trips=2),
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


def plan_trip(code, label, car, stay, times, pts, cum, C, **kw):
    """plan() with its own departure time from Seattle and from Corvallis (hours from Mon 00:00).
    The best times come from one base scenario; when a slower scenario misses a deadline (Monday arrival,
    home by Thursday 22:00), leave one or both ends earlier in 30 min steps (fewest steps first),
    never before the window start."""
    lo = next(d[5][0] for d in DEPART_TRIPS if code.startswith(d[0]))
    tries = sorted({(max(lo, times[0] - i * DEPART_STEP_H), max(RETURN_WINDOW[0], times[1] - j * DEPART_STEP_H))
                    for i in range(9) for j in range(9)}, key=lambda x: (times[0] - x[0]) + (times[1] - x[1]))
    old = A["return_depart_h"]
    try:
        for dep, ret in tries:
            A["return_depart_h"] = ret
            try:
                return plan(code, label, car, dep, pts, cum, C, stay=stay, **kw)
            except RuntimeError:
                pass
        raise RuntimeError(f"{code}: no departure time meets the deadlines")
    finally:
        A["return_depart_h"] = old


def mixed_month(pts, cum, C, truck_trips=1, departs=None):
    """Monthly mix: Tesla Monday trips most weeks, one Tesla Tuesday early trip, 0 to 2 Lightning trips,
    each at its best departure times (departs, else the saved sweep, else the usual times).
    One EVCS account: each Tesla trip may use an even share of the 200 kWh; the Lightning trips share what is left."""
    n = A["trips_per_month"]
    d = departs or saved_departs()
    mix = [("T_MON", "Tesla, Albany Tue and Wed", "T", True, n - 1 - truck_trips),
           ("T_TUE", "Tesla", "T", False, 1),
           ("L_MON", "Lightning", "L", False, truck_trips)]
    share = A["evcs_allowance_kwh_month"] / n
    rows = []
    for evcs in (False, True):
        for member in (False, True):
            trips, energy, used, hours = [], 0.0, 0.0, 0.0
            for code, label, car, stay, k in mix:  # Lightning last, so it gets the rest of the allowance
                if k <= 0:
                    continue  # no truck trips this month
                cap = share if car == "T" else max(0.0, A["evcs_allowance_kwh_month"] - used) / k
                p = plan_trip(code, label, car, stay, d[code], pts, cum, C, evcs=evcs, cap=cap,
                              member=member)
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
WEEKDAY = {"albany_tesla": "One 30 min fast charge, Tue evening at Albany WinCo (Tesla)",
           "corvallis_chargepoint": "One 30 min fast charge, Tue daytime at First Alt Corvallis ChargePoint (62 kW, $0.26 + $0.99)",
           "none": "No fast charging in Corvallis"}
TRUCK_TRIPS = (0, 1, 2)
STOPS = (1, 2)  # road charging stops each way
SEASONS = {"summer": "Summer: owner consumption and charge curves",
           "winter": "Winter: 25 % more energy per mile, 15 % slower charging (assumed)"}
SUBS = {(False, False): "none", (True, False): "evcs_plan", (False, True): "tesla_membership",
        (True, True): "evcs_plan_and_tesla_membership"}


def _scenario(spec):
    """One scenario (runs in a worker process): set the assumptions, plan the month for all four options."""
    road, truck, weekday, stops, season, departs = spec
    A.update(A_DEFAULT)  # the worker may have run a departure sweep before
    A["allow_chargepoint"], A["assume_shared_stalls"] = ROADS[road][1], ROADS[road][2]
    A["stay_charger"], A["max_stops_per_leg"], A["season"] = weekday, stops, season
    pts, cum = load_route()
    rows = mixed_month(pts, cum, cum[-1], truck_trips=truck, departs=departs)
    best = rows[0]["month_usd"]
    keep = ("plan", "label", "trips_per_month", "trip_kwh", "outbound_usd", "inbound_usd", "trip_charging_usd",
            "outbound_hours", "inbound_hours", "charge_minutes", "depart_seattle", "depart_corvallis", "seattle_arrival", "stops", "stops_allowed", "sleep_stop", "portland",
            "outbound_notes", "inbound_notes", "traffic_delay_minutes")
    options = [{"rank": k, "subscriptions": SUBS[(r["evcs_plan"], r["tesla_membership"])],
                "month_usd": r["month_usd"], "more_than_best_usd": round(r["month_usd"] - best, 2),
                "fees_usd": r["fees_usd"], "charging_usd": r["energy_usd"],
                "commute_hours_month": r["commute_hours_month"], "evcs_plan_kwh_used": r["evcs_kwh_used"],
                "trips": [{f: t[f] for f in keep} for t in r["trips"]]}
               for k, r in enumerate(rows, 1)]
    return {"id": f"{road}__truck_{truck}x__{weekday}__{stops}_stop__{season}",
            "dimensions": {"road_chargers": road, "truck_trips_per_month": truck, "weekday_charging": weekday,
                           "stops_per_leg": stops, "season": season},
            "road_chargers": ROADS[road][0], "weekday_charging": WEEKDAY[weekday],
            "tesla_monday_trips_per_month": round(A["trips_per_month"] - 1 - truck, 2),
            "tesla_tuesday_trips_per_month": 1, "truck_trips_per_month": truck,
            "best": options[0]["subscriptions"], "options": options}


DEPART_TRIPS = [  # code, label, car, stays Tue and Wed, default departure, southbound window (hours from Mon 00:00)
    ("T_MON", "Tesla, Monday trip (Albany Tue and Wed)", "T", True, 18.0, (12.0, 22.0)),
    ("T_TUE", "Tesla, Tuesday early trip", "T", False, 28.0, (27.0, 32.0)),  # owner: not before Tue 03:00
    ("L_MON", "Lightning, Monday trip", "L", False, 18.0, (12.0, 22.0)),
]
RETURN_WINDOW = (3 * 24 + 12.0, 3 * 24 + 19.0)   # owner: meeting until Thu noon, never leave Corvallis before 12:00
DEPART_STEP_H = 0.5
A_DEFAULT = dict(A)
USUAL = {code: (dflt, A["return_depart_h"]) for code, _, _, _, dflt, _ in DEPART_TRIPS}


def saved_departs():
    """Best departure times from the last --compare run, else the usual times."""
    f = DATA / "commute-comparison.json"
    if not f.exists():
        return dict(USUAL)
    trips = json.loads(f.read_text()).get("departure_times", {}).get("trips", [])
    best = {t["plan"]: (t["southbound"]["best_h"], t["northbound"]["best_h"])
            for t in trips if "best_h" in t["southbound"]}
    return {**USUAL, **best}


def _depart(spec):
    """One departure time for one trip type and one direction (runs in a worker process)."""
    code, leg, t = spec
    _, label, car, stay, default, _ = next(d for d in DEPART_TRIPS if d[0] == code)
    A.update(A_DEFAULT)  # a worker may have run a scenario with other settings before
    if leg == "northbound":
        A["return_depart_h"] = t
    pts, cum = load_route()
    try:
        p = plan(code, label, car, t if leg == "southbound" else default, pts, cum, cum[-1],
                 evcs=True, member=True, stay=stay)
    except RuntimeError:
        return None  # e.g. home after the latest arrival time
    hours = p["outbound_hours"] if leg == "southbound" else p["inbound_hours"]
    stops = [x for x in p["stops"] if x["leg"] == leg and x["type"] == "charge"]
    usd = sum(x["cost_usd"] for x in stops)
    return {"plan": code, "leg": leg, "t": t, "depart": when(t), "arrive": when(t + hours), "hours": hours,
            "rush_delay_minutes": sum(z["rush_delay_minutes"] for z in p["portland"] if z["leg"] == leg),
            "traffic_delay_minutes": p["traffic_delay_minutes"][leg],
            "wait_minutes": sum(x["wait_minutes"] for x in stops),
            "charging_usd": round(usd, 2)}


def best_slot(rows, default):
    """Owner: the shortest trip. Within 5 minutes of it, the cheapest charging, then the time nearest the usual one."""
    low = min(r["hours"] for r in rows)
    return min((r for r in rows if r["hours"] <= low + 5 / 60), key=lambda r: (r["charging_usd"], abs(r["t"] - default)))


def departure_times(ex):
    """Try every departure time, each direction, each trip type. Base case: Lake Oswego shared,
    EVCS plan and Tesla membership. The other direction keeps its usual time."""
    def slots(lo, hi):
        return [lo + k * DEPART_STEP_H for k in range(int((hi - lo) / DEPART_STEP_H) + 1)]
    specs = [(code, "southbound", t) for code, *_, win in DEPART_TRIPS for t in slots(*win)]
    specs += [(code, "northbound", t) for code, *_ in DEPART_TRIPS for t in slots(*RETURN_WINDOW)]
    rows = [r for r in ex.map(_depart, specs) if r]
    trips = []
    for code, label, car, stay, default, _ in DEPART_TRIPS:
        entry = {"plan": code, "label": label}
        for leg, usual in (("southbound", default), ("northbound", A["return_depart_h"])):
            mine = [r for r in rows if r["plan"] == code and r["leg"] == leg]
            best = best_slot(mine, usual)
            entry[leg] = {"usual_departure": when(usual), "best_departure": best["depart"], "best_h": best["t"],
                          "options": [{k: v for k, v in r.items() if k not in ("plan", "leg", "t")} for r in mine]}
        trips.append(entry)
    return {"how_to_read": ("Each departure time, every 30 minutes, tried for each trip type and direction; the other "
                            "direction keeps its usual time. Scenario: Lake Oswego shared, EVCS plan and Tesla "
                            "membership. best_departure is the shortest trip (on the road, at chargers, waiting); within 5 "
                            "minutes of it the cheapest charging on that leg wins. The monthly "
                            "costs use the best times. rush_delay_minutes: Portland only; traffic_delay_minutes: the whole leg."),
            "traffic_source": A["traffic_source"], "rush_windows_h": A["rush_windows_h"], "trips": trips}


def compare_all():
    """Every scenario and subscription option, with full trip detail -> data/commute-comparison.json."""
    import datetime
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor() as ex:
        departures = departure_times(ex)  # first: the scenarios use the best times
        best = {t["plan"]: (t["southbound"]["best_h"], t["northbound"]["best_h"]) for t in departures["trips"]}
        specs = [(r, t, w, n, s, best) for r in ROADS for t in TRUCK_TRIPS for w in WEEKDAY
                 for n in STOPS for s in SEASONS]
        scenarios = list(ex.map(_scenario, specs))
    summary = [{"scenario": sc["id"], **sc["dimensions"], "best": sc["best"],
                **{o["subscriptions"]: {"month_usd": o["month_usd"], "commute_hours_month": o["commute_hours_month"]}
                   for o in sc["options"]}} for sc in scenarios]
    out = {"generated": datetime.date.today().isoformat(),
           "how_to_read": ("Each scenario is one month: Tesla Monday trips (Tue and Wed in Corvallis, 20 extra miles a "
                           "day plus the drive to Albany and back), one Tesla Tuesday early trip, and 0, 1 or 2 Lightning "
                           "trips, each at its best departure times (departure_times). dimensions: road_chargers, truck_trips_per_month, weekday_charging (the one 30 min "
                           "Tesla fast charge in Corvallis, or none), stops_per_leg (exactly 1 or 2 road charging stops "
                           "each way; the Tesla Tuesday trip always stops once going south, after Portland, to 100 %; "
                           "stops_allowed in each trip shows where 1 stop was not possible), season (winter: more energy per mile and slower "
                           "charging, see assumptions; departure times come from summer). Options are ranked by month_usd. "
                           "EVCS plan kWh show at $0.30 per kWh per stop, but month_usd counts the $60 fee once. "
                           "Home charging is free (solar); each trip starts at 100 %. Road stops: at most 80 % and 50 kWh."),
           "dimensions": {"road_chargers": {k: v[0] for k, v in ROADS.items()}, "truck_trips_per_month": list(TRUCK_TRIPS),
                          "weekday_charging": WEEKDAY, "stops_per_leg": list(STOPS), "season": SEASONS,
                          "subscriptions": list(SUBS.values())},
           "assumptions": A, "vehicles": VEHICLES, "summary": summary, "scenarios": scenarios,
           "departure_times": departures}
    path = DATA / "commute-comparison.json"
    path.write_text(json.dumps(out, indent=2) + "\n")
    return path


def charger_ids():
    """All station ids across the station files. They share one id space, so other files can link to them."""
    ids = [s["id"] for s in json.loads((DATA / "prices-tesla.json").read_text())["sites"]]
    ids += [s["id"] for s in json.loads((DATA / "extra-stations.json").read_text())["stations"]]
    ids += [s["id"] for s in json.loads((DATA / "corridor-chargers.json").read_text())["stations"]]
    assert len(ids) == len(set(ids)), "duplicate charger id"
    return set(ids)


def self_test():
    assert A["max_soc_frac"] <= 0.8 and A["max_stop_kwh"] <= 50
    rows = [{"t": 14.0, "hours": 5.0, "charging_usd": 100.0}, {"t": 16.0, "hours": 5.05, "charging_usd": 99.0},
            {"t": 17.0, "hours": 5.05, "charging_usd": 99.0}, {"t": 18.0, "hours": 4.5, "charging_usd": 104.0}]
    assert best_slot(rows, 18.0)["t"] == 18.0  # shortest trip wins over cheaper charging
    rows[-1]["hours"] = 6.0
    assert best_slot(rows, 18.0)["t"] == 17.0  # within 5 min: cheapest charging, then nearest the usual time
    ids = charger_ids()
    pts, cum = load_route()
    C = cum[-1]
    assert 240 < C < 275
    assert clock(18.5) == "6:30 pm" and clock(18.9999) == "7 pm" and when(24 + 4) == "Tue 4 am"
    assert clock(0) == "12 am" and clock(12.25) == "12:15 pm" and clock(23) == "11 pm"
    src, A["traffic_source"] = A["traffic_source"], "assumed"
    _, d_rush, z = travel(150, 200, 7.0)
    _, d_free, _ = travel(150, 200, 12.0)
    assert d_rush > 0.3 and d_free == 0 and z is not None
    t_n, _, _ = travel(200, 150, 12.0)
    assert abs(t_n - 12.0 - 50 / A["speed_mph"]) < 1e-9
    A["traffic_source"] = src
    sec = {"free_minutes": 30.0, "minutes": [30.0, 60.0, 40.0]}
    assert section_minutes(sec, 10.0, 0.5, 10.25) == 45.0 and section_minutes(sec, 10.0, 0.5, 9.0) == 30.0
    if traffic() is not None:  # real TomTom data: Portland northbound, Thursday rush vs late evening
        _, d_pm, z = travel(195, 150, 3 * 24 + 16.0)
        _, d_late, _ = travel(195, 150, 3 * 24 + 21.0)
        assert z is not None and d_pm > d_late, (d_pm, d_late)
    Bt, _, ct = car_cfg("T")
    Bl, _, cl = car_cfg("L")
    m_t = charge_hours(ct, Bt, 0.1 * Bt, 0.7 * Bt, 250) * 60
    m_l = charge_hours(cl, Bl, 0.15 * Bl, 0.65 * Bl, 350) * 60
    assert 32 < m_t < 37 and 42 < m_l < 55, (m_t, m_l)  # owner charge data: Tesla 10-80 % (fastest stops), Lightning 15-80 %
    assert 22.3 / charge_hours(ct, Bt, 0.1 * Bt, 22.3, 250) >= 137  # Pasco 2026-07-01: at least 137 kW for 22.3 kWh
    m_fork = charge_hours(cl, Bl, 0.64 * Bl, 0.17 * Bl, 350)  # Forks 64-81 %: owner measured 65 kW (maybe 10-15 % low)
    assert 65 <= 0.17 * Bl / m_fork <= 80, 0.17 * Bl / m_fork
    assert charge_hours(ct, Bt, 0.1 * Bt, 30, 62) >= 30 / 62 - 0.01  # capped by the station
    for car, dep in (("T", 18.0), ("L", 18.0)):  # one plan per car; plan() checks the energy ledger
        p = plan("TEST", "test", car, dep, pts, cum, C, evcs=True, member=False)
        assert p["evcs_kwh_month"] <= A["evcs_allowance_kwh_month"] + 1
        assert p["monthly_total_usd"] >= 0 and p["inbound_hours"] > C / 75
        assert all(s["charger_id"] in ids for s in p["stops"] if s["charger_id"] is not None)
        for s in p["stops"]:  # owner rules for road stops: at most 80 % and 50 kWh, at least 5 min
            assert s["charger_id"] is None or s["charge_minutes"] >= A["min_stop_minutes"], s
        for leg in ("southbound", "northbound"):  # owner: at least 90 min between two stops on one leg
            road = [s for s in p["stops"] if s["leg"] == leg and s["type"] == "charge" and s["charger_id"]]
            for a, b in zip(road, road[1:]):
                assert b["leave_h"] is None or b["arrive_h"] - a["leave_h"] >= A["min_gap_between_stops_h"] - 1e-6, (a, b)
            assert s["type"] == "stay" or s["kwh"] <= A["max_stop_kwh"] + 0.1 or s["charger_id"] is None, s
            assert s["battery_after_pct"] is None or s["battery_after_pct"] <= 80, s
    Bt, _, ct = car_cfg("T")
    assert kwh_in(ct, Bt, 0.3 * Bt, 50, 62, 0.5) == 31.0 and kwh_in(ct, Bt, 0.3 * Bt, 5, 250, 0.5) == 5.0  # 62 kW for 30 min; capped by room
    old = A["stay_charger"]
    for st in WEEKDAY:  # owner: one 30 min session in Corvallis, or none
        A["stay_charger"] = st
        p = plan("TEST", "test", "T", 18.0, pts, cum, C, evcs=True, stay=True)
        stays = [x for x in p["stops"] if x["type"] == "stay"]
        assert len(stays) == (0 if st == "none" else 1), (st, stays)
        assert all(x["charge_minutes"] <= 30 and x["battery_after_pct"] <= 80 for x in stays), stays
    A["stay_charger"] = old
    for n in STOPS:  # owner: exactly n road stops each way; Tuesday early trip: one stop after Portland to 100 %
        A["max_stops_per_leg"] = n
        p = plan("T_TUE", "test", "T", 27.0, pts, cum, C, evcs=True)
        south = [x for x in p["stops"] if x["leg"] == "southbound"]
        assert len(south) == 1 and south[0]["battery_after_pct"] == 100, south
        assert len([x for x in p["stops"] if x["leg"] == "northbound"]) == p["stops_allowed"]["northbound"] == n
    A["max_stops_per_leg"] = A_DEFAULT["max_stops_per_leg"]
    assert RETURN_WINDOW[0] >= 3 * 24 + 12.0  # owner: never leave Corvallis before Thu noon
    assert next(d for d in DEPART_TRIPS if d[0] == "T_TUE")[5][0] >= 27.0  # owner: not before Tue 03:00
    for car, stay in (("T", True), ("L", False)):  # owner: Monday trips there by 23:00
        try:
            plan("TEST", "test", car, 21.5, pts, cum, C, stay=stay)
            raise AssertionError(f"{car} Monday 21:30 cannot be there by 23:00")
        except RuntimeError:
            pass
    summer = plan("TEST", "test", "T", 18.0, pts, cum, C)
    A["season"] = "winter"
    try:
        winter = plan("TEST", "test", "T", 18.0, pts, cum, C)
    finally:
        A["season"] = "summer"
    assert winter["trip_kwh"] > summer["trip_kwh"] * 1.2 and winter["charge_minutes"] > summer["charge_minutes"]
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
