#!/usr/bin/env python3
"""Example X-Men data for demonstration."""

from __future__ import annotations
import sqlite3
from pathlib import Path


def populate_example_members(db_path: str = "database/xmen.db") -> None:
    """Populate database with example X-Men characters."""
    
    # Use the database module which auto-creates tables
    from models.database import get_database
    
    db = get_database(db_path)
    conn = db.conn
    cursor = conn.cursor()
    
    # Example members - popular X-Men characters
    example_members = [
        {
            'id': '1',
            'name': 'Cyclops',
            'real_name': 'Scott Summers',
            'alias_names': "['Scarlet', 'Fireman']",
            'first_appearance': "X-Men #1 (1963)",
            'powers': "Optic blasts, enhanced vision",
            'teams': "['X-Men', 'Avengers', 'Fantastic Four']",
            'status': 'active'
        },
        {
            'id': '2',
            'name': 'Wolverine',
            'real_name': 'James Howlett',
            'alias_names': "['Logan', 'Weapon X']",
            'first_appearance': "The Incredible Hulk #180 (1974)",
            'powers': "Regeneration, adamantium claws",
            'teams': "['X-Men', 'Avengers', 'Fearless Defenders']",
            'status': 'active'
        },
        {
            'id': '3',
            'name': 'Professor X',
            'real_name': 'Charles Xavier',
            'alias_names': "['X', 'The Cerebro-Man']",
            'first_appearance': "X-Men #1 (1963)",
            'powers': "Telepathy, mental communication",
            'teams': "['X-Men']",
            'status': 'active'
        },
        {
            'id': '4',
            'name': 'Jean Grey',
            'real_name': 'Jean Grey',
            'alias_names': "['Phoenix', 'Marla Davidson']",
            'first_appearance': "X-Men #1 (1963)",
            'powers': "Telepathy, telekinesis",
            'teams': "['X-Men', 'Dark Phoenix']",
            'status': 'resurrected'
        },
        {
            'id': '5',
            'name': 'Storm',
            'real_name': 'Ororo Munroe',
            'alias_names': "['Golden Girl', 'White Witch']",
            'first_appearance': "Giant-Size X-Men #1 (1975)",
            'powers': "Weather control, flight",
            'teams': "['X-Men', 'Avengers']",
            'status': 'active'
        },
        {
            'id': '6',
            'name': 'Beast',
            'real_name': 'Hank McCoy',
            'alias_names': "['Cerebro II', 'Grey Wizard']",
            'first_appearance': "X-Men #1 (1963)",
            'powers': "Superhuman strength, agility",
            'teams': "['X-Men', 'Fantastic Four']",
            'status': 'active'
        },
        {
            'id': '7',
            'name': 'Nightcrawler',
            'real_name': 'Kurt Wagner',
            'alias_names': "['Lupine', 'Kurt Koester']",
            'first_appearance': "Giant-Size X-Men #1 (1975)",
            'powers': "Teleportation, agility",
            'teams': "['X-Men']"
        },
    ]
    
    for member in example_members:
        cursor.execute("""
            INSERT OR REPLACE INTO members (
                id, name, real_name, alias_names, first_appearance, 
                powers, teams, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            member['id'],
            member['name'],
            member['real_name'],
            member['alias_names'],
            member['first_appearance'],
            member['powers'],
            member['teams'],
            member.get('status', 'active')
        ))
    
    conn.commit()
    print(f"[✓] Added {len(example_members)} example members to database")
    print("\nSample X-Men characters loaded:")
    for m in example_members[:3]:
        print(f"  - {m['name']} ({m['real_name']})")
    
    # Close connection
    if db:
        db.close()


if __name__ == "__main__":
    populate_example_members()
