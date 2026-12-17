#!/usr/bin/env python3
"""X-Men Scraper CLI - Main entry point."""

from __future__ import annotations
import argparse
from pathlib import Path
from typing import Optional
import sys


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="X-Men Data Scraper - Build a canonical database of X-Men members, teams, powers, and stories"
    )
    
    subparsers = parser.add_subparsers(dest='command', help='Available commands')
    
    # Initialize database command
    init_parser = subparsers.add_parser('init', help='Initialize the database')
    init_parser.set_defaults(func=cmd_init)
    
    # Fetch all data command
    fetch_parser = subparsers.add_parser('fetch', help='Fetch X-Men data from sources')
    fetch_parser.add_argument('--source', choices=['wiki', 'marvel.com', 'all'], 
                            default='all', help='Data source to scrape (default: all)')
    fetch_parser.set_defaults(func=cmd_fetch)
    
    # Show summary command
    summary_parser = subparsers.add_parser('summary', help='Show database summary')
    summary_parser.set_defaults(func=cmd_summary)
    
    # Export command
    export_parser = subparsers.add_parser('export', help='Export data to JSON')
    export_parser.add_argument('--output', '-o', type=str, default=None, help='Output file path')
    export_parser.set_defaults(func=cmd_export)
    
    return parser.parse_args()


def cmd_init(args: argparse.Namespace) -> None:
    """Initialize database and show schema."""
    from models.database import Database
    
    db = Database("database/xmen.db")
    print("[X-Men Database] Schema initialized successfully")
    print(f"  Location: database/xmen.db")
    print("\nTables created:")
    print("  - members (id, name, real_name, alias_names, first_appearance, powers, teams, status)")
    print("  - teams (name, alias_names, first_appearance, description, members_count)")
    print("  - powers (name, type, description, source)")
    print("  - member_powers (member_id, power_id, strength_level)")
    print("  - stories (title, type, year, description, featured_members, teams)")
    print("\nDatabase ready for data collection!")


def cmd_fetch(args: argparse.Namespace) -> None:
    """Fetch X-Men data from sources."""
    print("[X-Men Scraper] Fetching data from:", args.source)
    
    # TODO: Implement actual scraping here using base scraper classes
    # For now, show placeholder
    
    db_file = "database/xmen.db"
    if not Path(db_file).exists():
        print(f"[ERROR] Database not found at {db_file}. Run 'xmen-scraper init' first.")
        sys.exit(1)
    
    print(f"[INFO] Database file: {db_file}")
    print("[TODO] Implement scraping logic here")
    print("\nSupported sources:")
    print("  - Marvel Wiki (comics.fandom.com)")
    print("  - Marvel.com official site")
    print("\nNote: Scraping requires careful rate limiting and respect for robots.txt")


def cmd_summary(args: argparse.Namespace) -> None:
    """Show database summary."""
    from models.database import Database
    
    db = Database("database/xmen.db")
    
    try:
        cursor = db.conn.cursor()
        
        print("\n[Database Summary]")
        print("=" * 60)
        
        # Count records
        cursor.execute("SELECT COUNT(*) as total FROM members")
        member_count = cursor.fetchone()['total']
        
        cursor.execute("SELECT COUNT(*) as total FROM teams")
        team_count = cursor.fetchone()['total']
        
        cursor.execute("SELECT COUNT(*) as total FROM powers")
        power_count = cursor.fetchone()['total']
        
        print(f"  Members: {member_count}")
        print(f"  Teams: {team_count}")
        print(f"  Powers: {power_count}")
        
        if args.command != 'summary':
            db.close()
    except sqlite3.Error as e:
        print(f"[ERROR] Database error: {e}")


def cmd_export(args: argparse.Namespace) -> None:
    """Export database to JSON."""
    from models.database import Database
    import json
    
    if args.output:
        with open(args.output, 'w') as f:
            db = Database("database/xmen.db")
            
            cursor = db.conn.cursor()
            
            for table in ['members', 'teams', 'powers', 'stories']:
                cursor.execute(f"SELECT * FROM {table}")
                rows = cursor.fetchall()
                records = [dict(row) for row in rows]
                
                f.write(f"\n# {table.upper()} records ({len(records)})\n")
                json.dump({table: records}, f, indent=2)
            
            db.close()


def main():
    """Main entry point."""
    args = parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
