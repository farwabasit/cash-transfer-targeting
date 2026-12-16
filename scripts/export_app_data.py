"""Saves the results the app shows as small CSV files in app/saved_data.

The app reads these files, not Snowflake. It keeps working when the Snowflake trial ends.
Run this after dbt and the analysis, then commit the files:

    python scripts/export_app_data.py
"""
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingestion"))
import load_raw  # noqa: E402

OUT = ROOT / "app" / "saved_data"

QUERIES = {
    "effects_ancova": "select * from ML.EFFECTS_ANCOVA order by country, household_type",
    "budget_simulation": "select * from ML.BUDGET_SIMULATION order by country, rule",
    "type_check": "select * from ML.TYPE_CHECK order by country, household_type",
    "transfer_check": "select * from ML.TRANSFER_CHECK order by \"GROUP\" desc",
    "lump_vs_monthly": "select * from ML.LUMP_VS_MONTHLY order by outcome, \"GROUP\"",
    "poorer_vs_less_poor": "select * from ML.POORER_VS_LESS_POOR order by programme, place",
    "pooled_meta": "select * from ML.POOLED_META order by subset, measure",
    "pooled_by_place": "select * from ML.POOLED_BY_PLACE order by programme, place",
    "graduation_effects": "select * from ML.GRADUATION_EFFECTS order by country, wave, \"GROUP\"",
    "household_types": "select * from SEEDS.HOUSEHOLD_TYPES order by household_type",
    "transfer_amounts": "select * from SEEDS.TRANSFER_AMOUNTS order by country, amount_ppp",
    "spending_by_type": "select * from GOLD.GLD_SPENDING_BY_TYPE order by 1, 2, 3",
    "medians": """
        select country, any_value(median_consumption_pc_bl) as median_consumption_pc_bl,
               any_value(median_hh_size_bl) as median_hh_size_bl, count(*) as households
        from GOLD.GLD_HOUSEHOLD_OUTCOMES where in_analysis group by country order by country""",
    # real Uganda trial households in the format the "own programme" page expects
    "example_programme": """
        select household_id, treated, round(consumption_pc_bl, 4) as consumption_before,
               round(consumption_pc_el, 4) as consumption_after, hh_size_bl as hh_size
        from GOLD.GLD_HOUSEHOLD_OUTCOMES
        where country = 'UGA' and in_analysis and household_type is not null and consumption_pc_el_w is not null
        order by household_id""",
    # 25 real households per country (baseline values only), as an example upload file
    "sample_households": """
        select household_id, country, round(consumption_pc_bl_w, 2) as consumption_pc, hh_size_bl as hh_size
        from GOLD.GLD_HOUSEHOLD_OUTCOMES
        where in_analysis and household_type is not null
        qualify row_number() over (partition by country order by hash(household_id)) <= 25
        order by country, household_id""",
}


def main():
    load_raw.load_dotenv(ROOT / ".env")
    conn = load_raw.connect()
    OUT.mkdir(exist_ok=True)
    try:
        for name, sql in QUERIES.items():
            df = pd.read_sql(sql, conn)
            df.columns = [c.lower() for c in df.columns]
            if df.empty:
                raise SystemExit(f"{name} is empty, nothing saved")
            df.drop(columns="run_at", errors="ignore").to_csv(OUT / f"{name}.csv", index=False, lineterminator="\n")
            print(f"{name}.csv: {len(df)} rows")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
