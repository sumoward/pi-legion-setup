"""Tokenator colours on the History, Build Ledger and local Voice pages.

The pages keep their CSS inline, so this reads each <style> block and
checks it against the tokenator palette that swarm-history/live.html
already uses under data-theme=tokenator. Stdlib only.
"""
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))

import build_ledger as ledger
import server
import voice


def ledger_page():
    """Render the Build Ledger page from empty temp-dir sources.

    Rendering also proves the ledger page still builds after the edit.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        data = ledger.payload(ledger=root / 'build-ledger.jsonl',
                              cost_ledger=root / 'cost-ledger.jsonl',
                              queue_root=root / 'queue',
                              eval_root=root / 'eval')
    return ledger.render_html(data)


PAGES = {
    'history': server.PAGE,
    'build_ledger': ledger_page(),
    'voice': voice.PAGE,
}

# The four light-theme page colours that must be gone everywhere.
OLD_PAGE_COLOURS = ('#fff1e5', '#fff8f0', '#e6f2f2', '#33302e')
# Old accents and font: gone from the CSS. (#990f3d also remains in a
# server.py script-set outline, which is out of scope for this task.)
OLD_CSS_COLOURS = OLD_PAGE_COLOURS + ('#990f3d', '#0d7680', '#666', 'Georgia')

# Tokenator text/background pairs; every one must clear WCAG AA 4.5:1.
# Filled state badges use dark #0b0e13 text on the accent, so the blue
# and red pairs double as badge checks (white on those fails at 2-3:1).
PAIRS = (
    ('#c7cdd6', '#0b0e13'),  # text on page background   (~12.1)
    ('#8a94a3', '#0b0e13'),  # muted on page background  (~6.3)
    ('#c7cdd6', '#171c24'),  # text on cards             (~10.7)
    ('#8a94a3', '#171c24'),  # muted on cards            (~5.6)
    ('#ffffff', '#b3121f'),  # white on button            (~6.9)
    ('#4db8ff', '#0b0e13'),  # blue accent on background  (~8.9)
    ('#ff4d5e', '#0b0e13'),  # red accent on background   (~6.0)
)


def style_of(page):
    match = re.search(r'<style>(.*?)</style>', page, re.S)
    if not match:
        raise AssertionError('page has no <style> block')
    return match.group(1)


def _linear(v):
    v /= 255
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def luminance(colour):
    r, g, b = (int(colour[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * _linear(r) + 0.7152 * _linear(g) + 0.0722 * _linear(b)


def contrast(fg, bg):
    lo, hi = sorted((luminance(fg), luminance(bg)))
    return (hi + 0.05) / (lo + 0.05)


class TokenatorTheme(unittest.TestCase):
    def test_tokenator_background_and_dark_scheme(self):
        for name, page in PAGES.items():
            css = style_of(page)
            with self.subTest(page=name):
                self.assertIn('#0b0e13', css)
                self.assertIn('color-scheme:dark', css)

    def test_old_page_colours_gone_everywhere(self):
        for name, page in PAGES.items():
            for colour in OLD_PAGE_COLOURS:
                with self.subTest(page=name, colour=colour):
                    self.assertNotIn(colour, page)

    def test_old_accents_and_font_gone_from_css(self):
        for name, page in PAGES.items():
            css = style_of(page)
            for colour in OLD_CSS_COLOURS:
                with self.subTest(page=name, colour=colour):
                    self.assertNotIn(colour, css)

    def test_system_sans_font(self):
        for name, page in PAGES.items():
            with self.subTest(page=name):
                self.assertIn('sans-serif', style_of(page))

    def test_pairs_reach_wcag_aa_contrast(self):
        for fg, bg in PAIRS:
            with self.subTest(pair=(fg, bg)):
                self.assertGreaterEqual(contrast(fg, bg), 4.5)


if __name__ == '__main__':
    unittest.main()
