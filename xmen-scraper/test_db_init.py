#!/usr/bin/env python3
"""Test database initialization."""

from pathlib import Path
from models.database import Database


def test_database_initialization():
    """Test that database creates correctly."""
    db = Database("database/xmen.db")
    print("[TEST] Database initialized successfully")
    print(f"  Path: {db.db_path}")
    
    # Verify tables exist
    cursor = db.conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = [row[0] for row in cursor.fetchall()]
    
    expected_tables = ['members', 'teams', 'powers', 'member_powers', 
                       'stories', 'stories_members', 'stories_teams']
    
    missing = set(expected_tables) - set(tables)
    if missing:
        print(f"[FAIL] Missing tables: {missing}")
        return False
    
    print(f"[PASS] All tables present: {tables}")
    db.close()
    return True


if __name__ == "__main__":
    import sys
    success = test_database_initialization()
    sys.exit(0 if success else 1)
