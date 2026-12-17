# X-Men Data Scraper 🎭

> **Status: parked / incomplete (preserved 17 December 2026).**
> This was started by Brian's Pi Swarm on 16 December 2026 and preserved in
> this repository so it can be picked up again later. What exists: the SQLite
> schema (`models/database.py`), a CLI (`cli/main.py`), config, a scraper base
> class (`scraper/base.py`), and example data with seven members (Cyclops,
> Wolverine, Professor X, Jean Grey, Storm, Beast, Nightcrawler) in
> `example_data.py`. What does **not** exist yet: actual scraping — the planned
> `wiki.py` / `marvel_com.py` scrapers were never written, and the teams,
> powers, stories and junction tables are empty. The generated
> `database/xmen.db` is not committed; recreate it from `example_data.py`.
>
> TODO when resumed:
> - Implement a real source scraper (respecting the source's terms/robots).
> - Populate teams, powers, stories and their junction tables.
> - Add tests beyond `test_db_init.py` and a CI workflow.
> - Decide whether this stays a local canonical database or grows a UI/API.

A fan-sized application to build a canonical database of X-Men members, teams, powers, and stories. This tool scrapes data from Marvel-related sources (Marvel Wiki, Marvel.com) and stores it in SQLite for local analysis and querying.

## Features

- ✅ Canonical member database with alternate names and first appearances
- ✅ Teams tracking (X-Men, Avengers, Defenders, etc.)
- ✅ Powers/abilities catalog with type classification
- ✅ Stories/comics/movie appearances
- ✅ SQLite storage (lightweight, portable)
- ✅ CLI interface for easy operation
- ✅ Modular scraper design for multiple sources

## Installation

### Quick Start (Python 3.8+)

```bash
# Clone or navigate to project directory
cd xmen-scraper

# Create virtual environment (recommended)
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Initialize database
xmen-scraper init

# Fetch data from sources
xmen-scraper fetch --source wiki

# Show summary
xmen-scraper summary
```

### Using pip (if making a package)

```bash
pip install -e .
```

## Usage

### Commands

```bash
# Initialize the database with schema
xmen-scraper init

# Fetch X-Men data from specified source
xmen-scraper fetch --source wiki          # Marvel Wiki
xmen-scraper fetch --source marvel.com     # Marvel.com official
xmen-scraper fetch --source all            # Both sources

# Export data to JSON file
xmen-scraper export --output xmen-data.json

# Check database summary
xmen-scraper summary
```

### Programmatic Usage

```python
from models.database import Database
from scraper.base import MarvelWikiScraper

# Get database instance
db = Database("database/xmen.db")

# Create and run scraper
scraper = MarvelWikiScraper(db_path="database/xmen.db")
members = scraper.fetch_all_members()

# Store in database
scraper.store(members)

# Query database
cursor = db.conn.cursor()
cursor.execute("SELECT name, real_name FROM members WHERE id = ?", (1,))
member = cursor.fetchone()
```

## Project Structure

```
xmen-scraper/
├── cli/                  # Command-line interface
│   ├── __init__.py
│   └── main.py           # CLI entry point
├── models/               # Database models
│   └── database.py       # SQLite schema and connection
├── scraper/              # Data scraping logic
│   ├── base.py           # Base scraper classes
│   ├── wiki.py           # Marvel Wiki scraper (to be implemented)
│   └── marvel_com.py     # Marvel.com scraper (to be implemented)
├── database/             # SQLite database files
│   └── xmen.db
├── logs/                 # Log files
├── setup.py              # Setup utilities
├── requirements.txt      # Python dependencies
└── README.md             # This file
```

## Database Schema

### Tables

1. **members** - Canonical X-Men character list
   - `id` (PRIMARY KEY)
   - `name` (unique display name)
   - `real_name` (e.g., "Scott Summers")
   - `alias_names` (JSON array of variants)
   - `first_appearance` (comics issue, movie, etc.)
   - `powers` (initial powers description)
   - `teams` (JSON array of team names)
   - `status` (active/deceased/resurrected/etc.)

2. **teams** - Team information
   - `id`, `name`, `alias_names`, `first_appearance`
   - `description`, `members_count`

3. **powers** - Unique abilities catalog
   - `id`, `name` (unique)
   - `type` (energy, physical, telepathic, etc.)
   - `description`, `source`

4. **member_powers** - Junction table for member-powers relationships

5. **stories** - Comics, movies, TV appearances
   - `title`, `type` (comic/movie/tv), `year`
   - `description`, `featured_members` (JSON)

6. **stories_members / stories_teams** - Junction tables

## Implementation Notes

### Source Selection

- **Marvel Wiki** (comics.fandom.com): Best for structured, canonical character data with detailed entries
- **Marvel.com**: Official source but often requires authentication or complex scraping
- Both can be combined for comprehensive coverage

### Rate Limiting

Always respect:
- robots.txt rules on target sites
- Rate limits (recommend max 1 request per second)
- User-agent headers identifying your scraper

### Data Normalization

The scraper normalizes data to avoid duplicates:
- Characters with same real name but different aliases are separate entries
- First appearance is stored as-is from source
- Powers can be shared across multiple members

## Future Enhancements

- [ ] Async scraping with aiohttp for faster collection
- [ ] Web API endpoint (FastAPI) for querying
- [ ] GUI interface with Streamlit or Dash
- [ ] Automatic markdown report generation
- [ ] Integration with existing Marvel API if available
- [ ] Duplicate detection and merging utilities
- [ ] Export to CSV, JSON-LD formats

## License

MIT License - Feel free to use, modify, and distribute.

## Contributing

This is a fan project! Contributions welcome:
1. Create issue for bugs/enhancements
2. Fork and submit pull requests
3. Add support for new Marvel characters/teams

---

Built with ❤️ for X-Men fans everywhere. 🦸‍♂️🦸‍♀️
