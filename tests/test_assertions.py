"""
CI-style assertions for the warehouse.

Run with pytest after `make seed`:
    pytest tests/ -v

Verifies row counts, constraints, query outputs, and ETL idempotency.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from db import get_engine
import eia_client
import etl
import generate_sample

EXPECTED = {
    "dim_time": 2160,
    "dim_region": 5,
    "dim_fuel": 7,
    "fact_energy_demand": 10_800,
    "fact_generation_mix": 75_600,
}


def _count(table: str) -> int:
    engine = get_engine()
    with engine.connect() as conn:
        return conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one()


def _local(times: pd.Series, region_code: str) -> pd.Series:
    """The time on the clock of a region, without a zone."""
    zone = generate_sample.REGIONS[region_code]["timezone"]
    return times.dt.tz_convert(zone).dt.tz_localize(None)


def _facts() -> pd.DataFrame:
    """Demand, price and wind share for every region and hour, read without the analytical SQL."""
    sql = """
        SELECT dr.region_code, dt.ts, fed.demand_mw::float, fed.price_musd_mwh::float,
               fgm.share_percent::float AS wind
        FROM fact_energy_demand fed
        JOIN dim_time dt USING (time_id)
        JOIN dim_region dr USING (region_id)
        JOIN fact_generation_mix fgm USING (time_id, region_id)
        JOIN dim_fuel df USING (fuel_id)
        WHERE df.fuel_type = 'Wind'
    """
    facts = pd.read_sql(text(sql), get_engine())
    facts["ts"] = pd.to_datetime(facts["ts"], utc=True)
    parts = [
        group.assign(local_time=_local(group["ts"], str(code)))
        for code, group in facts.groupby("region_code")
    ]
    return pd.concat(parts, ignore_index=True)


def _run_query(name: str) -> pd.DataFrame:
    sql = (Path(__file__).resolve().parents[1] / "queries" / name).read_text()
    return pd.read_sql(text(sql.rstrip().rstrip(";")), get_engine())


# ---------------------------------------------------------------------------
# Pure ETL unit checks (no database required)
# ---------------------------------------------------------------------------

def test_recompute_shares_sum_to_100() -> None:
    """Recomputed fuel shares must stay in [0, 100] and sum to 100% per region-hour."""
    df = pd.DataFrame(
        {
            "timestamp": ["2024-01-01 00:00:00+00:00"] * 2
            + ["2024-01-01 01:00:00+00:00"] * 2,
            "region_code": ["ERCO"] * 4,
            "fuel_type": ["Coal", "Wind", "Coal", "Wind"],
            "generation_mwh": [300.0, 100.0, 100.0, 100.0],
        }
    )
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    out = etl._recompute_shares(df)
    assert out["share_percent"].between(0, 100).all(), "shares outside [0,100]"
    totals = out.groupby("timestamp")["share_percent"].sum()
    assert ((totals - 100).abs() < 0.01).all(), f"shares do not sum to 100: {totals.to_dict()}"
    assert out.loc[0, "share_percent"] == 75.0, "Coal should hold 300/400 = 75%"
    print("PASS: recomputed shares stay in [0,100] and sum to 100%")


def test_build_dim_time_contiguous_hourly() -> None:
    """The calendar dimension must be complete, hourly, and monotonic."""
    raw = etl.load_sample_csv()
    cleaned = etl.clean_and_validate(raw)
    dim = etl.build_dim_time(cleaned)
    expected = int(
        (cleaned["timestamp"].max() - cleaned["timestamp"].min()).total_seconds() / 3600 + 1
    )
    assert len(dim) == expected, f"expected {expected} hourly rows, got {len(dim)}"
    assert dim["ts"].is_monotonic_increasing
    assert dim["ts"].is_unique
    assert dim["hour"].between(0, 23).all()
    assert dim["day"].between(1, 31).all()
    assert dim["month"].between(1, 12).all()
    print(f"PASS: dim_time has {len(dim)} contiguous hourly rows")


def test_clean_and_validate_enforces_bounds() -> None:
    """Cleaning must drop null rows, drop negative rows, and clip extreme outliers."""
    timestamps = pd.date_range("2024-01-01", periods=5, freq="h", tz="UTC")
    df = pd.DataFrame(
        {
            "timestamp": timestamps,
            "region_code": ["ERCO"] * 5,
            "fuel_type": ["Coal"] * 5,
            "demand_mw": [None, -10.0, 100.0, 1e9, 200.0],   # null, negative, ok, outlier, ok
            "price_musd_mwh": [10.0, 10.0, 20.0, 30.0, 40.0],
            "generation_mwh": [5.0, 5.0, 7.0, 8.0, -9.0],   # last row dropped for negative gen
            "share_percent": [50.0, 50.0, 70.0, 80.0, 90.0],
        }
    )
    out = etl.clean_and_validate(df)
    assert len(out) == 2, f"expected 2 clean rows, got {len(out)}"
    assert (out["demand_mw"] >= 0).all()
    assert (out["price_musd_mwh"] >= 0).all()
    assert (out["generation_mwh"] >= 0).all()
    assert (out["share_percent"] >= 0).all() and (out["share_percent"] <= 100).all()
    assert out["demand_mw"].max() < 1e9, "outlier demand must be clipped below its raw 1e9 value"
    print(f"PASS: cleaning dropped {len(df) - len(out)} row(s), enforced bounds, and clipped outliers")


def test_outlier_caps_treat_every_region_alike() -> None:
    """A large region must not lose more of its peak hours than a small one."""
    raw = etl.load_sample_csv().drop_duplicates(["timestamp", "region_code"])
    clean = etl.clean_and_validate(raw)
    both = raw.merge(clean, on=["timestamp", "region_code"], suffixes=("_raw", ""))
    both["cut"] = both["demand_mw_raw"] > both["demand_mw"]
    cut = both.groupby("region_code")["cut"].sum()
    assert cut.nunique() == 1, f"hours cut per region: {cut.to_dict()}"
    assert 0 < cut.iloc[0] <= 0.005 * raw["timestamp"].nunique() + 1


def test_overlay_eia_falls_back_without_key() -> None:
    """Without an API key, _overlay_eia must return the sample unchanged."""
    sample = etl.load_sample_csv().head(50)
    before = sample.copy()
    old_key = os.environ.pop("EIA_API_KEY", None)
    try:
        out = etl._overlay_eia(sample, sample["timestamp"].min(), sample["timestamp"].max())
    finally:
        if old_key is not None:
            os.environ["EIA_API_KEY"] = old_key
    pd.testing.assert_frame_equal(out, before)
    print("PASS: no-key overlay is a no-op")


def test_overlay_eia_applies_live_data() -> None:
    """With EIA data present, matching keys must be overlaid; missing ones fall back."""
    ts = ["2024-01-01 00:00:00+00:00", "2024-01-01 00:00:00+00:00"]
    sample = pd.DataFrame(
        {
            "timestamp": ts * 1,
            "region_code": ["ERCO", "ERCO"],
            "fuel_type": ["Coal", "Wind"],
            "demand_mw": [100.0, 100.0],
            "price_musd_mwh": [10.0, 10.0],
            "generation_mwh": [50.0, 50.0],
            "share_percent": [50.0, 50.0],
        }
    )
    sample["timestamp"] = pd.to_datetime(sample["timestamp"], utc=True)

    eia_demand = pd.DataFrame(
        {"timestamp": ts[:1], "region_code": ["ERCO"], "demand_mw": [999.0]}
    )
    eia_gen = pd.DataFrame(
        {
            "timestamp": ts[:1],
            "region_code": ["ERCO"],
            "fuel_type": ["Coal"],
            "generation_mwh": [444.0],
        }
    )
    eia_demand["timestamp"] = pd.to_datetime(eia_demand["timestamp"], utc=True)
    eia_gen["timestamp"] = pd.to_datetime(eia_gen["timestamp"], utc=True)

    originals = (etl.fetch_hourly_demand, etl.fetch_hourly_generation)
    old_key = os.environ.pop("EIA_API_KEY", None)
    try:
        os.environ["EIA_API_KEY"] = "test-key"
        etl.fetch_hourly_demand = lambda *a, **k: eia_demand
        etl.fetch_hourly_generation = lambda *a, **k: eia_gen
        out = etl._overlay_eia(sample, sample["timestamp"].min(), sample["timestamp"].max())
    finally:
        etl.fetch_hourly_demand, etl.fetch_hourly_generation = originals
        if old_key is not None:
            os.environ["EIA_API_KEY"] = old_key
        else:
            os.environ.pop("EIA_API_KEY", None)

    coal = out[(out["fuel_type"] == "Coal")].iloc[0]
    wind = out[(out["fuel_type"] == "Wind")].iloc[0]
    assert coal["demand_mw"] == 999.0, "EIA demand should overlay sample demand"
    assert coal["price_musd_mwh"] == 10.0, "EIA has no prices, so the sample price stays"
    assert coal["generation_mwh"] == 444.0, "EIA coal generation should overlay"
    assert wind["generation_mwh"] == 50.0, "missing EIA fuel should keep sample value"
    print("PASS: live overlay replaces matching keys and preserves the rest")


def test_eia_client_reads_every_page_and_fuel(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hydro has the code WAT, and EIA may send the number of rows as text."""
    rows = [
        {"period": f"2024-01-01T{hour:02d}", "respondent": "ERCO", "fueltype": fuel, "value": "10"}
        for hour in range(3)
        for fuel in ("COL", "NG", "NUC", "WAT", "SUN", "WND", "OTH", "BAT")
    ]
    pages = []

    class Response:
        def __init__(self, offset: int) -> None:
            self.offset = offset

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            # The first page has as many rows as EIA allows, the second one the rest.
            page = rows * 209 if self.offset == 0 else rows[:4]
            return {"response": {"total": "5020", "data": page[:5000]}}

    def get(_url: str, params: dict, timeout: int) -> Response:
        pages.append(params["offset"])
        return Response(params["offset"])

    monkeypatch.setenv("EIA_API_KEY", "test-key")
    monkeypatch.setattr(eia_client.requests, "get", get)
    start = pd.Timestamp("2024-01-01", tz="UTC")
    out = eia_client.fetch_hourly_generation("ERCO", start, start)
    assert pages[:2] == [0, 5000]
    assert set(out["fuel_type"]) == set(generate_sample.FUEL_TYPES)


def test_sample_follows_the_local_clock() -> None:
    """Demand peaks in the evening of each region, not at the same moment everywhere."""
    sample = etl.load_sample_csv().drop_duplicates(["timestamp", "region_code"])
    for code, group in sample.groupby("region_code"):
        local_hour = _local(group["timestamp"], str(code)).dt.hour
        by_hour = group.groupby(local_hour)["demand_mw"].mean()
        assert by_hour.idxmax() in (18, 19, 20), f"{code} peaks at {by_hour.idxmax()}:00"
        assert by_hour.idxmin() in (4, 5, 6), f"{code} is lowest at {by_hour.idxmin()}:00"


@pytest.mark.skipif(
    os.getenv("EIA_API_KEY") is not None,
    reason="exact counts are sample-specific; a live EIA overlay changes them",
)
def test_counts() -> None:
    """Assert exact expected row counts for each table."""
    for table, expected in EXPECTED.items():
        actual = _count(table)
        assert actual == expected, f"{table}: expected {expected}, got {actual}"
        print(f"PASS: {table} = {actual}")


def test_share_constraint() -> None:
    """Generation shares must sum to ~100% within each region-hour."""
    engine = get_engine()
    sql = """
        SELECT COUNT(*) FROM (
            SELECT time_id, region_id
            FROM fact_generation_mix
            GROUP BY time_id, region_id
            HAVING SUM(share_percent) NOT BETWEEN 99.5 AND 100.5
        ) v
    """
    with engine.connect() as conn:
        violations = conn.execute(text(sql)).scalar_one()
    assert violations == 0, f"Found {violations} region-hours with share sums outside 99.5-100.5"
    print(f"PASS: share_percent sums OK ({violations} violations)")


def test_top_regions_use_local_peak_hours() -> None:
    """The SQL must give the same averages as a separate calculation in pandas."""
    facts = _facts()
    peak = facts[facts["local_time"].dt.hour.between(17, 21)]
    expected = peak.groupby("region_code")["demand_mw"].mean().nlargest(3)
    result = _run_query("q03_top_regions.sql")
    assert result["region_code"].tolist() == expected.index.tolist()
    assert result["avg_peak_demand_mw"].astype(float).tolist() == pytest.approx(
        expected.tolist(), abs=0.01
    )


def test_price_spikes_match_the_facts() -> None:
    """Every hour at 3 times the usual price or more is a spike, the largest one first."""
    facts = _facts()
    keys = [facts["region_code"], facts["local_time"].dt.hour.rename("hour")]
    price, demand = facts["price_musd_mwh"], facts["demand_mw"]
    facts["times"] = price / price.groupby(keys).transform("median")
    facts["demand_pct"] = 100 * (demand / demand.groupby(keys).transform("mean") - 1)
    facts["wind_points"] = facts["wind"] - facts["wind"].groupby(keys).transform("mean")
    expected = facts[facts["times"] >= 3].nlargest(20, "times")

    result = _run_query("q06_price_spikes.sql")
    assert len(result) == len(expected) > 0
    assert result["region_code"].tolist() == expected["region_code"].tolist()
    assert result["local_time"].tolist() == expected["local_time"].tolist()
    for column, own in (
        ("times_usual", "times"),
        ("demand_vs_usual_pct", "demand_pct"),
        ("wind_vs_usual_points", "wind_points"),
    ):
        assert result[column].astype(float).tolist() == pytest.approx(expected[own].tolist(), abs=0.06)


def test_query_outputs_exist() -> None:
    """All query output files must be non-empty."""
    output_dir = Path(__file__).resolve().parents[1] / "output"
    for i in range(1, 7):
        files = list(output_dir.glob(f"q{i:02d}_*.txt"))
        assert files, f"Missing output file for query {i}"
        for f in files:
            assert f.stat().st_size > 100, f"Output file {f} is suspiciously small"
            text_content = f.read_text()
            assert "(0 rows)" not in text_content, f"Query {i} returned zero rows"
    print("PASS: all query outputs are non-empty")


def test_etl_idempotent() -> None:
    """Rerunning the ETL must not change row counts."""
    before = {t: _count(t) for t in EXPECTED}
    result = subprocess.run(
        [sys.executable, "src/etl.py"],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"ETL re-run failed:\n{result.stderr}"
    after = {t: _count(t) for t in EXPECTED}
    assert before == after, f"ETL is not idempotent: before={before}, after={after}"
    print("PASS: ETL is idempotent")
