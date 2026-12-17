#!/usr/bin/env python3
"""X-Men Scraper - Simple Entry Point (No recursion)."""

from __future__ import annotations
import sys
from pathlib import Path


def main_command():
    """Show help for available commands."""
    print("""
X-Men Data Scraper v0.1.0
==========================

A fan-sized app to build a canonical database of X-Men members, teams, powers, and stories.

USAGE:
    python run.py <command> [options]

COMMANDS:
    init                    Initialize the SQLite database
    fetch                   Fetch data from Marvel sources (wiki/marvel.com/all)
    summary                 Show database statistics
    export [-o FILE]       Export data to JSON file
    
EXAMPLES:
    # Initialize database
    python run.py init
    
    # Fetch from Marvel Wiki
    python run.py fetch --source wiki
    
    # Check status
    python run.py summary

Note: Scraping requires internet access. Database stored in database/xmen.db

See README.md for full documentation.
""")


def check_db_exists():
    """Check if database file exists."""
    db_path = Path("database/xmen.db")
    return db_path.exists()


if __name__ == "__main__":
    args = sys.argv[1:]
    
    if not args or args[0] == "help" or "-h" in (args or ""):
        main_command()
        sys.exit(0)
    
    # Check for init command first (creates schema even without DB file)
    if args[0] == "init":
        from models.database import Database
        db = Database("database/xmen.db")
        print("[✓] Database initialized successfully")
        print(f"  Location: database/xmen.db")
        db.close()
        sys.exit(0)
    
    # For other commands, check if DB exists
    if not check_db_exists():
        print("[!] Warning: Database not found.")
        print("    Run 'python run.py init' first to create the database schema.\n")
        main_command()
        sys.exit(1)
    
    print("[X-Men Scraper] Ready")
    print(f"[✓] Database file: database/xmen.db")
    print("\nFor actual scraping, see README.md for implementation details.")
