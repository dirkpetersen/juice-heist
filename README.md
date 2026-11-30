# juice-heist

Control EV charging costs in the Pacific Northwest: I-5 from Seattle to Corvallis.

Live site: https://dirkpetersen.github.io/juice-heist/

| Page | What it shows |
|---|---|
| [index.html](https://dirkpetersen.github.io/juice-heist/) | Map of the route (hover or tap a circle for details) with Tesla prices for the current hour, stations you named, facts and checks, other DC fast chargers. Link to one charger: `index.html#<charger id>`. |
| [compare.html](https://dirkpetersen.github.io/juice-heist/compare.html) | Commute plan dashboard: monthly charging cost and commute time for each subscription option (none, EVCS plan, Tesla membership, both), in 108 scenarios (0, 1 or 2 truck trips; one 30 min Tesla fast charge in Corvallis, or none; 1 or 2 charge stops each way). Shows the departure times and, at every fast charger, the minutes, kWh and battery level, and the best time to leave Seattle and Corvallis for each trip type. |
| [data/index.html](https://dirkpetersen.github.io/juice-heist/data/index.html) | Structure of every JSON data file, and how the files link by charger id. |

## Data

All data is public JSON in `data/`. File names use hyphens. Every charger has one unique `id`, the same in all files:

- `prices-tesla.json`: Tesla Supercharger prices by time of day (the one Tesla pricing file).
- `extra-stations.json`: stations you named (Lake Oswego and First Alt Corvallis ChargePoint, Cowlitz Crossing EVCS).
- `corridor-chargers.json`: EVCS, EV Connect, IONNA and Walmart DC fast chargers near I-5, from the US AFDC list.
- `prices-now.json`, `corridor_map.svg`: prices and map for the current hour.
- `vehicles.json`: the Tesla Model S and the F-150 Lightning.
- `commute-comparison.json`, `commute-plans.json`: results of the commute model.
- `facts.json`, `i5-route.json`: fact checks; the driving route.

## Updates

A GitHub Actions workflow rebuilds the map and prices every hour, every day, but not from 23:00 to 04:00 Pacific. It downloads the station list once a day. The commute files are rebuilt by hand:

```
python3 scripts/commute_plan.py --compare  # data/commute-comparison.json (first: finds the best departure times)
python3 scripts/commute_plan.py            # data/commute-plans.json
```

The scripts use only the Python 3 standard library. Each has a self-test: `python3 scripts/<name>.py --test`. See `CLAUDE.md` for the full rebuild order and the data rules.

## Main assumptions

Charging cost only. Home charging is free (solar), and each trip starts at 100 %. The Lightning tops up to 100 % at the Corvallis campground. Road stops last at least 5 min, two stops on one leg are at least 90 min apart, charge to 80 % at most and add at most 50 kWh, except the Tuesday early trip: one stop after Portland to 100 %, to sleep. EVCS plan: $60 a month for 200 kWh ($0.30 per kWh), then $0.59 per kWh. Tesla non-members pay 37 % more than members. Drive times come from TomTom predicted traffic (past traffic, not live), for 5 parts of I-5, every 30 minutes; `scripts/fetch_traffic.py` downloads them weekly. Each trip leaves at its best time: the shortest trip with that traffic, within the owner's limits (Monday trips there by 23:00, Tuesday trip not before 03:00, leave Corvallis Thursday 12:00 or later, home by 22:00).
