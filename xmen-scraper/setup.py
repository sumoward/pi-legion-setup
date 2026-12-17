#!/usr/bin/env python3
"""X-Men Data Scraper - Setup and entry point."""

from __future__ import annotations

import os
from pathlib import Path


# Project metadata
PROJECT_NAME = "xmen-scraper"
DESCRIPTION = "A fan-sized app to collect X-Men member data from Marvel sources"
VERSION = "0.1.0"
AUTHORS = ["Your Name"]

# Storage path configuration
BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "database" / "xmen.db"


def setup_project() -> None:
    """Initialize project directories."""
    (BASE_DIR / "database").mkdir(exist_ok=True)
    (BASE_DIR / "logs").mkdir(exist_ok=True)
    (BASE_DIR / "scraper").mkdir(exist_ok=True)
    (BASE_DIR / "models").mkdir(exist_ok=True)
    (BASE_DIR / "api").mkdir(exist_ok=True)
    (BASE_DIR / "cli").mkdir(exist_ok=True)


if __name__ == "__main__":
    setup_project()
    print(f"[Xmen Scraper {VERSION}] Project initialized at {BASE_DIR}")
