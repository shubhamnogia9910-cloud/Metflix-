"""TMDB (themoviedb.org) lookups used by the bot's chat flow."""

from difflib import SequenceMatcher
import requests

from config import TMDB_API_KEY, TMDB_OPTIONS, logger
from textutil import clean_title
from tgapi import esc


def get_tmdb_data(query):
    try:
        query = clean_title(query)
        if not query:
            return None

        res = requests.get("https://api.themoviedb.org/3/search/movie",
                           params={"api_key": TMDB_API_KEY, "query": query},
                           timeout=5).json()

        if not res.get("results"):
            return None

        movie = res["results"][0]
        poster_path = movie.get("poster_path")

        return {
            "title": movie.get("title", "Unknown"),
            "year": (movie.get("release_date") or "")[:4],
            "rating": movie.get("vote_average", "N/A"),
            "overview": movie.get("overview") or "",
            "poster": f"https://image.tmdb.org/t/p/w500{poster_path}" if poster_path else None,
        }

    except Exception as e:
        logger.error(f"TMDB Error: {e}")
        return None


def tmdb_candidates(query, n=TMDB_OPTIONS, min_sim=0.0):
    """
    'Kya inme se aapki movie hai?' options straight from TMDB (movies + series).
    Returns [{"kind": "m"|"t", "id": int, "title": str, "year": str}].
    min_sim filters out weak matches (used in groups so random chatter stays silent).
    """
    try:
        q = clean_title(query)
        if not q:
            return []

        res = requests.get("https://api.themoviedb.org/3/search/multi",
                           params={"api_key": TMDB_API_KEY, "query": q},
                           timeout=5).json()

        qn = q.lower()
        out, seen = [], set()
        for m in res.get("results", []):
            media = m.get("media_type")
            if media not in ("movie", "tv") or not m.get("id"):
                continue

            title = m.get("title") or m.get("name")
            if not title:
                continue

            key = (media, m["id"])
            if key in seen:
                continue

            if min_sim and SequenceMatcher(None, qn, clean_title(title).lower()).ratio() < min_sim:
                continue

            seen.add(key)
            out.append({
                "kind": "t" if media == "tv" else "m",
                "id": int(m["id"]),
                "title": title,
                "year": (m.get("release_date") or m.get("first_air_date") or "")[:4],
            })
            if len(out) >= n:
                break

        return out

    except Exception as e:
        logger.error(f"TMDB candidates error: {e}")
        return []


def tmdb_detail(kind, tid):
    """Full details of one TMDB pick. kind: 'm' = movie, 't' = series."""
    try:
        path = "tv" if kind == "t" else "movie"
        res = requests.get(f"https://api.themoviedb.org/3/{path}/{int(tid)}",
                           params={"api_key": TMDB_API_KEY}, timeout=5).json()

        if not isinstance(res, dict) or not res.get("id"):
            return None

        title = res.get("title") or res.get("name") or ""
        if not title:
            return None

        original = res.get("original_title") or res.get("original_name") or ""
        names = [title]
        if original and original.lower() != title.lower() and original.isascii():
            names.append(original)

        poster_path = res.get("poster_path")
        return {
            "kind": kind,
            "id": int(res["id"]),
            "title": title,
            "year": (res.get("release_date") or res.get("first_air_date") or "")[:4],
            "rating": res.get("vote_average", "N/A"),
            "overview": res.get("overview") or "",
            "poster": f"https://image.tmdb.org/t/p/w500{poster_path}" if poster_path else None,
            "search_names": names,
        }

    except Exception as e:
        logger.error(f"TMDB detail error: {e}")
        return None


def tmdb_label(c):
    """Button text for one TMDB option: 'Jailer (2023) · Movie'."""
    year = f" ({c['year']})" if c.get("year") else ""
    kind = "Series" if c["kind"] == "t" else "Movie"
    return f"{c['title'][:38]}{year} · {kind}"


def result_caption(tmdb, note=None):
    year = f" ({esc(tmdb['year'])})" if tmdb.get("year") else ""
    try:
        rating = f"{float(tmdb['rating']):.1f}"
    except (TypeError, ValueError):
        rating = "N/A"

    caption = f"<b>{esc(tmdb['title'])}</b>{year}\n★ <b>{rating}</b> / 10"

    overview = tmdb.get("overview", "").strip()
    if overview:
        short = overview[:140].rstrip() + ("..." if len(overview) > 140 else "")
        caption += f"\n\n<blockquote>{esc(short)}</blockquote>"

    if note:
        caption += f"\n\n<i>{esc(note)}</i>"

    caption += "\n\nSelect your file:"
    return caption


def tmdb_titles(query, n=3):
    """Spell-corrected candidates from TMDB (movies + series)."""
    try:
        res = requests.get("https://api.themoviedb.org/3/search/multi",
                           params={"api_key": TMDB_API_KEY, "query": clean_title(query)},
                           timeout=5).json()
        out = []
        for m in res.get("results", []):
            if m.get("media_type", "movie") not in ("movie", "tv"):
                continue
            t = m.get("title") or m.get("name")
            if t:
                out.append(t)
            if len(out) >= n:
                break
        return out
    except Exception as e:
        logger.error(f"TMDB multi error: {e}")
        return []
