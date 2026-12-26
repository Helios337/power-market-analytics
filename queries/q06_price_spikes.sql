-- Purpose: Find the hours with a price spike, and show what was different in them.
-- A spike is a price of at least 3 times the usual price of that region at that hour of the day.
-- demand_vs_usual_pct says how much higher demand was. wind_vs_usual_points says how many
-- percentage points wind contributed more (or less, when negative) than usual.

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
