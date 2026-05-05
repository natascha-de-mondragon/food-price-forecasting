"""
Utilities for loading and accessing the pipeline config.

WHY A SEPARATE CONFIG LOADER?
Every script needs the config. If each script loaded YAML independently, we'd
have to update the path in every file if it ever moved. Instead, each script
calls get_config() and gets back a dict. The path is defined in one place.
"""
import yaml
from pathlib import Path

# The config lives at the project root. This file lives at src/utils/config.py,
# so we go up two levels (utils → src → project root) to find it.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = PROJECT_ROOT / "config.yaml"


def get_config() -> dict:
    """Load and return the pipeline config as a Python dictionary."""
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(
            f"Config file not found at {CONFIG_PATH}. "
            "Make sure you are running from within the project directory."
        )
    with open(CONFIG_PATH, "r") as f:
        return yaml.safe_load(f)


def get_project_root() -> Path:
    return PROJECT_ROOT
