# Design Decisions

A running log of choices made during pipeline design: what we decided, why, and what we considered but rejected. The goal is to make the reasoning recoverable, not just the code.



## Data Scope

### Start date: 2014-01-01

> **Decision:** Exclude all observations before 1 January 2014.
>
> **Why:** Malawi experienced a severe Kwacha devaluation in 2012–13 that created a structural break in nominal price series. Data from before this break reflects a different price regime and would add noise rather than signal to the model. The pre-2014 data also has lower market coverage and monitoring consistency.
>
> **Alternatives considered:** 2012 (too close to the devaluation), 2010 (captures more history but in a different price regime), no cutoff (would require modelling the structural break explicitly — added complexity not justified for V1).



### Exclude "National Average" market

> **Decision:** Drop all rows where `market == "National Average"` before any analysis or modelling.
>
> **Why:** "National Average" is a WFP-computed aggregate, not a physical market with a location. It cannot be joined to spatial features (rainfall, conflict data) and its price series is derived from the same underlying market observations we are already using. Including it would double-count data.



## Target Variable

### Real MWK, not nominal MWK or USD

> **Decision:** The target variable is price in real (inflation-adjusted) Malawian Kwacha (MWK), not nominal MWK or USD.
>
> **Why:** Practitioners using this model make decisions about cash transfer amounts denominated in MWK. A model that predicts prices in USD introduces unnecessary currency risk assumptions. Nominal MWK is distorted by inflation over the 2014–present window (significant devaluation periods), making trend and seasonality harder to estimate. Deflating to real MWK removes the inflation trend, isolating genuine supply-demand price signals.
>
> **Deflation method:** CPI (World Bank indicator `FP.CPI.TOTL`), rebased to 2020 = 100. Annual CPI values are interpolated to monthly (linear). CPI is preferred over the GDP deflator because food prices are consumer prices — the GDP deflator reflects economy-wide price changes including sectors irrelevant to food markets.



## Exchange Rate

### Exchange rate as a feature, not a conversion target

> **Decision:** Do not express prices in USD. Instead, use exchange rate as a predictor variable.
>
> **Why:** The audience for model outputs is humanitarian practitioners working in Malawi. Prices in MWK are directly interpretable. The exchange rate (particularly the parallel market premium) carries its own information signal — periods of sharp depreciation tend to precede or accompany food price spikes, so it is a useful predictor rather than just a unit conversion factor.



### Two exchange rate signals

> **Decision:** Use two exchange rate features: the official rate and the parallel market premium.
>
> **Why:** Malawi has historically had a significant gap between the official and parallel (unofficial) exchange rate. The WFP dataset contains this implicitly: the official rate can be recovered as `price / usdprice` (both columns are present for each observation). The parallel rate is recorded separately as a commodity named "Exchange rate (unofficial)" in the WFP dataset. The feature `parallel_premium = (unofficial_rate / official_rate) - 1` captures the degree of market distortion, which is predictive of food price pressure.



## Commodity Selection

### Cutoff rule: ≥ 5 modelable markets per commodity

> **Decision:** Include a commodity only if at least 5 of its markets are "modelable" (see Minimum Series Length for the definition of modelable). This cutoff is applied after normalising Maize naming (see below).
>
> **Why:** 5 markets ensures some geographic spread — a commodity monitored in only 1–2 markets is not useful for a national-level forecast.
>
> **Nutritional rationale:** The selected list is consistent with FAO Food Balance Sheets for Malawi (https://www.fao.org/faostat/en/#data/FBS). Maize accounts for approximately 50–60% of daily caloric intake; pulses (beans, cowpeas, pigeon peas) are the primary protein source; groundnuts contribute both protein and oil; rice, sugar, and vegetable oil are standard components of Malawi's Minimum Expenditure Basket (MEB).



### Maize naming: combine "Maize" and "Maize (new harvest)"

> **Decision:** Treat `Maize (new harvest)` as `Maize` throughout the pipeline. Where both labels exist for the same market-month, keep `Maize` and discard `Maize (new harvest)`.
>
> **Why:** Both labels refer to the same physical commodity (white maize grain). "Maize (new harvest)" is a WFP labelling convention used in the post-harvest period (typically April–June) when prices tend to be lower due to seasonal supply surplus. This seasonal price variation is signal we want to capture, not noise to exclude. Treating them as one series preserves that seasonality while avoiding double-counting.



### Exclude "Maize (white)"

> **Decision:** Do not include `Maize (white)` as a separate commodity.
>
> **Why:** "Maize (white)" is a legacy WFP name used in a small subset of older entries (43 observations post-2014 across all markets). The same commodity is predominantly recorded as `Maize` (5,006 observations). Modelling "Maize (white)" separately would produce one or zero modelable market series.



### Exclude Maize flour

> **Decision:** Do not include `Maize flour` as a target commodity despite it being a common food security indicator.
>
> **Why:** The WFP monitoring coverage for Maize flour post-2014 is too sparse to produce modelable market-level series (344 observations total, very few markets with ≥ 24 months). Additionally, maize grain price is the upstream price signal — maize flour price is largely determined by maize grain price plus milling cost. Modelling the grain price captures the primary signal.
>
> **Revisit in V2:** If WFP monitoring of Maize flour improves, or if milling cost data becomes available as a separate feature, this exclusion should be reconsidered.



## Minimum Series Length

### Modelable series definition: ≥ 24 total observations AND a ≥ 12-month gap-connected window

> **Decision:** A market-commodity series is "modelable" if it meets both conditions:
> (a) **≥ 24 total observations** across its full history; and
> (b) **at least one contiguous window spanning ≥ 12 months** where no consecutive gap between observations exceeds 3 months.
>
> A commodity is included only if ≥ 5 of its markets pass both conditions (geographic spread requirement).
>
> **Why:** The two conditions address two distinct failure modes. Condition (a) — total observations — catches series that are too sparse to fit a model even if well-spaced. Condition (b) — the dense window — catches series where a structural gap breaks the seasonal signal: a series can have 40 observations spread across 10 years with an 18-month gap in the middle, which looks fine on observation count alone. The window approach is more forgiving than requiring the whole series to be dense: sparse monitoring at the start or end of a series is fine, as long as there is one solid 12-month block for seasonality estimation.
>
> **Max gap (3 months):** A gap of 1–2 months is a minor inconvenience (interpolable). A gap of 3 months means one quarter of monitoring was missed — the boundary of tolerable for seasonal estimation. Gaps beyond 3 months create holes that seasonal decomposition cannot reliably bridge.
>
> **Alternatives considered:** Span + coverage rate across full series (rejected — a high coverage rate can mask a single large structural gap in the middle). Longest consecutive run ≥ 24 months (rejected — too strict: one missed month in a 2-year series would disqualify it). Raw observation count ≥ 24 (rejected — ignores gaps entirely).



## Modelling Philosophy

### Reliability diagrams, Expected Calibration Error 

> **Decision:** Evaluate models primarily on calibration (empirical coverage of prediction intervals) rather than point-forecast error metrics like RMSE.
>
> **Why:** Model outputs drive anticipatory action decisions — whether to pre-position food aid, trigger cash transfers, etc. A model that produces narrow, overconfident intervals is dangerous: it suggests certainty that does not exist, potentially leading to under-preparation. Wide, honest intervals that reflect genuine uncertainty are more useful operationally than narrow intervals that are wrong. We evaluate against a naive seasonal baseline rigorously; if a more complex model does not beat the naive baseline, we do not use it.



## Pipeline Architecture

### Config-driven, numbered sequential scripts

> **Decision:** A single `config.yaml` at the project root drives all pipeline parameters. Scripts are numbered (`01_ingest_wfp.py`, `02_clean_prices.py`, etc.) and called in sequence by `run_pipeline.sh`.
>
> **Why:** Numbered scripts make the execution order unambiguous to anyone reading the repo. A single config file means changing country or time window requires editing one file, not hunting through scripts. Scripts are responsible for one stage each — ingestion does not clean, cleaning does not model.



### Raw data immutability

> **Decision:** Raw files are never overwritten. Downloaded files include a date stamp in the filename (e.g., `wfp_food_prices_mwi_20260430.csv`). An ingestion manifest (JSON) records what was downloaded, when, and from where.
>
> **Why:** Reproducibility. If the upstream dataset changes, the old version is still available locally. The manifest makes it possible to audit what version of the data was used for any given model run.



### Multi-country config pattern

> **Decision:** `config.yaml` is the active configuration for the country currently being worked on. When switching countries, archive the current config as `config_mwi.yaml` (or `config_eth.yaml` etc.) and replace `config.yaml` with the new country's config. Scripts do not take `--config` arguments.
>
> **Why:** Simplicity. No script changes are needed to switch country. The active config is always `config.yaml`, which is unambiguous. Archived configs serve as documentation of past runs.



### Notebooks for exploration only

> **Decision:** Jupyter notebooks in `notebooks/` are for exploratory analysis only. They are not called by `run_pipeline.sh` and are not part of the production pipeline.
>
> **Why:** Notebooks are difficult to version-control, test, and sequence reliably. They are valuable for understanding the data and documenting decisions (like this one), but business logic belongs in `.py` scripts.



## Data Cleaning (`src/02_clean_wfp.py`)

The following decisions are based on exploratory analysis in `notebooks/01_explore_wfp_prices.ipynb`, applied to the modelable market-commodity series (post-2014, target commodities only).

### Drop redundant columns

> **Decision:** Drop `market_id`, `commodity_id`, `currency`, `pricetype`, and `unit` before any further processing.
>
> **Why:** All rows in the modelable subset are retail (`pricetype`), denominated in MWK (`currency`), and measured in KG (`unit`). These columns carry no variation and add noise to downstream joins. We retain the string names `market` and `commodity` for readability; the integer IDs are redundant once we have the names.

### Convert string columns to categorical dtype

> **Decision:** Cast `commodity`, `market`, `admin1`, and `admin2` to pandas `Categorical` dtype after aggregation. `priceflag` is consumed during aggregation and replaced by `is_aggregate` (see below), so it is not cast.
>
> **Why:** These are low-cardinality string columns (5 commodities, ~130 markets). Categorical dtype reduces memory footprint and makes groupby operations faster. It also makes accidental typos or unexpected values visible — operations on a categorical will raise if a value is not in the known categories.

### Aggregate duplicate market-commodity-month observations

> **Decision:** Where multiple price observations exist for the same (`date`, `market`, `commodity`) triple, apply the following quality hierarchy:
>   1. Normalise all dates to the 15th of the month to eliminate false duplicates from day-level reporting variation.
>   2. If the group contains any row with `priceflag` in `{'actual', 'actual,aggregate'}`, keep only those rows and take the median price. Set `is_aggregate = False`.
>   3. If all rows have `priceflag == 'aggregate'`, keep all rows and take the median price. Set `is_aggregate = True`.
>
> A boolean column `is_aggregate` replaces the raw `priceflag` string as the data quality signal in all downstream steps. It answers the single relevant question: "was this price directly observed (False) or computed by WFP from other data (True)?"
>
> **Why:** The hierarchy prioritises directly observed prices over aggregated ones, which matches the intended meaning of WFP's `priceflag` field. Replacing the multi-value string with a simple boolean reduces complexity in feature engineering while preserving the essential quality distinction. The median is used because WFP sometimes records multiple monitor readings for the same market-month; the median is robust to a single erroneous reading.
>
> **Alternatives considered:** Keeping `priceflag` as-is (rejected — three-value string is harder to use as a feature than a binary; the `actual,aggregate` case has ambiguous meaning). Dropping aggregate rows entirely (rejected — Cowpeas and Pigeon peas have >90% aggregate observations; filtering to `actual` only would eliminate most of their data).

### Outlier handling: flag, do not drop

> **Decision:** Flag prices more than 5× the per-series (market × commodity) median as candidate outliers. Do not drop them automatically.
>
> **Why:** Using a per-series threshold rather than a per-commodity threshold avoids masking genuine local price stress. A market that is persistently 3× the national median — perhaps due to remoteness or a chronic supply bottleneck — has its own legitimate spike threshold. A commodity-wide median would suppress spikes in high-price markets and under-flag spikes in low-price ones.
>
> Some observations exceeding the threshold are genuine crisis spikes — exactly the events the model is meant to anticipate. Automatic removal would erase the signal. Instead, flag them with a boolean column `price_outlier_flag` and leave the decision to the modelling stage.

### Gap filling: three-step imputation with method tracking

> **Decision:** After reindexing each series to a regular monthly grid, fill missing months in three steps and record the method used for each imputed month in `impute_method`:
>
> - **Step 1 — Temporal interpolation (log-space):** For gaps of 1–2 months flanked by observed values on both sides, interpolate in log-price space. Log-space produces geometrically-spaced interpolants consistent with multiplicative price dynamics and avoids negative values. No extrapolation before the first or after the last observed value.
> - **Step 2 — Scaled national fallback:** If still missing, estimate price as `series_ratio × national_median[commodity][month]`, where `series_ratio` is the median ratio of this series' observed prices to the national median over months where both are available. This preserves each market's typical premium or discount relative to the national price level. The national median is computed from observed prices only (`value_orig`), not from imputed values, to avoid circular dependencies.
> - **Step 3 — Cross-admin median:** If still missing, use the median of all available price values (including step 1 and 2 imputations) for that commodity-month across all markets.
>
> Months where all three steps fail remain as NaN with `price_structural_gap = True`.
>
> Columns tracked: `value_orig` (the original observed price; NaN for imputed months), `price` (the final imputed series), `impute_method` (`'observed'`, `'interp_time'`, `'scaled_national'`, `'cross_admin'`).
>
> **Why this approach:** Steps are ordered by how much information they require. Step 1 uses only the series itself and is the most reliable. Step 2 uses the series' historical relationship to national prices — it can fill long gaps as long as the national price is observed and the ratio is stable. Step 3 is the weakest fallback: it assumes the missing market tracked the national median that month, with no market-specific adjustment.
>
> Tracking `value_orig` and `impute_method` is essential: imputed values add uncertainty that should propagate into forecast intervals. A model trained on imputed months should weight them less or flag them for sensitivity analysis. Recording the method makes it possible to do this without guessing which months were imputed.



## Deferred to V2

### MD5 checksums for raw data

> The ingestion manifest records `hdx_last_modified` from the HDX API, which is sufficient to detect upstream dataset changes for V1. Adding MD5 checksums would enable byte-level verification but adds complexity not yet needed.



### FAO Food Balance Sheet API integration

> Commodity selection in V1 uses WFP monitoring frequency as a proxy for nutritional relevance, cross-referenced manually against FAO FBS documentation. A V2 improvement would automate this using the FAO FAOSTAT API (https://www.fao.org/faostat/en/#data/FBS) to pull kcal/capita/day by commodity and apply a caloric share threshold programmatically.
