#!/usr/bin/env python3
"""X-Men Database Models and Initialization."""

from __future__ import annotations
import sqlite3
from pathlib import Path
from typing import Optional, Union


def to_path(path: Union[str, Path]) -> Path:
    """Convert string or Path to Path object."""
    if isinstance(path, str):
        return Path(path)
    return path


class Database:
    """SQLite Database handler for X-Men data."""
    
    def __init__(self, db_path: Union[str, Path] = "xmen.db") -> None:
        self.db_path = to_path(db_path)
        # Create parent directories if needed
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.connect()
        
    def connect(self) -> sqlite3.Connection:
        """Create database connection."""
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        return self.conn
    
    def create_tables(self) -> None:
        """Create all database tables."""
        cursor = self.conn.cursor()
        
        # Members table - canonical list of X-Men characters
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                real_name TEXT,
                alias_names TEXT,
                first_appearance TEXT,
                powers TEXT,
                teams TEXT,
                status TEXT DEFAULT 'active',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Teams table - X-Men teams and variants
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS teams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                alias_names TEXT,
                first_appearance TEXT,
                description TEXT,
                members_count INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Powers table - Unique powers/abilities
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS powers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                type TEXT,
                description TEXT,
                source TEXT
            )
        """)
        
        # Member_Powers junction table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS member_powers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                member_id INTEGER NOT NULL,
                power_id INTEGER NOT NULL,
                strength_level TEXT DEFAULT 'primary',
                FOREIGN KEY (member_id) REFERENCES members(id),
                FOREIGN KEY (power_id) REFERENCES powers(id),
                UNIQUE (member_id, power_id)
            )
        """)
        
        # Stories table - Comics, movies, appearances
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS stories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT UNIQUE NOT NULL,
                type TEXT,
                year INTEGER,
                description TEXT,
                featured_members TEXT,
                teams TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Stories_Members junction table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS stories_members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                story_id INTEGER NOT NULL,
                member_id INTEGER NOT NULL,
                FOREIGN KEY (story_id) REFERENCES stories(id),
                FOREIGN KEY (member_id) REFERENCES members(id),
                UNIQUE (story_id, member_id)
            )
        """)
        
        # Stories_Teams junction table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS stories_teams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                story_id INTEGER NOT NULL,
                team_id INTEGER NOT NULL,
                FOREIGN KEY (story_id) REFERENCES stories(id),
                FOREIGN KEY (team_id) REFERENCES teams(id),
                UNIQUE (story_id, team_id)
            )
        """)
        
        self.conn.commit()
    
    def close(self) -> None:
        """Close database connection."""
        if hasattr(self, 'conn'):
            self.conn.close()


# Singleton instance
_db_instance: Optional[Database] = None


def get_database(db_path: Union[str, Path] = "xmen.db") -> Database:
    """Get or create database singleton instance."""
    global _db_instance
    if _db_instance is None:
        _db_instance = Database(to_path(db_path))
        _db_instance.create_tables()
    return _db_instance
