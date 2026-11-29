# juice-heist

GitHub Pages dashboard for EV charging cost on I-5, Seattle to Corvallis. The owner drives a 2021 Tesla Model S and a 2025 F-150 Lightning. Home charging is free (solar). The site is static: GitHub Pages serves the `main` branch root, https://dirkpetersen.github.io/juice-heist/.

## Pages

- `index.html`: map, Tesla prices now, stations the owner named, facts, other stations. Reads `data/prices-now.json`, `data/facts.json`, `data/corridor_map.svg`. Each charger list item has its charger id as HTML id, so `index.html#<id>` opens it.
- `compare.html`: commute plan dashboard. Reads `data/commute-comparison.json`. Each stop links to `index.html#<charger_id>`.
- `data/index.html`: the structure of every JSON file. Update it when a JSON structure changes.

## Data rules

- JSON file names use hyphens, not underscores. Field names and ids use underscores.
- Every charger has one unique string `id`. One id space for all files: Tesla ids from `data/prices-tesla.json`, owner-named ids from `data/extra-stations.json`, `afdc_<number>` from `data/corridor-chargers.json`. Other files refer to chargers by that id (`charger_id`, `station_ids`).
- `data/prices-tesla.json` is the only Tesla pricing file. No screenshot or image references in it.
- Station download keeps only EVCS, EV Connect, IONNA and Walmart (`NETWORKS` in `scripts/filter_corridor.py`). Tesla comes from the pricing file. The two ChargePoint stations in `extra-stations.json` (Lake Oswego, First Alt Corvallis) stay: the owner named them and the commute model uses them.
- Owner figures win over published figures. Do not add "published says otherwise" notes when the owner has confirmed a figure. Current owner figures: EVCS plan $60 a month for 200 kWh ($0.30/kWh), $0.59/kWh after the allowance; Tesla non-members pay 37 % more than members; Lake Oswego 125 kW alone, 62 kW shared.

## Scripts (Python 3 stdlib only)

Each script has a self-test: `python3 scripts/<name>.py --test`.

| Script | Writes | When |
|---|---|---|
| `fetch_afdc.py` | raw AFDC pages in `temp/afdc/` (needs `NREL_API_KEY`) | daily (workflow) |
| `filter_corridor.py` | `data/corridor-chargers.json` | daily (workflow) |
| `analyse_tesla.py` | analysis fields in `data/prices-tesla.json` | after a Tesla price edit |
| `make_map.py` | `data/corridor_map.svg`, `data/prices-now.json` | hourly (workflow) |
| `commute_plan.py` | `data/commute-plans.json` (about 4 min) | after a model or price change |
| `commute_plan.py --compare` | `data/commute-comparison.json` (8 processes, about 2 min) | after a model or price change |

Regenerate all, in this order:

```
for s in analyse_tesla filter_corridor make_map commute_plan; do python3 scripts/$s.py --test || break; done
python3 scripts/analyse_tesla.py && python3 scripts/filter_corridor.py && python3 scripts/make_map.py
python3 scripts/commute_plan.py && python3 scripts/commute_plan.py --compare
```

## Commute model (`scripts/commute_plan.py`)

- Cost of charging only. The car leaves home at 100 %. Model inputs are in the dict `A` at the top of the file. Cars come from `data/vehicles.json`.
- One search for each round trip: chargers along the route, Corvallis, chargers back, home. It tracks time of day (Tesla band prices, Portland rush hour), charge curves and the EVCS allowance.
- `time_valued` planner: money + $20 for each hour of commute time. `money_only`: money only. The self-test checks that money_only is never dearer.
- Monthly mix: Tesla Mon 18:00 trips (Tue and Wed in Corvallis), one Tesla Tue 04:00 trip, 1 or 2 Lightning trips. EVCS $60 buys 200 kWh; the Tesla membership $12.99 applies to the Lightning.
- Rush hour times and speeds are assumptions, not traffic data.

## Workflow

`.github/workflows/update-dashboard.yml`: hourly at :05, every day, but it skips 23:00 to 04:00 Pacific. It rebuilds the map and prices and commits `data/`. The station list downloads daily at 13:00 UTC. The commute files are not rebuilt by the workflow.

## Checks before a push

1. All self-tests pass.
2. Pages load locally: `python3 -m http.server 8765`, then open `index.html`, `compare.html` and `data/index.html`.
3. Headless Chromium for screenshots: `~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell --no-sandbox --screenshot=...`. Install missing system packages with `mom install -y <package>`.
4. Never commit `temp/` (it holds `NREL_API_KEY` and raw downloads).
