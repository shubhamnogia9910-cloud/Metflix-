"""Mini App data from OUR side: library availability, file lists, request state, latest uploads.
(TMDB browsing is done by the Next.js server, where the answers are cached for everybody.)"""

import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import requests

from config import (
    ALL_TABLES,
    AVAIL_CACHE,
    FORCE_CHANNEL_USERNAME,
    HEADERS,
    REQ_TABLE,
    TMDB_API_KEY,
    YEAR_RE,
    logger,
)
from textutil import title_variants, year_fits
from tgapi import get_chat_info
from library import (
    _text,
    apply_filters,
    extract_languages,
    extract_quality,
    get_all_results,
    get_available_langs,
    get_available_qualities,
    movie_parts,
    sort_results,
)
from requests_db import _sb_url, request_key, sb_select
from autonotify import _word_variants, upload_matches_request

APP_PAGE = 20                     # files per page inside the app
TMDB = "https://api.themoviedb.org/3"
IMG = "https://image.tmdb.org/t/p/"
AVAIL_TTL = 900                   # seconds a "is it in the library?" answer is trusted

_TCACHE = {}
_TCACHE_MAX = 500
_LATEST = {"ts": 0.0, "items": []}


# =========================================================
# TMDB client (cached; nothing is cached when TMDB fails)
# =========================================================

def today():
    return date.today().isoformat()


def tmdb_get(path, ttl=1800, **params):
    key = (path, tuple(sorted((k, str(v)) for k, v in params.items())))
    now = time.time()
    hit = _TCACHE.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    try:
        r = requests.get(TMDB + path, timeout=6,
                         params={"api_key": TMDB_API_KEY, "language": "en-US", **params})
        data = r.json() if r.status_code == 200 else None
    except Exception as e:
        logger.error(f"TMDB {path} error: {e}")
        return None
    if not isinstance(data, dict):
        return None
    if len(_TCACHE) >= _TCACHE_MAX:
        for k in sorted(_TCACHE, key=lambda k: _TCACHE[k][0])[:100]:
            _TCACHE.pop(k, None)
    _TCACHE[key] = (now, data)
    return data


def img(path, size):
    return f"{IMG}{size}{path}" if isinstance(path, str) and re.fullmatch(r"/[\w.-]+", path) else None


def norm_item(r, kind=None):
    """One TMDB result → the small dict the app uses everywhere (None if it is not a movie / series)."""
    if not isinstance(r, dict) or not r.get("id"):
        return None
    media = r.get("media_type")
    if media not in (None, "movie", "tv"):
        return None
    title = r.get("title") or r.get("name")
    if not title:
        return None
    when = r.get("release_date") or r.get("first_air_date") or ""
    try:
        rating = round(float(r.get("vote_average") or 0), 1)
    except (TypeError, ValueError):
        rating = 0.0
    return {"id": int(r["id"]), "k": kind or ("t" if media == "tv" else "m"), "title": title,
            "year": when[:4], "date": when, "rating": rating,
            "poster": img(r.get("poster_path"), "w342"), "backdrop": img(r.get("backdrop_path"), "w780"),
            "overview": (r.get("overview") or "")[:240], "pop": float(r.get("popularity") or 0)}


# =========================================================
# "Is it in our library?"  (one batched query per table, answers cached)
# =========================================================

def _patterns(items):
    pats = []
    for it in items:
        for words in _word_variants(it["title"]):
            p = "%".join(words)
            if len(p.replace("%", "")) >= 3 and p not in pats:
                pats.append(p)
    return pats


def _library_titles(patterns):
    """(titles of library files that might match, True if every query worked)."""
    if not patterns:
        return [], True
    chunks = [patterns[i:i + 20] for i in range(0, len(patterns), 20)]

    def one(job):
        table, chunk = job
        cond = "(" + ",".join(f"title.ilike.%{p}%" for p in chunk) + ")"
        try:
            r = requests.get(_sb_url(table), headers=HEADERS, timeout=8,
                             params={"select": "title", "or": cond, "limit": 400})
            data = r.json() if r.status_code == 200 else None
        except Exception:
            return None
        if not isinstance(data, list):
            return None
        return [x["title"] for x in data if isinstance(x, dict) and x.get("title")]

    jobs = [(t, c) for t in ALL_TABLES for c in chunks]
    with ThreadPoolExecutor(max_workers=6) as executor:
        parts = list(executor.map(one, jobs))
    return [x for p in parts if p for x in p], all(p is not None for p in parts)


def mark_available(items):
    """Adds item['avail'] = True/False to every item."""
    now = time.time()
    todo = []
    for it in items:
        hit = AVAIL_CACHE.get((it["k"], it["id"]))
        if hit and now - hit[0] < AVAIL_TTL:
            it["avail"] = hit[1]
        else:
            todo.append(it)
    if todo:
        titles, ok = _library_titles(_patterns(todo))
        if len(AVAIL_CACHE) > 5000:
            AVAIL_CACHE.clear()
        for it in todo:
            found = any(upload_matches_request(t, it["title"], it["year"]) for t in titles)
            it["avail"] = found
            if ok:
                AVAIL_CACHE[(it["k"], it["id"])] = (now, found)
    return items


# =========================================================
# Home: hero + rows
# =========================================================

def library_row():
    """Newest uploads, each matched to its TMDB poster (matches are cached for a day)."""
    titles = get_latest_titles(14)

    def one(t):
        m = YEAR_RE.search(t)
        year = m.group(1) if m else ""
        q = re.sub(r"\s+", " ", YEAR_RE.sub(" ", t)).strip()
        d = tmdb_get("/search/multi", 86400, query=q) if len(q) >= 2 else None
        for r in (d or {}).get("results", []):
            it = norm_item(r)
            if it and it["poster"] and (not year or not it["year"] or abs(int(it["year"]) - int(year)) <= 1):
                it["avail"] = True
                return it
        return {"id": 0, "k": "q", "title": q or t, "year": year, "date": "", "rating": 0, "poster": None,
                "backdrop": None, "overview": "", "pop": 0, "avail": True}

    with ThreadPoolExecutor(max_workers=6) as executor:
        items = list(executor.map(one, titles))
    seen, out = set(), []
    for it in items:
        key = (it["k"], it["id"]) if it["id"] else ("q", it["title"].lower())
        if key not in seen:
            seen.add(key)
            out.append(it)
    return out


def title_info(kind, tid):
    """(title, year, names to look for in the library) from TMDB (cached 6 h), or None."""
    d = tmdb_get(f"/{'tv' if kind == 't' else 'movie'}/{int(tid)}", 21600)
    if not d or not d.get("id"):
        return None
    tv = kind == "t"
    title = d.get("name" if tv else "title") or d.get("title") or d.get("name") or ""
    if not title:
        return None
    original = d.get("original_name" if tv else "original_title") or ""
    when = d.get("first_air_date" if tv else "release_date") or ""
    names = [title] + ([original] if original and original.lower() != title.lower() and original.isascii() else [])
    return title, when[:4], names


def title_files(kind, title, year, names):
    """Every library file that belongs to this TMDB title → (results, query that found them)."""
    for name in title_variants(names):
        results = get_all_results(name)
        if results and kind == "m" and year:
            results = [m for m in results if year_fits(m.get("title"), title, year)]
        if results:
            return results, name
    return [], ""


def app_item(m):
    raw = _text(m)
    size, title = movie_parts(m)
    return {"name": title[:90], "size": size, "quality": extract_quality(raw)[:3],
            "langs": extract_languages(raw)[:3], "mid": m.get("message_id"), "cid": m.get("channel_id")}


def file_page(results, query, quality, lang, sort, offset):
    filtered = sort_results(apply_filters(results, quality, lang), sort, query)
    return {"query": query, "total": len(filtered), "offset": offset,
            "items": [app_item(m) for m in filtered[offset: offset + APP_PAGE]],
            "qualities": get_available_qualities(results), "langs": get_available_langs(results),
            "quality": quality, "lang": lang, "sort": sort}


def app_search_payload(query, quality, lang, sort, offset):
    """Plain typed search through the library (no TMDB)."""
    return file_page(get_all_results(query), query, quality, lang, sort, offset)


def request_state(kind, tid, title, uid):
    """(did this user already request it, how many people are waiting)."""
    rows = sb_select(REQ_TABLE, {"select": "user_id", "req_key": f"eq.{request_key({'kind': kind, 'id': tid}, title)}",
                                 "limit": 1000})
    if not rows:
        return False, 0
    return any(r.get("user_id") == uid for r in rows), len(rows)


def library_state(kind, tid, uid):
    """Everything the detail page needs from OUR side: files, did I request it, how many wait."""
    got = title_info(kind, tid)
    if not got:
        return None
    title, year, names = got
    results, query = title_files(kind, title, year, names)
    out = {"in_library": bool(results), "files": file_page(results, query, None, None, "b", 0) if results else None}
    out["requested"], out["waiting"] = request_state(kind, tid, title, uid)
    return out


def files_payload(kind, tid, quality, lang, sort, offset):
    got = title_info(kind, tid)
    if not got:
        return None
    title, year, names = got
    results, query = title_files(kind, title, year, names)
    return file_page(results, query, quality, lang, sort, offset)


# =========================================================
# small helpers shared with the routes
# =========================================================

def join_links(not_joined):
    out = []
    for cid in not_joined:
        info = get_chat_info(cid)
        if info and info.get("username"):
            out.append({"title": info.get("title") or "Channel", "url": f"https://t.me/{info['username']}"})
    if not out and FORCE_CHANNEL_USERNAME:
        out.append({"title": "Channel", "url": f"https://t.me/{FORCE_CHANNEL_USERNAME}"})
    return out


def get_latest_titles(n=15):
    """Newest uploads across all tables, one line per movie/show (episodes are collapsed)."""
    now = time.time()
    if _LATEST["items"] and now - _LATEST["ts"] < 120:
        return _LATEST["items"][:n]

    def one(table):
        try:
            r = requests.get(_sb_url(table), headers=HEADERS, timeout=6,
                             params={"select": "title,created_at", "order": "id.desc", "limit": 25})
            data = r.json() if r.status_code == 200 else []
            return data if isinstance(data, list) else []
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=len(ALL_TABLES)) as executor:
        rows = [x for part in executor.map(one, ALL_TABLES) for x in part]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)

    seen, out = set(), []
    for r in rows:
        name = re.sub(r'\s+S\d{1,2}\s*E\d{1,3}.*$', '', (r.get("title") or "").strip(), flags=re.I).strip()
        key = name.lower()
        if len(name) < 2 or key in seen:
            continue
        seen.add(key)
        out.append(name)
        if len(out) >= 24:
            break

    if out:
        _LATEST["ts"], _LATEST["items"] = now, out
    return out[:n]
