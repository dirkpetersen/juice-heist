# juice-heist

GitHub Pages dashboard for EV charging cost on I-5, Seattle to Corvallis. The owner drives a 2021 Tesla Model S and a 2025 F-150 Lightning. Home charging is free (solar). The site is static: GitHub Pages serves the `main` branch root, https://dirkpetersen.github.io/juice-heist/.

## Pages

- `index.html`: map (inlined SVG, hover or tap a circle for details), Tesla prices now, stations the owner named, facts, other stations. Reads `data/prices-now.json`, `data/facts.json`, `data/corridor_map.svg`. Each charger list item has its charger id as HTML id, so `index.html#<id>` opens it.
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
| `fetch_traffic.py` | `data/traffic-tomtom.json` (needs `TOMTOM_KEY`, env or `temp/TOMTOM_KEY`; about 450 requests; refuses more than 600) | weekly (workflow), before `commute_plan.py` |
| `filter_corridor.py` | `data/corridor-chargers.json` | daily (workflow) |
| `analyse_tesla.py` | analysis fields in `data/prices-tesla.json` | after a Tesla price edit |
| `make_map.py` | `data/corridor_map.svg` (circles spread so none overlaps, `<title>` per circle), `data/prices-now.json` | hourly (workflow) |
| `commute_plan.py` | `data/commute-plans.json` (about 4 min) | after a model or price change |
| `commute_plan.py --compare` | `data/commute-comparison.json` (108 scenarios + departure sweep, about 3 min) | after a model or price change |

Regenerate all, in this order:

```
for s in analyse_tesla filter_corridor make_map commute_plan; do python3 scripts/$s.py --test || break; done
python3 scripts/analyse_tesla.py && python3 scripts/filter_corridor.py && python3 scripts/make_map.py
python3 scripts/commute_plan.py --compare && python3 scripts/commute_plan.py
```

## Commute model (`scripts/commute_plan.py`)

- Cost of charging only. The car leaves home at 100 %; the Lightning tops up to 100 % at the Corvallis campground. Owner rule for road stops: at most 80 % (`max_soc_frac`) and at most 50 kWh at one stop (`max_stop_kwh`), because bigger sessions slow down. The self-test checks both. Exception (owner): the Tesla Tuesday early trip stops once going south, after Portland, and charges to 100 % to sleep (`sleep` in `search`). Road stops are at least 10 kWh (`min_stop_kwh`) and at least 5 min (`min_stop_minutes`, owner). With 2 stops on one leg, at least 90 min from leaving the first to arriving at the second (`min_gap_between_stops_h`, owner). Option `max_stops_per_leg` (scenario dimension `stops_per_leg`): exactly 1 or 2 road stops each way; when not possible, `plan` uses the nearest other count and reports `stops_allowed`. Model inputs are in the dict `A` at the top of the file. Cars come from `data/vehicles.json`; the charge curves are fitted to the owner's own charge data (Tesla: follows the fastest owner stops, 1.2 times the published curve, because some stops were at slow chargers; Lightning: steep drop at 75 %), and the self-test checks them against it.
- One search for each round trip: chargers along the route, Corvallis, chargers back, home. It tracks time of day (Tesla band prices, traffic), charge curves and the EVCS allowance.
- The search picks the cheapest charging plan, with internal weights (`value_of_time_usd_h`, `traffic_extra_usd_h`, `stop_weight_usd`) that make it prefer short trips. The weights are not costs and are not shown (owner: no "$20 an hour" on the site).
- Season (scenario dimension `season`): winter multiplies kWh per mile by `winter_energy_factor` (1.25) and the charge curve by `winter_charge_factor` (0.85), in `car_cfg`. Both ASSUMED, not measured. The departure sweep uses summer. In winter the Tesla cannot get past Portland above the reserve, so the Tuesday trip has no sleep stop and uses normal stops (`sleep_stop` false in the trip).
- Monthly mix: Tesla Monday trips (Tue and Wed in Corvallis; owner: one 30 min fast charge there, `stay_session_h`, or none: `weekday_charging` = `albany_tesla`, `corvallis_chargepoint` or `none`), one Tesla Tuesday early trip, 0, 1 or 2 Lightning trips. Each trip uses its best departure times from the sweep below (owner: shortest trip). Without a sweep the usual times apply (Mon 18:00, Tue 04:00, Thu 14:00). EVCS $60 buys 200 kWh; the Tesla membership $12.99 applies to the Lightning.
- `--compare` also tries every departure time (every 30 min) for each trip type and direction (`departure_times`, shown as "When to leave" on compare.html). Best = shortest trip; within 5 min, cheapest charging. Owner: never leave Corvallis before Thu 12:00 (`RETURN_WINDOW`, meeting until noon); home by Thu 22:00 (`latest_arrival_h`). Tesla Monday trip at Albany by Mon 23:00 (`tesla_monday_albany_by_h`); Lightning Monday trip in Corvallis by Mon 23:00 (`lightning_corvallis_by_h`); Tesla Tuesday trip never leaves before Tue 03:00 (`DEPART_TRIPS` window). The best times come from one base scenario; when a slower scenario misses a deadline, `plan_trip` moves one or both ends earlier in 30 min steps. The sweep runs first, then the scenarios use the best times. Plain `commute_plan.py` reads the best times from `commute-comparison.json`, so run `--compare` first. `_depart` resets `A` first, because pool workers keep settings from earlier scenario tasks.
- Traffic: with `data/traffic-tomtom.json`, each of 5 route sections takes the TomTom predicted time for the moment the car enters it (`A["traffic_source"] = "tomtom"`). Outside the fetched windows the no-traffic time applies. Without the file the model falls back to assumed Portland rush windows. "Rush" for waiting at a charger = Portland delay above `rush_delay_min`.

## Workflow

`.github/workflows/update-dashboard.yml`: hourly at :05, day and night (owner: no night pause). The site shows times on the 12-hour clock ("11 pm"), owner wish; `clock()` in `commute_plan.py`. It rebuilds the map and prices and commits `data/`. The station list downloads daily at 13:00 UTC. Weekly only (Sunday 14:30 UTC) it downloads TomTom traffic and rebuilds both commute files. Stay in the TomTom free tier (2,500 requests a day): no extra schedules, do not run `fetch_traffic.py` more than a few times a day. Secrets: `NREL_API_KEY`, `TOMTOM_KEY`.

`index.html` shows a red warning when `prices-now.json` is more than 2 hours old (the hourly update has stopped).

## Checks before a push

1. All self-tests pass.
2. Pages load locally: `python3 -m http.server 8765`, then open `index.html`, `compare.html` and `data/index.html`.
3. Headless Chromium for screenshots: `~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell --no-sandbox --screenshot=...`. Install missing system packages with `mom install -y <package>`.
4. Never commit `temp/` (it holds `NREL_API_KEY`, `TOMTOM_KEY` and raw downloads).
