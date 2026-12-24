# Energy Demand & Price Analytics Warehouse

A production-quality, reproducible data warehouse for hourly electricity demand, price, and generation-by-fuel analytics.

Built for a Data Analyst interview portfolio, it demonstrates:
- Star-schema dimensional modeling in PostgreSQL
- Idempotent Python ETL with SQLAlchemy
- Production-grade constraints, indexes, and CI
- Analytical SQL using window functions, CTEs, and conditional aggregation

## Problem Statement

An energy analytics consultancy needs a reproducible pipeline to answer weekly analyst questions:
- Is electricity demand trending?
- Where are prices spiking, and what was different in those hours?
- What does the fuel mix look like across markets?

This project ingests hourly data into a PostgreSQL star schema and answers those questions with clean, defensible SQL.

## How it works

```mermaid
flowchart TD
    eia["EIA API<br/>live data, optional key"] --> etl["src/etl.py"]
    sample["Sample data"] --> etl
    etl --> star[("PostgreSQL star schema<br/>demand, prices, fuel mix")]
    star --> queries["SQL queries<br/>trends, spikes, shares"]
    star --> checks["Tests<br/>counts, constraints, repeat runs"]
    queries --> answers["Answers for the weekly report"]
```

## Tech Stack

- Python 3.12+ with pandas, SQLAlchemy 2.x, psycopg2-binary
- PostgreSQL 16 via Docker
- Docker Compose
- GitHub Actions CI

## Data Source

Without a key, the pipeline loads the bundled sample at `data/sample_energy.csv`, so it runs in CI and on any machine without registration.
The sample is **generated, not measured**: `src/generate_sample.py` builds hourly demand, prices and fuel mix for five regions from January to March 2024.
Each region has its own size, price level and fuel mix, with the lowest demand at 05:00 and the highest at 19:00 local time.

With `EIA_API_KEY` set, live demand and generation from the EIA Open Data API v2 replace the sample values for the same hours.
The API has no hourly wholesale prices, so prices always come from the sample.

## Schema

```text
+----------------+         +----------------+         +----------------+
|    dim_time    |         |   dim_region   |         |    dim_fuel    |
|----------------|         |----------------|         |----------------|
| time_id   PK   |<-------<| region_id  PK  |>-------<| fuel_id    PK  |
| ts        UQ   |         | region_code UQ |         | fuel_type  UQ  |
| date           |         | region_name    |         | is_renewable   |
| hour           |         | country        |         | category       |
| day            |         | timezone       |         +----------------+
| month          |         | eia_ba_code    |
| quarter        |         +----------------+
| year           |
| weekday        |
| is_weekend     |
+--------+-------+
         |
         |            +-----------------------+
         |            |  fact_energy_demand   |
         |            |-----------------------|
         +----------->| demand_id        PK   |
                      | time_id          FK   |
                      | region_id        FK   |
                      | demand_mw             |
                      | price_musd_mwh        |
                      +-----------------------+

+----------------+      +-------------------------+
|    dim_time    |      |   fact_generation_mix   |
|----------------|      |-------------------------|
| time_id   PK   |<-----| gen_id             PK   |
+----------------+      | time_id            FK   |
                        | region_id          FK   |
                        | fuel_id            FK   |
                        | generation_mwh          |
                        | share_percent           |
                        +-------------------------+
```

Grain:
- `fact_energy_demand`: one row per (region, hour)
- `fact_generation_mix`: one row per (region, hour, fuel)

## Project Structure

```text
power-market-analytics/
├── docker-compose.yml          # postgres:16 service
├── Makefile                    # up, down, seed, verify, clean
├── pyproject.toml              # ruff, mypy, pytest configuration
├── requirements.txt            # pinned runtime dependencies
├── requirements-dev.txt        # pinned dev dependencies (pytest, ruff, mypy)
├── .env.example                # copy to .env and fill EIA_API_KEY optionally
├── src/
│   ├── schema.sql              # full DDL
│   ├── db.py                   # SQLAlchemy engine factory
│   ├── eia_client.py           # optional EIA API client
│   ├── etl.py                  # idempotent ETL
│   └── generate_sample.py      # deterministic sample CSV generator
├── data/
│   └── sample_energy.csv       # bundled fallback data
├── queries/
│   ├── q01_running_total.sql
│   ├── q02_lag_pct_change.sql
│   ├── q03_top_regions.sql
│   ├── q04_fuel_mix_pivot.sql
│   ├── q05_moving_average.sql
│   ├── q06_price_spikes.sql
│   └── run_all.sh
├── analysis/
│   ├── impact_summary.py
│   └── explore.ipynb
├── tests/
│   └── test_assertions.py
└── .github/workflows/ci.yml
```

## Quick Start

1. Clone or enter the project directory.
2. Copy the environment template:
   ```bash
   cp .env.example .env
   ```
3. (Optional) add an EIA API key to `.env` for live data.
4. Start PostgreSQL and install Python dependencies:
   ```bash
   make up
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
5. Build the schema and load data:
   ```bash
   make seed
   ```
6. Run the analytical queries and CI assertions:
   ```bash
   make verify
   ```

## Makefile Targets

| Target | Description |
|--------|-------------|
| `make up` | Start PostgreSQL container |
| `make down` | Stop PostgreSQL container |
| `make wait-db` | Wait for PostgreSQL to be healthy |
| `make schema` | Apply `src/schema.sql` |
| `make seed` | Start DB, apply schema, and run ETL |
| `make verify` | Run queries and CI assertions |
| `make clean` | Remove containers, volumes, and outputs |

## Idempotency Proof

The ETL uses natural-key `UNIQUE` constraints and `INSERT ... ON CONFLICT DO UPDATE`.
Re-running `make seed` does not create duplicates.

Note: `make seed` re-applies `src/schema.sql`, which drops and recreates the
tables, so the unchanged counts after a re-seed are expected. The meaningful
proof is at the ETL level: `test_etl_idempotent` runs `src/etl.py` a second
time against the same schema and asserts that every row count is unchanged.

Real output after two consecutive runs:

```text
fact_energy_demand   : 10800   # first run
fact_generation_mix  : 75600   # first run

fact_energy_demand   : 10800   # second run, no change
fact_generation_mix  : 75600   # second run, no change
```

## Sample Analytical Queries

### 1. Running total of hourly demand per region

See `queries/q01_running_total.sql`:

```sql
SELECT
    dr.region_code,
    dt.ts,
    fed.demand_mw,
    SUM(fed.demand_mw) OVER (
        PARTITION BY fed.region_id
        ORDER BY dt.ts
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    ) AS cumulative_demand_mw
FROM fact_energy_demand fed
JOIN dim_time dt ON dt.time_id = fed.time_id
JOIN dim_region dr ON dr.region_id = fed.region_id
ORDER BY dr.region_code, dt.ts
LIMIT 20;
```

### 2. Hour-over-hour price percentage change

See `queries/q02_lag_pct_change.sql`:

```sql
WITH price_lag AS (
    SELECT
        dr.region_code,
        dt.ts,
        fed.price_musd_mwh,
        LAG(fed.price_musd_mwh) OVER (
            PARTITION BY fed.region_id
            ORDER BY dt.ts
        ) AS prev_price_musd_mwh
    FROM fact_energy_demand fed
    JOIN dim_time dt ON dt.time_id = fed.time_id
    JOIN dim_region dr ON dr.region_id = fed.region_id
)
SELECT
    region_code,
    ts,
    ROUND(price_musd_mwh::numeric, 2) AS price_musd_mwh,
    ROUND(COALESCE(prev_price_musd_mwh, price_musd_mwh)::numeric, 2) AS prev_price_musd_mwh,
    ROUND(
        100.0 * (price_musd_mwh - COALESCE(prev_price_musd_mwh, price_musd_mwh))
        / NULLIF(COALESCE(prev_price_musd_mwh, price_musd_mwh), 0)
    , 2) AS price_pct_change
FROM price_lag
ORDER BY region_code, ts
LIMIT 20;
```

### 3. Top-3 regions by average peak-hour demand per quarter

Peak hours are 17:00-21:00 on the clock of each region.
See `queries/q03_top_regions.sql`:

```sql
WITH peak_hour_demand AS (
    SELECT
        dr.region_id,
        dr.region_code,
        dt.year,
        dt.quarter,
        fed.demand_mw
    FROM fact_energy_demand fed
    JOIN dim_time dt ON dt.time_id = fed.time_id
    JOIN dim_region dr ON dr.region_id = fed.region_id
    WHERE EXTRACT(HOUR FROM dt.ts AT TIME ZONE dr.timezone) BETWEEN 17 AND 21
),
avg_peak AS (
    SELECT
        region_code,
        year,
        quarter,
        ROUND(AVG(demand_mw)::numeric, 2) AS avg_peak_demand_mw
    FROM peak_hour_demand
    GROUP BY region_code, year, quarter
),
ranked AS (
    SELECT
        *,
        RANK() OVER (
            PARTITION BY year, quarter
            ORDER BY avg_peak_demand_mw DESC
        ) AS rnk
    FROM avg_peak
)
SELECT
    year,
    quarter,
    region_code,
    avg_peak_demand_mw,
    rnk
FROM ranked
WHERE rnk <= 3
ORDER BY year, quarter, rnk;
```

### 4. Fuel mix pivot by region and quarter

See `queries/q04_fuel_mix_pivot.sql`:

```sql
WITH regional_quarterly_generation AS (
    SELECT
        dr.region_code,
        dt.year,
        dt.quarter,
        df.fuel_type,
        fgm.generation_mwh
    FROM fact_generation_mix fgm
    JOIN dim_time dt ON dt.time_id = fgm.time_id
    JOIN dim_region dr ON dr.region_id = fgm.region_id
    JOIN dim_fuel df ON df.fuel_id = fgm.fuel_id
)
SELECT
    region_code,
    year,
    quarter,
    ROUND(SUM(generation_mwh)::numeric, 2) AS total_generation_mwh,
    ROUND(100.0 * SUM(generation_mwh) FILTER (WHERE fuel_type = 'Coal')
        / NULLIF(SUM(generation_mwh), 0), 2) AS coal_pct,
    ROUND(100.0 * SUM(generation_mwh) FILTER (WHERE fuel_type = 'Natural Gas')
        / NULLIF(SUM(generation_mwh), 0), 2) AS natural_gas_pct,
    ROUND(100.0 * SUM(generation_mwh) FILTER (WHERE fuel_type = 'Nuclear')
        / NULLIF(SUM(generation_mwh), 0), 2) AS nuclear_pct,
    ROUND(100.0 * SUM(generation_mwh) FILTER (WHERE fuel_type = 'Hydro')
        / NULLIF(SUM(generation_mwh), 0), 2) AS hydro_pct,
    ROUND(100.0 * SUM(generation_mwh) FILTER (WHERE fuel_type = 'Wind')
        / NULLIF(SUM(generation_mwh), 0), 2) AS wind_pct,
    ROUND(100.0 * SUM(generation_mwh) FILTER (WHERE fuel_type = 'Solar')
        / NULLIF(SUM(generation_mwh), 0), 2) AS solar_pct,
    ROUND(100.0 * SUM(generation_mwh) FILTER (WHERE fuel_type = 'Other')
        / NULLIF(SUM(generation_mwh), 0), 2) AS other_pct
FROM regional_quarterly_generation
GROUP BY region_code, year, quarter
ORDER BY region_code, year, quarter;
```

### 5. 24-hour moving average of demand

See `queries/q05_moving_average.sql`:

```sql
WITH ma AS (
    SELECT
        dr.region_code,
        dt.ts,
        fed.demand_mw,
        AVG(fed.demand_mw) OVER (
            PARTITION BY fed.region_id
            ORDER BY dt.ts
            ROWS BETWEEN 23 PRECEDING AND CURRENT ROW
        ) AS demand_ma_24h
    FROM fact_energy_demand fed
    JOIN dim_time dt ON dt.time_id = fed.time_id
    JOIN dim_region dr ON dr.region_id = fed.region_id
)
SELECT
    region_code,
    ts,
    ROUND(demand_mw::numeric, 2) AS demand_mw,
    ROUND(demand_ma_24h::numeric, 2) AS demand_ma_24h
FROM ma
WHERE ts >= (SELECT MIN(ts) FROM dim_time) + INTERVAL '23 hours'
ORDER BY region_code, ts
LIMIT 20;
```

### 6. Price spikes and what was different

A spike is a price of at least three times the usual price of that region at that hour of the day.
The last two columns show whether demand was higher or wind weaker than usual.
See `queries/q06_price_spikes.sql`:

```sql
WITH hourly AS (
    SELECT
        fed.region_id,
        dr.region_code,
        dt.ts AT TIME ZONE dr.timezone AS local_time,
        EXTRACT(HOUR FROM dt.ts AT TIME ZONE dr.timezone)::int AS local_hour,
        fed.demand_mw,
        fed.price_musd_mwh,
        wind.share_percent AS wind_share
    FROM fact_energy_demand fed
    JOIN dim_time dt ON dt.time_id = fed.time_id
    JOIN dim_region dr ON dr.region_id = fed.region_id
    LEFT JOIN fact_generation_mix wind
        ON wind.time_id = fed.time_id
        AND wind.region_id = fed.region_id
        AND wind.fuel_id = (SELECT fuel_id FROM dim_fuel WHERE fuel_type = 'Wind')
),
usual AS (
    SELECT
        region_id,
        local_hour,
        PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY price_musd_mwh) AS price,
        AVG(demand_mw) AS demand,
        AVG(wind_share) AS wind_share
    FROM hourly
    GROUP BY region_id, local_hour
)
SELECT
    h.region_code,
    h.local_time,
    ROUND(h.price_musd_mwh::numeric, 2) AS price_musd_mwh,
    ROUND(u.price::numeric, 2) AS usual_price,
    ROUND((h.price_musd_mwh / u.price)::numeric, 1) AS times_usual,
    ROUND((100.0 * (h.demand_mw / u.demand - 1))::numeric, 1) AS demand_vs_usual_pct,
    ROUND((h.wind_share - u.wind_share)::numeric, 1) AS wind_vs_usual_points
FROM hourly h
JOIN usual u ON u.region_id = h.region_id AND u.local_hour = h.local_hour
WHERE u.price > 0 AND h.price_musd_mwh >= 3 * u.price
ORDER BY h.price_musd_mwh / u.price DESC, h.region_code, h.local_time
LIMIT 20;
```

## Key Finding

```text
[FINDING 1] ERCOT peak-hour prices (17:00-21:00 local time) averaged $45.85/MWh vs off-peak (00:00-06:00) $41.71/MWh -- a 9.9% premium.
```

The premium follows the higher demand of the early evening.
It describes the generated sample, not the real Texas market.

## Real Query Outputs

Captured from a clean `make clean && make up && make seed && make verify` run.

### Q1 - Running total of hourly demand (excerpt)

```text
 region_code |           ts           | demand_mw | cumulative_demand_mw
-------------+------------------------+-----------+----------------------
 CISO        | 2024-01-01 00:00:00+00 |  43792.13 |             43792.13
 CISO        | 2024-01-01 01:00:00+00 |  44070.03 |             87862.16
 CISO        | 2024-01-01 02:00:00+00 |  44965.94 |            132828.10
 CISO        | 2024-01-01 03:00:00+00 |  46156.85 |            178984.95
 CISO        | 2024-01-01 04:00:00+00 |  44651.85 |            223636.80
 CISO        | 2024-01-01 05:00:00+00 |  44257.06 |            267893.86
```

### Q2 - Hour-over-hour price percentage change (excerpt)

```text
 region_code |           ts           | price_musd_mwh | prev_price_musd_mwh | price_pct_change
-------------+------------------------+----------------+---------------------+------------------
 CISO        | 2024-01-01 00:00:00+00 |          33.85 |               33.85 |             0.00
 CISO        | 2024-01-01 01:00:00+00 |          45.23 |               33.85 |            33.60
 CISO        | 2024-01-01 02:00:00+00 |          20.01 |               45.23 |           -55.77
```

### Q3 - Top-3 regions by average peak-hour demand per quarter

```text
 year | quarter | region_code | avg_peak_demand_mw | rnk
------+---------+-------------+--------------------+-----
 2024 |       1 | PJM         |          139695.82 |   1
 2024 |       1 | MISO        |           86375.30 |   2
 2024 |       1 | ERCO        |           71868.48 |   3
```

### Q4 - Fuel mix pivot by region and quarter

```text
 region_code | year | quarter | total_generation_mwh | coal_pct | natural_gas_pct | nuclear_pct | hydro_pct | wind_pct | solar_pct | other_pct
-------------+------+---------+----------------------+----------+-----------------+-------------+-----------+----------+-----------+-----------
 CISO        | 2024 |       1 |          84108364.47 |     3.40 |           35.60 |       10.45 |     15.44 |    13.83 |      7.38 |     13.90
 ERCO        | 2024 |       1 |         125676609.86 |    12.34 |           45.27 |        8.45 |      2.00 |    25.89 |      2.87 |      3.17
 MISO        | 2024 |       1 |         151041004.28 |    22.02 |           37.59 |       10.27 |      4.87 |    20.07 |      1.07 |      4.12
 NYIS        | 2024 |       1 |          50417511.95 |     4.03 |           35.82 |       18.59 |     19.63 |    10.19 |      1.43 |     10.31
 PJM         | 2024 |       1 |         244015743.28 |    18.03 |           39.87 |       20.59 |      3.91 |    12.07 |      1.42 |      4.10
```

### Q5 - 24-hour moving average of demand (excerpt)

```text
 region_code |           ts           | demand_mw | demand_ma_24h
-------------+------------------------+-----------+---------------
 CISO        | 2024-01-01 23:00:00+00 |  44924.22 |      37774.74
 CISO        | 2024-01-02 00:00:00+00 |  46876.22 |      37903.25
 CISO        | 2024-01-02 01:00:00+00 |  48179.47 |      38074.47
 CISO        | 2024-01-02 02:00:00+00 |  49287.59 |      38254.54
 CISO        | 2024-01-02 03:00:00+00 |  48213.80 |      38340.25
```

### Q6 - Price spikes (excerpt)

```text
 region_code |     local_time      | price_musd_mwh | usual_price | times_usual | demand_vs_usual_pct | wind_vs_usual_points
-------------+---------------------+----------------+-------------+-------------+---------------------+----------------------
 PJM         | 2024-02-03 12:00:00 |         295.99 |       33.18 |         8.9 |                -3.2 |                  2.2
 MISO        | 2024-03-06 00:00:00 |         244.92 |       29.98 |         8.2 |                -7.8 |                 -1.5
 PJM         | 2024-01-27 14:00:00 |         295.99 |       37.51 |         7.9 |                -6.0 |                 -0.4
 CISO        | 2024-02-15 00:00:00 |         346.48 |       44.46 |         7.8 |                -1.3 |                  5.5
 MISO        | 2024-01-29 04:00:00 |         233.89 |       30.09 |         7.8 |                 8.5 |                -13.2
 PJM         | 2024-02-17 15:00:00 |         295.99 |       38.25 |         7.7 |                -7.0 |                  0.8
```

Demand and wind show no pattern in these hours, because the generator puts its spikes at random hours.

## CI

GitHub Actions runs on every push:
1. Spins up a PostgreSQL 16 service container.
2. Lints with Ruff and type-checks `src/` with mypy.
3. Applies `src/schema.sql`.
4. Runs `src/etl.py`.
5. Executes all six queries via `queries/run_all.sh`.
6. Runs the test suite with `pytest tests/ -v` to verify counts, constraints,
   idempotency, the peak-hour and price-spike queries against a separate
   calculation in pandas, and the ETL's pure transforms (shares, calendar,
   cleaning, EIA overlay).

## License

MIT, see [LICENSE](LICENSE).
