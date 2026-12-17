#!/usr/bin/env python3
"""Configuration settings for X-Men Scraper."""

from __future__ import annotations
from pathlib import Path
from dataclasses import dataclass, field


@dataclass
class DatabaseConfig:
    """Database configuration."""
    db_path: str = "database/xmen.db"
    max_connections: int = 1  # SQLite single-threaded by default


@dataclass
class ScraperConfig:
    """Scraper configuration."""
    base_url_wiki: str = "https://marvel.fandom.com"
    base_url_marvel_com: str = "https://www.marvel.com"
    rate_limit_delay: float = 1.0  # Seconds between requests (respectful scraping)
    user_agent: str = "X-Men-Scraper/0.1 (+https://github.com/xmen-scraper)"
    max_pages_per_session: int = 50
    timeout: int = 30  # Request timeout in seconds


@dataclass
class OutputConfig:
    """Output configuration."""
    export_format: str = "json"  # json, csv, markdown
    include_metadata: bool = True
    include_source: bool = True


# Singleton config instance
_config_instance: Optional[ScraperConfig] = None


def get_scrape_config() -> ScraperConfig:
    """Get scraper configuration singleton."""
    global _config_instance
    if _config_instance is None:
        _config_instance = ScraperConfig()
    return _config_instance

