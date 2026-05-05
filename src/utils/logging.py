"""
Shared logging setup for all pipeline scripts.

WHY STRUCTURED LOGGING?
Print statements disappear when you close the terminal. A logger writes to both
the terminal AND a timestamped log file in logs/. When something breaks in a
pipeline you ran last week, you can read exactly what happened.

HOW TO USE IN ANY SCRIPT:
    from src.utils.logging import get_logger
    logger = get_logger(__name__)   # __name__ gives the script's module name
    logger.info("Starting ingestion")
    logger.warning("Missing values in column X")
    logger.error("Download failed: ...")
"""
import logging
import sys
from datetime import datetime
from pathlib import Path


def get_logger(name: str, log_level: str = "INFO") -> logging.Logger:
    """
    Create a logger that writes to both the terminal and a log file.

    Args:
        name: Usually pass __name__ — becomes the logger's identifier.
        log_level: Matches config.yaml pipeline.log_level.
    """
    logger = logging.getLogger(name)

    # Avoid adding duplicate handlers if this function is called multiple times.
    if logger.handlers:
        return logger

    logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))

    # Format: timestamp | script name | level | message
    fmt = logging.Formatter(
        fmt="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Handler 1: Print to terminal
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(fmt)
    logger.addHandler(console_handler)

    # Handler 2: Write to logs/ directory
    logs_dir = Path(__file__).resolve().parents[2] / "logs"
    logs_dir.mkdir(exist_ok=True)

    # One log file per day — keeps things manageable
    log_filename = logs_dir / f"pipeline_{datetime.now().strftime('%Y%m%d')}.log"
    file_handler = logging.FileHandler(log_filename, encoding="utf-8")
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    return logger
