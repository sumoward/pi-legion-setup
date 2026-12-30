#!/usr/bin/env python3
"""Keyword retrieval over local swarm files with honest freshness stamps.

Keyword search first: exact substring scan over local files (repo,
ledgers, PR notes, diary/journal, logs). Agentic or embedding search
is an optional supplement only (not bundled: no new deps, no payments).

Honesty rules:
- Every hit cites path + line and stamps source freshness: fresh /
  stale / unknown. Stale beats wrong: the least-fresh label wins the
  result set, so stale material is never presented as current truth.
- Nothing is invented: no matches means an empty result labelled
  unknown, never a guess. Unreadable files or missing mtimes are
  'unknown', not 'fresh'.
- Hidden files, links and files that hold credentials are never read,
  and secrets in a matching line are redacted.
"""
import argparse, json, os, re
from datetime import datetime, timezone
from pathlib import Path

from redaction import redact_line
from sandbox_policy import is_denied_read

STALE_AFTER_SECONDS = 6 * 3600  # ledger/log freshness horizon
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_LINE = 240


def _source_kind(path):
    name = path.name.lower()
    if 'ledger' in name:
        return 'ledger'
    if name.endswith('.log'):
        return 'log'
    if re.match(r'pr[-_]?\d', name) or 'pull-request' in name:
        return 'pr'
    if 'diary' in name or 'journal' in name:
        return 'diary'
    return 'repo'


def freshness(path, now=None, stale_after=STALE_AFTER_SECONDS):
    """Freshness stamp for one file: age + label, never guessed."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {'stamp': 'unknown', 'ageSeconds': None, 'mtime': ''}
    now_ts = (now or datetime.now(timezone.utc)).timestamp()
    age = max(0.0, now_ts - mtime)
    stamp = 'stale' if age > stale_after else 'fresh'
    return {'stamp': stamp, 'ageSeconds': round(age, 1),
            'mtime': datetime.fromtimestamp(mtime, timezone.utc).isoformat()}


def _worst(stamps):
    """Stale beats wrong: least-fresh label wins."""
    if 'stale' in stamps:
        return 'stale'
    if 'unknown' in stamps:
        return 'unknown'
    return 'fresh'


def _iter_files(roots):
    for root in roots:
        p = Path(os.path.expanduser(str(root)))
        # Only the name itself: a checkout may live below ~/.worktrees.
        if p.is_symlink() or (p.name.startswith('.') and p.name != '..'):
            continue
        if p.is_file():
            yield p
        elif p.is_dir():
            for folder, folders, names in os.walk(p):
                folders[:] = sorted(f for f in folders if not f.startswith('.'))
                for name in sorted(names):
                    if not name.startswith('.'):
                        yield Path(folder) / name


def search(query, roots, max_hits=20, now=None,
           stale_after=STALE_AFTER_SECONDS):
    """Keyword search with citations + freshness stamps. Pure file reads."""
    q = str(query or '').lower().strip()
    hits = []
    if q:
        for path in _iter_files(roots):
            if path.is_symlink() or is_denied_read(path)[0]:
                continue
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
                text = path.read_text(errors='replace')
            except OSError:
                continue
            fr = freshness(path, now=now, stale_after=stale_after)
            for i, line in enumerate(text.splitlines(), 1):
                # Redacted first, so a search cannot confirm a secret.
                line = redact_line(line.strip())
                if q in line.lower():
                    hits.append({'path': str(path), 'line': i,
                                 'text': line[:MAX_LINE],
                                 'source': _source_kind(path),
                                 'freshness': fr})
                    if len(hits) >= max_hits:
                        break
            if len(hits) >= max_hits:
                break
    stamps = {h['freshness']['stamp'] for h in hits}
    return {
        'query': q,
        'hits': hits,
        'hitCount': len(hits),
        # No matches / no sources: unknown, never invented.
        'freshness': _worst(stamps) if stamps else 'unknown',
        'stale': 'stale' in stamps,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('query')
    ap.add_argument('roots', nargs='*', default=['.'])
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    out = search(a.query, a.roots)
    print(json.dumps(out, indent=2) if a.json else
          '\n'.join(f"{h['path']}:{h['line']} [{h['source']}/"
                    f"{h['freshness']['stamp']}] {h['text']}"
                    for h in out['hits']) or
          f"no matches ({out['freshness']}; nothing invented)")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
