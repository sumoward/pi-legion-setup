#!/usr/bin/env python3
"""Exact-match cache for doctor reports / repo index / test results.

Exact keys only: a lookup hits only on a byte-identical key. No
semantic or fuzzy matching, no code-answer cache, no learned index --
a near-miss is a miss. Stats expose the hit-rate metric.
"""
import hashlib, json, os
from pathlib import Path

DEFAULT_DIR = '~/pi-logs/exact-cache'


def _digest(kind, key):
    return hashlib.sha256(f'{kind}\0{key}'.encode('utf-8')).hexdigest()


class ExactCache:
    def __init__(self, directory=DEFAULT_DIR):
        self.dir = Path(os.path.expanduser(str(directory)))
        self.hits = 0
        self.misses = 0

    def _path(self, kind, key):
        return self.dir / f'{_digest(kind, key)}.json'

    def get(self, kind, key):
        """Hit only on an exact key match; anything else is a miss."""
        try:
            blob = json.loads(self._path(kind, key).read_text())
        except (OSError, ValueError):
            self.misses += 1
            return None
        if not isinstance(blob, dict) or blob.get('key') != str(key):
            # Defence in depth: digest collision or tampered file.
            self.misses += 1
            return None
        self.hits += 1
        return blob.get('value')

    def put(self, kind, key, value):
        p = self._path(kind, key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix('.tmp')
        tmp.write_text(json.dumps({'key': str(key), 'value': value},
                                  default=str))
        tmp.replace(p)

    def stats(self):
        total = self.hits + self.misses
        return {'hits': self.hits, 'misses': self.misses,
                'hitRate': round(self.hits / total, 3) if total else None}


def cached(cache, kind, key, compute):
    """Exact cache round-trip: hit returns stored value, miss computes."""
    value = cache.get(kind, key)
    if value is not None:
        return value, True
    value = compute()
    cache.put(kind, key, value)
    return value, False


def git_commit(root='.'):
    """HEAD sha for cache keys, or '' when git state is unavailable."""
    import subprocess
    try:
        out = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=root,
                             capture_output=True, text=True, timeout=10,
                             check=False)
        return out.stdout.strip() if out.returncode == 0 else ''
    except (OSError, subprocess.SubprocessError):
        return ''