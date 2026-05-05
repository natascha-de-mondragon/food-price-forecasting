"""
Script 02: Clean WFP Food Price Data
=====================================

WHAT THIS SCRIPT DOES:
  1. Loads the latest raw WFP price file from data/raw/wfp/
  2. Applies scope filters: analysis window, drops synthetic National Average
     market, normalises Maize naming
  3. Applies modelability filter: keeps only series with enough data to model
  4. Drops stale series: removes any market-commodity pair with no observation
     in the last 3 months (series that have stopped being monitored cannot be
     reliably forecast)
  5. Drops columns with no variation in this dataset (all retail, all MWK, all KG)
  6. Aggregates duplicate (date, market, commodity) observations using a quality
     hierarchy: actual > aggregate; adds is_aggregate flag
  7. Flags price outliers (> 5x per-series median) for downstream review
  8. Builds a regular monthly grid per series and fills gaps in three steps:
       Step 1 — log-space temporal interpolation (gaps <= 2 months)
       Step 2 — scaled national median fallback
       Step 3 — cross-admin same-month median fallback
  9. Saves the cleaned data to data/processed/wfp/ as Parquet

Output columns of note:
  value_orig          — the original observed price (NaN for imputed months)
  price               — the final imputed price series
  impute_method       — 'observed', 'interp_time', 'scaled_national', 'cross_admin'
  is_aggregate        — True if the observation came only from aggregate sources
  price_outlier_flag  — True if value_orig > 5x the per-series median

WHAT THIS SCRIPT DOES NOT DO:
  - Deflate prices to real MWK (that requires CPI data — script 03)
  - Add external features like rainfall or conflict (script 04+)
  - Make any modelling decisions

For the reasoning behind each step, see decisions.md.

USAGE:
  python src/02_clean_wfp.py

  Or via the master pipeline script: bash run_pipeline.sh
"""

import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.utils.config import get_config, get_project_root
from src.utils.logging import get_logger

logger = get_logger(__name__)


# ==============================================================================
# CONSTANTS
# ==============================================================================

# Columns with no variation in the modelable subset: all retail, all MWK, all KG.
# market_id and commodity_id are integer duplicates of the name columns.
REDUNDANT_COLUMNS = ["market_id", "commodity_id", "currency", "pricetype", "unit"]

# Low-cardinality string columns cast to Categorical for memory efficiency.
# priceflag is consumed during aggregation (replaced by is_aggregate) so excluded here.
CATEGORICAL_COLUMNS = ["commodity", "market", "admin1", "admin2"]

# Maximum consecutive missing months to fill by temporal interpolation.
MAX_INTERP_GAP = 2

# Modelability criteria — must match 02_commodity_selection.ipynb.
MIN_WINDOW = 12
MAX_GAP = 2


# ==============================================================================
# HELPERS: MODELABILITY
# ==============================================================================

def _has_dense_window(month_nums, min_window, max_gap):
    """Return True if any contiguous run (gap <= max_gap) spans >= min_window months."""
    seg_start = month_nums[0]
    for i in range(1, len(month_nums)):
        if month_nums[i] - month_nums[i - 1] > max_gap:
            if month_nums[i - 1] - seg_start >= min_window - 1:
                return True
            seg_start = month_nums[i]
    return (month_nums[-1] - seg_start) >= min_window - 1


def _is_modelable(group, min_obs, min_window=MIN_WINDOW, max_gap=MAX_GAP):
    if len(group) < min_obs:
        return False
    month_nums = sorted(set(group["date"].dt.year * 12 + group["date"].dt.month))
    if len(month_nums) < 2:
        return False
    return _has_dense_window(month_nums, min_window, max_gap)


# ==============================================================================
# HELPERS: GAP FILLING
# ==============================================================================

def _temporal_interp_log(prices, max_interp=MAX_INTERP_GAP):
    """
    Log-space linear interpolation for short gaps (<= max_interp months).

    Works in log space so interpolated values are geometrically spaced,
    consistent with multiplicative price dynamics. Only fills when both a left
    and right observed neighbour exist — no extrapolation past the first or
    last real data point.

    Args:
        prices: pd.Series indexed by date, sorted ascending, regular monthly grid.

    Returns:
        filled:       pd.Series with short gaps filled.
        interp_mask:  Boolean pd.Series, True where values were imputed.
    """
    if not prices.isna().any():
        return prices.copy(), pd.Series(False, index=prices.index)

    log_p = np.log(prices.clip(lower=1e-6))
    filled_log = log_p.copy()
    interp_mask = pd.Series(False, index=prices.index)

    nan_arr = prices.isna().values
    n = len(nan_arr)
    i = 0
    while i < n:
        if nan_arr[i]:
            run_start = i
            while i < n and nan_arr[i]:
                i += 1
            run_end = i
            run_len = run_end - run_start

            has_left = run_start > 0 and not np.isnan(log_p.iloc[run_start - 1])
            has_right = run_end < n and not np.isnan(log_p.iloc[run_end])

            if run_len <= max_interp and has_left and has_right:
                left_val = log_p.iloc[run_start - 1]
                right_val = log_p.iloc[run_end]
                for k in range(run_len):
                    frac = (k + 1) / (run_len + 1)
                    filled_log.iloc[run_start + k] = left_val + frac * (right_val - left_val)
                interp_mask.iloc[run_start:run_end] = True
        else:
            i += 1

    filled = prices.copy()
    filled[interp_mask] = np.exp(filled_log[interp_mask])
    return filled, interp_mask


# ==============================================================================
# PIPELINE STEPS
# ==============================================================================

def load_raw(raw_dir):
    """Load the most recently downloaded WFP price file."""
    files = sorted(raw_dir.glob("wfp_food_prices_*_[0-9]*.csv"))
    if not files:
        raise FileNotFoundError(
            f"No WFP raw price file found in {raw_dir}. "
            "Run src/01_ingest_wfp.py first."
        )
    path = files[-1]
    logger.info(f"Loading raw file: {path.name}")
    df = pd.read_csv(path, parse_dates=["date"])
    logger.info(f"Raw shape: {df.shape[0]:,} rows × {df.shape[1]} columns")
    return df


def apply_scope_filters(df, config):
    """
    Apply the analysis window and commodity scope defined in config.yaml.

    - Drops observations before data_start_date (pre-2014 data reflects a
      different price regime following the 2012-13 Kwacha devaluation).
    - Drops the 'National Average' synthetic market (not a physical location;
      cannot be spatially joined to rainfall or conflict features).
    - Normalises 'Maize (new harvest)' to 'Maize' — same physical commodity,
      different WFP label used post-harvest (see decisions.md).
    - Filters to the target commodities defined under commodities.primary in config.
    """
    start_date = config["forecast"]["data_start_date"]
    target_commodities = config["commodities"]["primary"]

    before = len(df)
    df = df[
        (df["date"] >= start_date) &
        (df["market"] != "National Average")
    ].copy()
    logger.info(f"Scope filter (date + market): {before:,} → {len(df):,} rows")

    df["commodity"] = df["commodity"].replace("Maize (new harvest)", "Maize")

    before = len(df)
    df = df[df["commodity"].isin(target_commodities)].copy()
    logger.info(
        f"Commodity filter ({len(target_commodities)} commodities): "
        f"{before:,} → {len(df):,} rows"
    )
    return df


def apply_modelability_filter(df, min_obs):
    """
    Keep only market-commodity series that have enough data to model.

    A series is modelable if it has >= min_obs total observations AND at least
    one contiguous window of >= MIN_WINDOW months with no gap > MAX_GAP months.
    """
    modelable = (
        df.groupby(["commodity", "market"])
        .apply(
            lambda g: _is_modelable(g, min_obs=min_obs),
            include_groups=False,
        )
        .reset_index(name="modelable")
    )
    modelable = modelable[modelable["modelable"]][["commodity", "market"]]

    before_markets = df["market"].nunique()
    df = df.merge(modelable, on=["commodity", "market"])
    logger.info(
        f"Modelability filter: {before_markets} → {df['market'].nunique()} unique markets "
        f"({len(modelable)} series retained)"
    )
    return df


def drop_stale_series(df):
    """
    Drop market-commodity series whose most recent observation is older than
    3 calendar months from today.

    A series that has stopped being monitored cannot be forecast reliably —
    there is no anchor price to extrapolate from and the series may reflect
    a market that is no longer operational or covered by WFP.

    The cutoff is today minus 3 calendar months: if today is 2026-05-05,
    series with no observation after 2026-02-05 are dropped.
    """
    cutoff = pd.Timestamp.today().normalize() - pd.DateOffset(months=3)
    last_obs = (
        df.groupby(["commodity", "market"])["date"]
        .max()
        .reset_index(name="last_obs")
    )
    active = last_obs[last_obs["last_obs"] >= cutoff][["commodity", "market"]]
    n_dropped = len(last_obs) - len(active)
    df = df.merge(active, on=["commodity", "market"])
    logger.info(
        f"Stale series filter (cutoff {cutoff.date()}): "
        f"dropped {n_dropped} series with no observation since {cutoff.date()}"
    )
    return df


def drop_redundant_columns(df):
    """
    Remove columns that carry no variation in the modelable subset.

    All retained rows are Retail (pricetype), MWK (currency), KG (unit).
    market_id and commodity_id are integer duplicates of the name columns.
    """
    cols_to_drop = [c for c in REDUNDANT_COLUMNS if c in df.columns]
    df = df.drop(columns=cols_to_drop)
    logger.info(f"Dropped redundant columns: {cols_to_drop}")
    return df


def aggregate_duplicates(df):
    """
    Resolve duplicate (date, market, commodity) observations using an explicit
    quality hierarchy.

    Step 1 — Normalise dates to the 15th of each month so day-level variation
    in WFP reporting does not create false duplicates.

    Step 2 — For each (date, market, commodity) group:
      a. If any row has priceflag in {'actual', 'actual,aggregate'}: keep only
         those rows, take the median price. is_aggregate = False.
      b. If all rows have priceflag == 'aggregate': keep all rows, take the
         median price. is_aggregate = True.

    is_aggregate replaces priceflag as the downstream data quality signal.
    It answers "was this price directly observed (False) or derived (True)?"
    See decisions.md for the full rationale.
    """
    df = df.copy()
    df["date"] = df["date"].dt.to_period("M").dt.to_timestamp() + pd.DateOffset(days=14)

    n_dup_rows = df.duplicated(subset=["date", "market", "commodity"], keep=False).sum()
    if n_dup_rows == 0:
        logger.info("No duplicate (date, market, commodity) rows found")
        df["is_aggregate"] = df["priceflag"] == "aggregate"
        return df.drop(columns=["priceflag"], errors="ignore")

    logger.info(f"Aggregating: {n_dup_rows} rows involved in duplicate triples")

    key_cols = ["date", "market", "commodity"]
    df["_has_actual"] = df["priceflag"].isin(["actual", "actual,aggregate"])

    # For groups containing any actual row, discard aggregate-only rows
    has_actual_in_group = df.groupby(key_cols, observed=True)["_has_actual"].transform("any")
    df_use = df[~has_actual_in_group | df["_has_actual"]].copy()

    coord_cols = [c for c in ["latitude", "longitude"] if c in df_use.columns]
    static_cols = [
        c for c in df_use.columns
        if c not in key_cols + ["price", "usdprice", "priceflag", "_has_actual"] + coord_cols
    ]
    agg_spec = {
        **{c: "first" for c in static_cols},
        **{c: "median" for c in coord_cols},
        "price": "median",
        "usdprice": "median",
        "_has_actual": "any",
    }
    result = (
        df_use.groupby(key_cols, observed=True)
        .agg(agg_spec)
        .reset_index()
    )
    result["is_aggregate"] = ~result["_has_actual"]
    result = result.drop(columns=["_has_actual"])

    logger.info(f"After aggregation: {len(result):,} rows")
    return result


def cast_categoricals(df):
    """Cast low-cardinality string columns to pandas Categorical dtype."""
    for col in CATEGORICAL_COLUMNS:
        if col in df.columns:
            df[col] = df[col].astype("category")
    logger.info(f"Cast to Categorical: {[c for c in CATEGORICAL_COLUMNS if c in df.columns]}")
    return df


def flag_outliers(df):
    """
    Add a boolean column 'price_outlier_flag' for prices more than 5x the
    per-series (market x commodity) median.

    Using per-series rather than per-commodity medians avoids masking genuine
    local price stress: a market that is persistently 3x the national median
    has its own legitimate spike threshold, which a commodity-wide median
    would suppress. See decisions.md.
    """
    df = df.copy()
    series_medians = df.groupby(
        ["commodity", "market"], observed=True
    )["price"].transform("median")
    df["price_outlier_flag"] = df["price"] > 5 * series_medians
    n_flagged = df["price_outlier_flag"].sum()
    logger.info(f"Outlier flagging: {n_flagged} rows flagged (price > 5× series median)")
    return df


def build_regular_grid_and_fill_gaps(df):
    """
    Reindex each market-commodity series to a complete monthly date range and
    fill gaps in three steps, tracking the method used for each month.

    Step 1 — Temporal interpolation (log-space):
        Gaps of 1-2 months flanked by observed values on both sides are filled
        by log-linear interpolation. Log-space produces geometrically-spaced
        interpolants consistent with multiplicative price dynamics and avoids
        negative values. No extrapolation: months before the first or after
        the last observed value are never filled here.

    Step 2 — Scaled national fallback:
        For months still missing, estimate price as:
            series_ratio x national_median[commodity][month]
        where series_ratio = median(value_orig / national_median) over months
        where both are observed. This preserves each market's typical premium
        or discount relative to the national price level.
        national_median is computed from observed (value_orig) prices only
        to avoid circular dependencies with imputed values.

    Step 3 — Cross-admin median:
        For months still missing after step 2, use the median of all available
        price values (including step 1 and 2 imputations) for that
        commodity-month across all markets.

    Columns added:
        value_orig           — observed price; NaN for months added by reindexing
        impute_method        — 'observed', 'interp_time', 'scaled_national',
                               'cross_admin'; NaN for structural gaps
        price_structural_gap — True if all three steps failed (price remains NaN)

    The grid spans from each series' first to last observation on the 15th of
    each month (consistent with WFP's reporting convention).
    """
    static_cols = ["admin1", "admin2", "latitude", "longitude"]
    parts = []

    # --- Pass 1: build regular monthly grids + temporal interpolation ---
    for (commodity, market), group in df.groupby(
        ["commodity", "market"], observed=True
    ):
        group = group.sort_values("date").set_index("date")

        monthly_range = (
            pd.date_range(
                start=group.index.min().replace(day=1),
                end=group.index.max().replace(day=1),
                freq="MS",
            )
            + pd.DateOffset(days=14)
        )
        group = group.reindex(monthly_range)

        for col in static_cols:
            if col in group.columns:
                group[col] = group[col].ffill().bfill()

        group["value_orig"] = group["price"].copy()

        filled, interp_mask = _temporal_interp_log(group["price"])
        group["price"] = filled

        # Build impute_method: NA by default, then mark observed and interp
        impute_method = pd.Series(pd.NA, index=group.index, dtype=object)
        impute_method[group["value_orig"].notna()] = "observed"
        impute_method[interp_mask] = "interp_time"
        group["impute_method"] = impute_method

        group["commodity"] = commodity
        group["market"] = market

        # is_aggregate and price_outlier_flag are undefined for imputed months
        if "is_aggregate" in group.columns:
            group["is_aggregate"] = group["is_aggregate"].fillna(False).astype(bool)
        if "price_outlier_flag" in group.columns:
            group["price_outlier_flag"] = group["price_outlier_flag"].fillna(False).astype(bool)

        parts.append(group.reset_index(names="date"))

    result = pd.concat(parts, ignore_index=True)

    # --- Pass 2: scaled national fallback ---
    # National monthly median from observed prices only (avoids circular dependency)
    nat_med = (
        result[result["value_orig"].notna()]
        .groupby(["commodity", "date"])["value_orig"]
        .median()
        .reset_index()
        .rename(columns={"value_orig": "nat_median"})
    )

    # Per-series ratio: how does this market typically relate to the national median?
    ratio_base = (
        result[result["value_orig"].notna()]
        .merge(nat_med, on=["commodity", "date"])
    )
    ratio_base = ratio_base[ratio_base["nat_median"] > 0].copy()
    ratio_base["ratio"] = ratio_base["value_orig"] / ratio_base["nat_median"]
    series_ratio = (
        ratio_base.groupby(["commodity", "market"])["ratio"]
        .median()
        .reset_index()
        .rename(columns={"ratio": "series_ratio"})
    )

    still_missing = result["price"].isna()
    if still_missing.any():
        result = result.merge(nat_med, on=["commodity", "date"], how="left")
        result = result.merge(series_ratio, on=["commodity", "market"], how="left")
        scaled = result["series_ratio"] * result["nat_median"]
        can_fill = still_missing & scaled.notna()
        result.loc[can_fill, "price"] = scaled[can_fill]
        result.loc[can_fill, "impute_method"] = "scaled_national"
        result = result.drop(columns=["nat_median", "series_ratio"])

    # --- Pass 3: cross-admin median ---
    still_missing2 = result["price"].isna()
    if still_missing2.any():
        cross_med = (
            result[result["price"].notna()]
            .groupby(["commodity", "date"])["price"]
            .median()
            .reset_index()
            .rename(columns={"price": "cross_median"})
        )
        result = result.merge(cross_med, on=["commodity", "date"], how="left")
        can_fill2 = still_missing2 & result["cross_median"].notna()
        result.loc[can_fill2, "price"] = result.loc[can_fill2, "cross_median"]
        result.loc[can_fill2, "impute_method"] = "cross_admin"
        result = result.drop(columns=["cross_median"])

    result["price_structural_gap"] = result["price"].isna()
    result["impute_method"] = result["impute_method"].astype("category")

    n_by_method = result["impute_method"].value_counts().to_dict()
    n_struct = result["price_structural_gap"].sum()
    logger.info(
        f"Gap filling: {n_by_method.get('interp_time', 0)} interp_time, "
        f"{n_by_method.get('scaled_national', 0)} scaled_national, "
        f"{n_by_method.get('cross_admin', 0)} cross_admin; "
        f"{n_struct} months remain NaN (structural gaps)"
    )
    return result


def save_processed(df, processed_dir, iso3):
    """Save the cleaned dataset as a timestamped Parquet file."""
    processed_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d")
    path = processed_dir / f"wfp_food_prices_{iso3.lower()}_clean_{timestamp}.parquet"
    df.to_parquet(path, index=False)
    logger.info(f"Saved: {path}")
    logger.info(f"  Shape: {df.shape[0]:,} rows × {df.shape[1]} columns")
    return path


# ==============================================================================
# MAIN
# ==============================================================================

def main():
    logger.info("=" * 60)
    logger.info("SCRIPT 02: CLEAN WFP FOOD PRICE DATA")
    logger.info("=" * 60)

    config = get_config()
    project_root = get_project_root()

    iso3 = config["country"]["iso3"]
    min_obs = config["forecast"]["min_history_months"]

    raw_dir = project_root / "data" / "raw" / "wfp"
    processed_dir = project_root / "data" / "processed" / "wfp"

    df = load_raw(raw_dir)
    df = apply_scope_filters(df, config)
    df = apply_modelability_filter(df, min_obs)
    df = drop_stale_series(df)
    df = drop_redundant_columns(df)
    df = aggregate_duplicates(df)
    df = cast_categoricals(df)
    df = flag_outliers(df)
    df = build_regular_grid_and_fill_gaps(df)
    save_processed(df, processed_dir, iso3)

    logger.info("Script 02 complete. Next step: run src/03_add_features.py")


if __name__ == "__main__":
    main()
