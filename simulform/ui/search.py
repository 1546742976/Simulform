"""Offline ranking shared by the command search and the experiment finder."""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

_SHORTCUT = re.compile(r"(?:ctrl|alt|shift)+(?:[a-z0-9]|f\d{1,2})")


def normalized(value: str) -> str:
    """Treat I²C, i2c and Ｉ２Ｃ alike, retaining model numbers."""
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


@lru_cache(maxsize=1)
def _terms(query):
    terms = tuple(term for part in query.split() if (term := normalized(part)))
    joined = "".join(terms)
    return (
        (joined,) if _SHORTCUT.fullmatch(joined) or re.fullmatch("(?:ctrl|shift|alt)+", joined) else terms
    )


# Home and lab share hundreds of model fields and their aliases. Keep both
# catalogues warm between keystrokes, while bounding dynamic user labels.
@lru_cache(maxsize=8192)
def _field(value):
    words = re.findall("[a-z0-9]+", unicodedata.normalize("NFKC", value).casefold())
    return normalized(value), words, "".join(word[0] for word in words)


def _literal(term, text, words):
    if term not in text:
        return False
    # Keep IR from matching pair, and SPI from matching every ngspice example.
    if term.isascii() and term.isalpha() and len(term) <= 3:
        return any(w.startswith(term) or (len(term) == 3 and w.endswith(term)) for w in words)
    return True


def _near(a, b, budget):
    """At most two edits, counting an adjacent key swap as one edit."""
    if abs(len(a) - len(b)) > budget:
        return False
    if not budget:
        return a == b
    for i, (x, y) in enumerate(zip(a, b, strict=False)):
        if x == y:
            continue
        a, b = a[i:], b[i:]
        return (
            (a[:2] == b[1::-1] and _near(a[2:], b[2:], budget - 1))
            or _near(a[1:], b[1:], budget - 1)
            or _near(a[1:], b, budget - 1)
            or _near(a, b[1:], budget - 1)
        )
    return True


def _gaps(term, text):
    """Match a short span, without skipping a model digit such as the 8 in RS-485."""
    # Three-letter protocols are easily assembled from unrelated pinyin syllables.
    width = len(term) + min(8, len(term) + 1)
    if term.isascii() and term.isalpha():
        if not text.startswith(term[0]):
            return None
        text = text[:4] if len(term) == 3 else text[:width]
    numbered = any(c.isdigit() for c in term)
    start = text.find(term[0])
    while start >= 0:
        pos = start
        for c in term[1:]:
            nxt = text.find(c, pos + 1, start + width)
            if nxt < 0 or (numbered and any(k.isdigit() for k in text[pos + 1 : nxt])):
                break
            pos = nxt
        else:
            return pos - start + 1 - len(term)
        start = text.find(term[0], start + 1)
    return None


def _score(term, field):
    text, words, initials = field
    if term == text:
        return 1000
    if _SHORTCUT.fullmatch(text):
        # Ctrl+W must not offer Ctrl+O, and Ctrl+S is not Ctrl+Shift+L.
        return 900 if text.startswith(term) and not _SHORTCUT.fullmatch(term) else 0
    if _literal(term, text, words):
        return 900 if text.startswith(term) else 830
    if len(term) < 2 or len(term) > 48:
        return 0
    if term == initials:
        return 750
    latin = term.isascii() and term.isalpha()
    if latin and len(words) > 1 and text.isascii() and text.isalpha():
        words = [text, *words]
    if len(term) >= 3 or not term.isascii():
        for candidate in words if latin else (text,):
            gaps = _gaps(term, candidate)
            if gaps is not None:
                return 700 - 8 * gaps
    if latin:
        for word in words:
            # A substitution in a short protocol name can change its meaning.
            n = min(len(term), len(word))
            if len(term) == len(word) == 3 and sorted(term) == sorted(word) and _near(term, word, 1):
                return 600
            if word.isalpha() and n >= 4 and _near(term, word, 2 if n >= 8 else 1):
                return 600
    return 0


def rank(query: str, title: str, aliases: tuple[str, ...] = (), detail: str = "") -> int | None:
    """Higher scores rank first. Each word must match at least one field."""
    if not query.strip():
        return 0
    if len(query) > 256:
        return None
    terms = _terms(query)
    if not terms:
        return None
    fields = [_field(s) for s in (title, *aliases) if s]
    joined = "".join(terms)
    for i, (text, _, _) in enumerate(fields):
        if joined == text:
            return 1200 if not i else 1100
    total = 0
    for term in terms:
        score = max((_score(term, f) - (40 if i else 0) for i, f in enumerate(fields)), default=0)
        if not score:
            # Do not assemble unrelated letters across sentences in long help text.
            text, words, _ = _field(detail)
            if not _literal(term, text, words):
                return None
            score = 450
        total += score
    return total // len(terms)


def ranked(query: str, entries) -> list:
    """Preserve catalogue order for ties, including saved experiments."""
    if not query.strip():
        return list(entries)
    hits = []
    for entry in entries:
        score = rank(query, entry.title, entry.aliases, entry.detail)
        if score is not None:
            hits.append((score, entry))
    hits.sort(key=lambda hit: hit[0], reverse=True)
    return [entry for _, entry in hits]
