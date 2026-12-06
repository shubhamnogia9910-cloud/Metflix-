"""Tiny text helpers: title cleaning, callback-safe queries, which database table to search."""

import re

from config import ALL_TABLES, YEAR_RE


def clean_title(text):
    text = text.lower()
    remove = ["mkv", "mp4", "720p", "1080p", "480p", "bluray", "hdrip", "webdl",
              "x264", "hindi", "english", "dual audio", "download"]
    for w in remove:
        text = text.replace(w, "")
    text = re.sub(r'[^a-z0-9\s]', '', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text.title()


def safe_query(text, max_bytes=48):
    """
    Normalise the query so it fits inside callback_data (Telegram limit = 64 bytes).
    Removes '|' (our separator) and trims length.
    """
    q = re.sub(r'[|\s]+', ' ', text or '').strip()
    raw = q.encode("utf-8")
    if len(raw) > max_bytes:
        q = raw[:max_bytes].decode("utf-8", "ignore").rstrip()
    return q


def get_search_tables(query):
    """Main table first (by first letter), then all others as fallback —
    a title like 'Rajini The Jailer 2' is stored under 'R' but searched as 'jailer'."""
    query = clean_title(query)
    first = query[0].lower() if query else ""
    tables = []

    if first:
        if first in "abcde":
            tables.append("movies_a_e")
        elif first in "fghij":
            tables.append("movies_f_j")
        elif first in "klmno":
            tables.append("movies_k_o")
        elif first in "pqrst":
            tables.append("movies_p_t")
        elif first in "uvwxyz":
            tables.append("movies_u_z")
        elif first in "0123456789":
            tables.append("movies_0_9")

    tables += ALL_TABLES
    return list(dict.fromkeys(tables))


def title_variants(names):
    """Spelling variants to probe the DB with ('Spider-Man' → also 'Spider Man'), de-duplicated."""
    out, seen = [], set()
    for n in names:
        for v in (n, re.sub(r'[-–—:.]+', ' ', n)):
            key = clean_title(v).lower()
            if key and key not in seen:
                seen.add(key)
                out.append(safe_query(v))
    return out


def _words(text):
    return clean_title(text).lower().split()


def year_fits(file_title, tmdb_title, year):
    """A file named 'Jailer 2 2026' must not show up on the page of 'Jailer' (2023)."""
    try:
        y = int(year)
    except (TypeError, ValueError):
        return True
    in_title = set(re.findall(r"\d{4}", tmdb_title or ""))
    years = [int(v) for v in YEAR_RE.findall(file_title or "") if v not in in_title]
    return not years or any(abs(v - y) <= 1 for v in years)
