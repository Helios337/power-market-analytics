"""One-off helper to generate explore.ipynb from a cell list."""
from __future__ import annotations

import json
from pathlib import Path

NOTEBOOK_PATH = Path(__file__).resolve().parent / "explore.ipynb"

CELLS = [
    {
        "cell_type": "markdown",
        "metadata": {},
        "source": [
            "# Energy Demand & Price Analytics - Deep Dive\n",
            "\n",
            "This notebook connects directly to the warehouse and explores demand, price, and fuel-mix patterns across five U.S. balancing authorities."
        ],
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [
            "import sys\n",
            "from pathlib import Path\n",
            "sys.path.insert(0, str(Path.cwd().parent / 'src'))\n",
            "\n",
            "import pandas as pd\n",
            "import matplotlib.pyplot as plt\n",
            "import seaborn as sns\n",
            "from db import get_engine\n",
            "\n",
            "plt.style.use('seaborn-v0_8-whitegrid')\n",
            "sns.set_palette('tab10')\n",
            "\n",
            "engine = get_engine()\n",
            "print('Connected to warehouse')"
        ],
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [
            "# Load the two fact tables joined to dimensions\n",
            "demand_sql = '''\n",
            "SELECT dr.region_code, dt.ts, dt.weekday, dt.is_weekend,\n",
            "       EXTRACT(HOUR FROM dt.ts AT TIME ZONE dr.timezone)::int AS local_hour,\n",
            "       fed.demand_mw, fed.price_musd_mwh\n",
            "FROM fact_energy_demand fed\n",
            "JOIN dim_time dt ON dt.time_id = fed.time_id\n",
            "JOIN dim_region dr ON dr.region_id = fed.region_id\n",
            "'''\n",
            "demand = pd.read_sql(demand_sql, engine, parse_dates=['ts'])\n",
            "\n",
            "gen_sql = '''\n",
            "SELECT dr.region_code, dt.ts, df.fuel_type,\n",
            "       EXTRACT(HOUR FROM dt.ts AT TIME ZONE dr.timezone)::int AS local_hour,\n",
            "       fgm.generation_mwh, fgm.share_percent\n",
            "FROM fact_generation_mix fgm\n",
            "JOIN dim_time dt ON dt.time_id = fgm.time_id\n",
            "JOIN dim_region dr ON dr.region_id = fgm.region_id\n",
            "JOIN dim_fuel df ON df.fuel_id = fgm.fuel_id\n",
            "'''\n",
            "generation = pd.read_sql(gen_sql, engine, parse_dates=['ts'])\n",
            "\n",
            "print(f'Demand rows: {len(demand):,}')\n",
            "print(f'Generation rows: {len(generation):,}')"
        ],
    },
    {
        "cell_type": "markdown",
        "metadata": {},
        "source": ["## 1. Average daily demand profile by region"],
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [
            "profile = demand.groupby(['region_code', 'local_hour'])['demand_mw'].mean().reset_index()\n",
            "pivot = profile.pivot(index='local_hour', columns='region_code', values='demand_mw')\n",
            "\n",
            "fig, ax = plt.subplots(figsize=(10, 5))\n",
            "pivot.plot(ax=ax, linewidth=2)\n",
            "ax.set_title('Average Daily Demand Profile by Region')\n",
            "ax.set_xlabel('Hour of Day (local time)')\n",
            "ax.set_ylabel('Demand (MW)')\n",
            "ax.legend(title='Region', loc='upper left', bbox_to_anchor=(1, 1))\n",
            "plt.tight_layout()\n",
            "plt.show()"
        ],
    },
    {
        "cell_type": "markdown",
        "metadata": {},
        "source": ["## 2. Price heatmap by region and hour"],
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [
            "price_pivot = demand.groupby(['region_code', 'local_hour'])['price_musd_mwh'].mean().unstack()\n",
            "\n",
            "fig, ax = plt.subplots(figsize=(12, 5))\n",
            "sns.heatmap(price_pivot, cmap='YlOrRd', annot=False, fmt='.1f', ax=ax)\n",
            "ax.set_title('Average Price ($/MWh) by Region and Hour')\n",
            "ax.set_xlabel('Hour of Day (local time)')\n",
            "ax.set_ylabel('Region')\n",
            "plt.tight_layout()\n",
            "plt.show()"
        ],
    },
    {
        "cell_type": "markdown",
        "metadata": {},
        "source": ["## 3. Generation mix stacked area (ERCOT sample week)"],
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [
            "ercot_week = generation[(generation['region_code'] == 'ERCO') &\n",
            "                        (generation['ts'] >= '2024-01-15') &\n",
            "                        (generation['ts'] < '2024-01-22')]\n",
            "mix = ercot_week.pivot(index='ts', columns='fuel_type', values='generation_mwh').fillna(0)\n",
            "\n",
            "fig, ax = plt.subplots(figsize=(12, 5))\n",
            "ax.stackplot(mix.index, mix.T, labels=mix.columns, alpha=0.85)\n",
            "ax.set_title('ERCOT Generation Mix - Sample Week (Jan 15-21, 2024)')\n",
            "ax.set_xlabel('Timestamp (UTC)')\n",
            "ax.set_ylabel('Generation (MWh)')\n",
            "ax.legend(loc='upper left', bbox_to_anchor=(1, 1), reverse=True)\n",
            "plt.tight_layout()\n",
            "plt.show()"
        ],
    },
    {
        "cell_type": "markdown",
        "metadata": {},
        "source": ["## 4. 24-hour moving average vs raw demand (PJM)"],
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [
            "pjm = demand[demand['region_code'] == 'PJM'].sort_values('ts').copy()\n",
            "pjm['demand_ma_24h'] = pjm['demand_mw'].rolling(window=24, min_periods=24).mean()\n",
            "\n",
            "fig, ax = plt.subplots(figsize=(12, 5))\n",
            "ax.plot(pjm['ts'], pjm['demand_mw'], label='Raw Demand', alpha=0.5)\n",
            "ax.plot(pjm['ts'], pjm['demand_ma_24h'], label='24h Moving Average', linewidth=2)\n",
            "ax.set_title('PJM Hourly Demand vs 24-Hour Moving Average')\n",
            "ax.set_xlabel('Timestamp (UTC)')\n",
            "ax.set_ylabel('Demand (MW)')\n",
            "ax.legend()\n",
            "plt.tight_layout()\n",
            "plt.show()"
        ],
    },
    {
        "cell_type": "markdown",
        "metadata": {},
        "source": ["## 5. Price spike timeline (top 1% prices per region)"],
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [
            "thresholds = demand.groupby('region_code')['price_musd_mwh'].transform(lambda x: x.quantile(0.99))\n",
            "spikes = demand[demand['price_musd_mwh'] >= thresholds]\n",
            "\n",
            "fig, ax = plt.subplots(figsize=(12, 5))\n",
            "for region, group in spikes.groupby('region_code'):\n",
            "    ax.scatter(group['ts'], group['price_musd_mwh'], label=region, s=15, alpha=0.7)\n",
            "ax.set_title('Top 1% Price Hours by Region')\n",
            "ax.set_xlabel('Timestamp (UTC)')\n",
            "ax.set_ylabel('Price ($/MWh)')\n",
            "ax.legend(title='Region', loc='upper left', bbox_to_anchor=(1, 1))\n",
            "plt.tight_layout()\n",
            "plt.show()"
        ],
    },
    {
        "cell_type": "markdown",
        "metadata": {},
        "source": ["## 6. Renewable fuel-mix heatmap (solar + wind share by region and hour)"],
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [
            "renew = generation[generation['fuel_type'].isin(['Solar', 'Wind'])]\n",
            "renew_mix = renew.groupby(['region_code', 'local_hour'])['share_percent'].sum().unstack()\n",
            "\n",
            "fig, ax = plt.subplots(figsize=(12, 5))\n",
            "sns.heatmap(renew_mix, cmap='Greens', annot=False, fmt='.1f', ax=ax)\n",
            "ax.set_title('Solar + Wind Share (%) by Region and Hour')\n",
            "ax.set_xlabel('Hour of Day (local time)')\n",
            "ax.set_ylabel('Region')\n",
            "plt.tight_layout()\n",
            "plt.show()"
        ],
    },
]

NOTEBOOK = {
    "cells": CELLS,
    "metadata": {
        "kernelspec": {
            "display_name": "Python 3",
            "language": "python",
            "name": "python3",
        },
        "language_info": {
            "name": "python",
            "version": "3.12.0",
        },
    },
    "nbformat": 4,
    "nbformat_minor": 4,
}

if __name__ == "__main__":
    NOTEBOOK_PATH.write_text(json.dumps(NOTEBOOK, indent=2))
    print(f"Wrote {NOTEBOOK_PATH}")
