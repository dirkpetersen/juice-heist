"""Add the price analysis to data/pricing-tesla.json, the one Tesla pricing file (primary key: id).
Per site: min, max and banded or flat. Top level: min, median and max across sites for each hour.

Run: python3 scripts/analyse_tesla.py
Self-check: python3 scripts/analyse_tesla.py --test
"""
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRICING = ROOT / "data" / "pricing-tesla.json"


def price_at(site, hour):
    """Return the per-kWh price of a site at a clock hour (0-23)."""
    if "flat_usd_per_kwh" in site:
        return site["flat_usd_per_kwh"]
    for band in site["bands"]:
        start, end = band["from"], band["to"]
        inside = (start <= hour < end) if start < end else (hour >= start or hour < end)
        if inside:
            return band["usd_per_kwh"]
    raise ValueError(f"{site['id']}: no band covers hour {hour}")


def analyse(data):
    sites = data["sites"]
    per_hour = []
    for h in range(24):
        prices = [price_at(s, h) for s in sites]
        per_hour.append({
            "hour": h,
            "min": min(prices),
            "median": round(statistics.median(prices), 3),
            "max": max(prices),
        })
    for s in sites:
        prices = [price_at(s, h) for h in range(24)]
        s.update(min_usd_per_kwh=min(prices), max_usd_per_kwh=max(prices),
                 time_of_day_pricing="flat" if "flat_usd_per_kwh" in s else "banded")
    lowest = min(r["median"] for r in per_hour)
    highest = max(r["median"] for r in per_hour)
    data["analysis"] = {
        "method": "For each clock hour, the price of every site was read, then min, median and max were taken across the sites.",
        "site_count": len(sites),
        "banded_site_count": sum(1 for s in sites if "bands" in s),
        "flat_site_count": sum(1 for s in sites if "flat_usd_per_kwh" in s),
        "cheapest_hours_by_median": [r["hour"] for r in per_hour if r["median"] == lowest],
        "most_expensive_hours_by_median": [r["hour"] for r in per_hour if r["median"] == highest],
        "median_range_usd_per_kwh": [lowest, highest],
        "per_hour": per_hour,
    }
    return data


def self_test():
    site = {"id": "t", "max_kw": 1, "bands": [
        {"from": 4, "to": 9, "usd_per_kwh": 0.1},
        {"from": 9, "to": 20, "usd_per_kwh": 0.3},
        {"from": 20, "to": 4, "usd_per_kwh": 0.2},
    ]}
    assert price_at(site, 4) == 0.1 and price_at(site, 8) == 0.1
    assert price_at(site, 9) == 0.3  # 9 starts the next band
    assert price_at(site, 23) == 0.2 and price_at(site, 2) == 0.2  # wraps past midnight
    flat = {"id": "f", "max_kw": 1, "flat_usd_per_kwh": 0.42}
    assert all(price_at(flat, h) == 0.42 for h in range(24))
    print("self-test passed")


if __name__ == "__main__":
    if "--test" in sys.argv:
        self_test()
        sys.exit(0)
    data = analyse(json.loads(PRICING.read_text()))
    ids = [s["id"] for s in data["sites"]]
    assert len(ids) == len(set(ids)), "duplicate site id"
    PRICING.write_text(json.dumps(data, indent=2) + "\n")
    print(f"wrote {PRICING}")
