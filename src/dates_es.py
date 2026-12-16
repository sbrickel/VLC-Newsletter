"""Spanish / Catalan / Valencian date and date-range parsing.

Several sources publish ranges in prose ("15 dic. 2026 – 05 abr. 2027",
"18 y 19 dic. 2026", "De 18 de novembre de 2026 a 6 de gener de 2027") that
dateutil can't read (it only knows English month names). This handles the
formats we actually meet, and nothing more.
"""
import re
from datetime import datetime

MONTHS = {}
for _num, _names in enumerate([
    ("enero", "ene", "gener", "gen"),
    ("febrero", "feb", "febrer"),
    ("marzo", "mar", "març", "marc"),
    ("abril", "abr"),
    ("mayo", "may", "maig"),
    ("junio", "jun", "juny"),
    ("julio", "jul", "juliol"),
    ("agosto", "ago", "agost"),
    ("septiembre", "setiembre", "sep", "sept", "setembre", "set"),
    ("octubre", "oct"),
    ("noviembre", "nov", "novembre"),
    ("diciembre", "dic", "desembre", "des"),
], start=1):
    for _n in _names:
        MONTHS[_n] = _num

_MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))

# day [de] month [de] [year]  — e.g. "15 dic. 2026", "6 de gener de 2027"
_FULL = re.compile(
    rf"(?<!\d)(\d{{1,2}})\s*(?:de\s+|d['’]\s*)?({_MONTH_ALT})\b\.?(?:\s*(?:de\s+)?(\d{{4}}))?",
    re.IGNORECASE,
)
# a bare day directly before a full date: "18 y 19 dic.", "del 15 al 20 de marzo"
_BARE_BEFORE = re.compile(r"(?<!\d)(\d{1,2})\s*(?:y|i|al|a|-|–|—)\s*$", re.IGNORECASE)


def _mk(day, month, year):
    try:
        return datetime(year, month, day)
    except ValueError:
        return None


def parse_range(text, default_year=None):
    """Returns (start, end) as datetimes at midnight, or None if no date is
    found. A single date returns (d, d). A missing year is taken from the
    other end of the range, then from `default_year`."""

    text = text or ""
    matches = list(_FULL.finditer(text))
    if not matches:
        return None

    parts = []  # [day, month, year|None]
    first = matches[0]
    bare = _BARE_BEFORE.search(text[: first.start()])
    if bare:
        parts.append([int(bare.group(1)), MONTHS[first.group(2).lower()], None])
    # Only the first one or two dates matter; later ones are usually repeated
    # schedule text ("Dissabte i diumenge d'11:00 a 21:00").
    for m in (matches[:1] if bare else matches[:2]):
        parts.append([int(m.group(1)), MONTHS[m.group(2).lower()],
                      int(m.group(3)) if m.group(3) else None])

    # A bare start day shares month with the end date's month.
    if len(parts) == 2 and parts[0][2] is None and parts[1][2] is not None:
        parts[0][2] = parts[1][2]
        # "28 nov – 5 ene 2027": start month after end month means prior year
        if parts[0][1] > parts[1][1]:
            parts[0][2] -= 1
    year_fallback = next((p[2] for p in parts if p[2]), default_year or datetime.now().year)
    for p in parts:
        if p[2] is None:
            p[2] = year_fallback

    dates = [_mk(d, mo, y) for d, mo, y in parts]
    if any(d is None for d in dates):
        return None
    start, end = dates[0], dates[-1]
    if end < start:
        start, end = end, start
    return start, end


def parse_one(text, default_year=None):
    r = parse_range(text, default_year)
    return r[0] if r else None
