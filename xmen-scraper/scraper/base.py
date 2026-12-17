#!/usr/bin/env python3
"""Base Scraper Classes."""

from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Optional, List
from dataclasses import dataclass
import sqlite3


@dataclass
class XMenEntity:
    """Base data class for X-Men entities."""
    id: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    created_at: str = ""


class Scraper(ABC):
    """Abstract base scraper class."""
    
    def __init__(self, db_path: str = "xmen.db"):
        self.db = sqlite3.connect(db_path)
        self.db.row_factory = sqlite3.Row
    
    @abstractmethod
    def fetch(self) -> List[XMenEntity]:
        """Fetch data from source."""
        pass
    
    def store(self, entities: List[XMenEntity]) -> int:
        """Store fetched entities in database."""
        count = len(entities)
        for entity in entities:
            try:
                self.db.execute(
                    "INSERT OR REPLACE INTO members (id, name, real_name, first_appearance, status) VALUES (?, ?, ?, ?, ?)",
                    (entity.id, entity.name, getattr(entity, 'real_name', None), 
                     getattr(entity, 'first_appearance', ''), 'active')
                )
            except sqlite3.IntegrityError:
                pass  # Already exists
        self.db.commit()
        return count
    
    def close(self) -> None:
        """Close database connection."""
        self.db.close()


class MarvelWikiScraper(Scraper):
    """Scraper for Marvel Wiki data (best for canonical info)."""
    
    def __init__(self, db_path: str = "xmen.db"):
        super().__init__(db_path)
        self.base_url = "https://marvel.fandom.com"
    
    def fetch_all_members(self) -> List[XMenEntity]:
        """Fetch all X-Men members from Marvel Wiki."""
        # This would be implemented with requests/BeautifulSoup
        # For now, return empty list (implementation placeholder)
        return []


class MarvelComScraper(Scraper):
    """Scraper for Marvel.com official data."""
    
    def __init__(self, db_path: str = "xmen.db"):
        super().__init__(db_path)
        self.base_url = "https://www.marvel.com"
