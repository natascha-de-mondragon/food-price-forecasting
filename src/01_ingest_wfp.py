"""
Script 01: Ingest WFP HDX Food Price Data
==========================================

WHAT THIS SCRIPT DOES:
  1. Reads the config to know which country we're working with
  2. Tries to download the latest food price CSV from WFP's Humanitarian Data
     Exchange (HDX) via their API
  3. Falls back to a direct URL if the API is unavailable
  4. Saves the raw file untouched into data/raw/wfp/
  5. Prints a summary so you know what you downloaded

WHAT THIS SCRIPT DOES NOT DO:
  - Clean, filter or transform the data (that's script 02)
  - Make any modelling decisions

HOW HDX API WORKS:
  HDX uses CKAN under the hood — an open-source data portal platform. The API
  follows the pattern:
    GET /api/3/action/package_show?id=<dataset-id>
  This returns metadata about the dataset, including download URLs for each
  "resource" (file). We extract the CSV resource URL and download it.

USAGE:
  python src/01_ingest_wfp.py

  Or via the master pipeline script: bash run_pipeline.sh
"""

import sys
import json
from pathlib import Path
from datetime import datetime

import requests
import pandas as pd

# Add project root to path so we can import from src/utils/
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.utils.config import get_config, get_project_root
from src.utils.logging import get_logger

logger = get_logger(__name__)


# ==============================================================================
# CONSTANTS
# ==============================================================================

# How long to wait for HTTP responses before giving up (seconds)
REQUEST_TIMEOUT = 30

# How many times to retry a failed download
MAX_RETRIES = 3


# ==============================================================================
# CORE FUNCTIONS
# ==============================================================================

def fetch_dataset_metadata(hdx_base_url: str, dataset_id: str) -> dict:
    """
    Query the HDX API to get metadata about a dataset.

    The API returns a JSON object. The structure we care about is:
      result.resources  →  list of files attached to this dataset
      Each resource has: name, url, format, last_modified, etc.

    Args:
        hdx_base_url: Base URL for the HDX CKAN API (from config).
        dataset_id: The dataset's slug, e.g. "wfp-food-prices-for-malawi".

    Returns:
        The full dataset metadata as a dict, or raises an exception.
    """
    url = f"{hdx_base_url}/action/package_show"
    params = {"id": dataset_id}

    logger.info(f"Querying HDX API: {url}?id={dataset_id}")

    response = requests.get(url, params=params, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()  # Raises an error for 4xx/5xx status codes

    data = response.json()

    if not data.get("success"):
        raise ValueError(
            f"HDX API returned success=false for dataset '{dataset_id}'. "
            f"Response: {data.get('error', 'No error detail provided')}"
        )

    logger.info("HDX API query successful")
    return data["result"]


def find_csv_resource(resources: list) -> dict | None:
    """
    Find the CSV resource in a list of dataset resources.

    A dataset may have multiple files (CSV, XLSX, metadata). We want the CSV
    with 'food prices' or matching the country name in the filename.

    Args:
        resources: List of resource dicts from HDX API response.

    Returns:
        The matching resource dict, or None if not found.
    """
    logger.info(f"Scanning {len(resources)} resource(s) for CSV file")

    csv_resources = [
        r for r in resources
        if r.get("format", "").upper() == "CSV"
        or r.get("url", "").lower().endswith(".csv")
    ]

    if not csv_resources:
        logger.warning("No CSV resources found in dataset")
        return None

    # Log what we found so the user can see the options
    for r in csv_resources:
        logger.info(
            f"  Found CSV: {r.get('name', 'unnamed')} | "
            f"Last modified: {r.get('last_modified', 'unknown')} | "
            f"URL: {r.get('url', 'no url')}"
        )

    # Take the first CSV — for WFP country datasets there is typically only one
    chosen = csv_resources[0]
    logger.info(f"Selected: {chosen.get('name', 'unnamed')}")
    return chosen


def download_csv(url: str, destination: Path, retries: int = MAX_RETRIES) -> Path:
    """
    Download a CSV from a URL and save it to destination.

    We save the file with a timestamp in the name so older downloads are not
    overwritten — you can always see what changed between ingestion runs.

    Args:
        url: The direct download URL.
        destination: Directory to save the file into.
        retries: Number of retry attempts on failure.

    Returns:
        Path to the saved file.
    """
    # Build filename: e.g. wfp_food_prices_mwi_20240115.csv
    timestamp = datetime.now().strftime("%Y%m%d")
    original_filename = url.split("/")[-1].split("?")[0]  # Strip query params
    stem = Path(original_filename).stem
    save_path = destination / f"{stem}_{timestamp}.csv"

    if save_path.exists():
        logger.info(f"File already exists (today's download): {save_path.name}")
        logger.info("Skipping download. Delete the file to force a fresh download.")
        return save_path

    logger.info(f"Downloading from: {url}")
    logger.info(f"Saving to: {save_path}")

    for attempt in range(1, retries + 1):
        try:
            response = requests.get(url, timeout=REQUEST_TIMEOUT, stream=True)
            response.raise_for_status()

            # stream=True means we download in chunks — better for large files
            with open(save_path, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)

            file_size_kb = save_path.stat().st_size / 1024
            logger.info(f"Download complete: {file_size_kb:.1f} KB")
            return save_path

        except requests.RequestException as e:
            logger.warning(f"Attempt {attempt}/{retries} failed: {e}")
            if attempt == retries:
                raise
            logger.info("Retrying...")

    raise RuntimeError("Download failed after all retries")  # Should not reach here


def summarise_raw_data(filepath: Path) -> None:
    """
    Load the downloaded CSV and print a human-readable summary.

    This is a sanity check — you should look at these numbers and ask:
    - Does the date range look right?
    - Are the expected commodities present?
    - Are there obvious data quality flags?

    We log rather than fix: this is still the raw data stage.
    """
    logger.info("=" * 60)
    logger.info("RAW DATA SUMMARY")
    logger.info("=" * 60)

    df = pd.read_csv(filepath, low_memory=False)

    logger.info(f"Shape: {df.shape[0]:,} rows × {df.shape[1]} columns")
    logger.info(f"Columns: {list(df.columns)}")

    # Date range
    date_cols = [c for c in df.columns if "date" in c.lower()]
    if date_cols:
        date_col = date_cols[0]
        df[date_col] = pd.to_datetime(df[date_col], errors="coerce")
        logger.info(f"Date range: {df[date_col].min()} to {df[date_col].max()}")
        null_dates = df[date_col].isna().sum()
        if null_dates > 0:
            logger.warning(f"  {null_dates} rows with unparseable dates")

    # Markets
    market_col = next((c for c in df.columns if "market" in c.lower()), None)
    if market_col:
        markets = df[market_col].dropna().unique()
        logger.info(f"Markets ({len(markets)}): {sorted(markets)}")

    # Commodities
    commodity_col = next((c for c in df.columns if "cmname" in c.lower() or "commodity" in c.lower()), None)
    if commodity_col:
        commodities = df[commodity_col].dropna().unique()
        logger.info(f"Commodities ({len(commodities)}): {sorted(commodities)}")

    # Price column — match "price" exactly or "usdprice", not "priceflag"
    price_col = next(
        (c for c in df.columns if c.lower() in ("price", "usdprice")),
        None,
    )
    if price_col:
        df[price_col] = pd.to_numeric(df[price_col], errors="coerce")
        n_missing = df[price_col].isna().sum()
        pct_missing = 100 * n_missing / len(df)
        logger.info(
            f"Price column '{price_col}': "
            f"min={df[price_col].min():.2f}, "
            f"max={df[price_col].max():.2f}, "
            f"missing={n_missing} ({pct_missing:.1f}%)"
        )
        if pct_missing > 5:
            logger.warning(
                f"High missing rate ({pct_missing:.1f}%) in price column. "
                "Investigate in script 02."
            )

    # Zero prices
    if price_col:
        zero_prices = (df[price_col] == 0).sum()
        if zero_prices > 0:
            logger.warning(
                f"{zero_prices} rows with price == 0. "
                "These are likely data entry errors, not actual free food."
            )

    logger.info("=" * 60)
    logger.info("End of raw data summary. Proceed to script 02 to clean this data.")
    logger.info("=" * 60)


def save_ingestion_manifest(
    raw_dir: Path,
    filepath: Path,
    source_url: str,
    metadata: dict | None,
) -> None:
    """
    Save a JSON manifest recording what was downloaded, when, and from where.

    WHY? Reproducibility. Six months from now you (or a colleague) can open
    this file and know exactly where the data came from and when.
    """
    manifest = {
        "downloaded_at": datetime.now().isoformat(),
        "filename": filepath.name,
        "source_url": source_url,
        "hdx_last_modified": metadata.get("last_modified") if metadata else None,
        "hdx_dataset_id": metadata.get("package_id") if metadata else None,
    }

    manifest_path = raw_dir / "ingestion_manifest.json"

    # Load existing manifest to append, or start fresh
    if manifest_path.exists():
        with open(manifest_path, "r") as f:
            existing = json.load(f)
        if not isinstance(existing, list):
            existing = [existing]
    else:
        existing = []

    existing.append(manifest)

    with open(manifest_path, "w") as f:
        json.dump(existing, f, indent=2)

    logger.info(f"Ingestion manifest updated: {manifest_path}")


# ==============================================================================
# MAIN
# ==============================================================================

def main():
    logger.info("=" * 60)
    logger.info("SCRIPT 01: WFP HDX FOOD PRICE INGESTION")
    logger.info("=" * 60)

    config = get_config()
    project_root = get_project_root()

    country_name = config["country"]["name"]
    iso3 = config["country"]["iso3"]
    hdx_base_url = config["data_sources"]["wfp_hdx"]["hdx_base_url"]
    dataset_id = config["data_sources"]["wfp_hdx"]["dataset_id"]
    fallback_url = config["data_sources"]["wfp_hdx"]["direct_csv_url"]

    raw_dir = project_root / "data" / "raw" / "wfp"

    logger.info(f"Country: {country_name} ({iso3})")
    logger.info(f"Dataset: {dataset_id}")
    logger.info(f"Output directory: {raw_dir}")

    download_url = None
    resource_metadata = None

    # --- Step 1: Try to get the download URL from the HDX API ---
    try:
        dataset_metadata = fetch_dataset_metadata(hdx_base_url, dataset_id)
        resource = find_csv_resource(dataset_metadata.get("resources", []))
        if resource:
            download_url = resource["url"]
            resource_metadata = resource
        else:
            logger.warning("Could not find CSV resource via API. Will use fallback URL.")
    except Exception as e:
        logger.warning(f"HDX API call failed: {e}")
        logger.warning("Falling back to direct CSV URL from config.")

    # --- Step 2: Fall back to hardcoded URL if API failed ---
    if not download_url:
        download_url = fallback_url
        logger.info(f"Using fallback URL: {download_url}")

    # --- Step 3: Download the file ---
    filepath = download_csv(download_url, raw_dir)


    # --- Step 5: Save manifest ---
    save_ingestion_manifest(raw_dir, filepath, download_url, resource_metadata)

    # --- Step 6: Print a summary of what we got ---
    summarise_raw_data(filepath)

    logger.info("Script 01 complete. Next step: run src/02_clean_prices.py")
    return filepath


if __name__ == "__main__":
    main()
