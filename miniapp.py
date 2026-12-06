"""Mini App API for the Next.js frontend (everything under /api).

The Next.js site (hosted on Vercel) shows TMDB data it caches for everybody. THIS server answers the
questions only the bot can answer: is it in our library, the files, send a file, requests.
Every call carries Telegram's signed `initData`, so nobody can pretend to be another user.
"""

import time

from flask import Blueprint, redirect, request

from config import AVAIL_CACHE, BOT_USERNAME, MINIAPP_ORIGINS
from textutil import clean_title, safe_query
from tgapi import get_not_joined_chats
from tmdb import tmdb_detail
from library import LANGS, QUALITY_ORDER, SORTS, fetch_caption, parse_query, send_movie_to_user, suggest_titles
from requests_db import REQ_TABLE, request_core, sb_select
from miniapp_auth import _int, _str, api_call
from catalog import (
    app_search_payload,
    files_payload,
    get_latest_titles,
    join_links,
    library_row,
    library_state,
    mark_available,
)

bp = Blueprint("miniapp", __name__)


def register(app):
    app.register_blueprint(bp)


@bp.after_request
def cors(resp):
    """Only the Mini App's own website may call this API from a browser."""
    origin = request.headers.get("Origin", "")
    if origin and origin in MINIAPP_ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


@bp.route("/app")
def mini_app_redirect():
    """Old address: send people to the Next.js site (set MINIAPP_URL on Render)."""
    from os import getenv
    url = getenv("MINIAPP_URL") or (MINIAPP_ORIGINS[0] if MINIAPP_ORIGINS else "")
    return redirect(url) if url else ("The Mini App is hosted on Vercel. Set MINIAPP_URL on Render.", 404)


def _filters(body):
    quality = body.get("quality") if body.get("quality") in QUALITY_ORDER else None
    lang = body.get("lang") if body.get("lang") in LANGS else None
    sort = body.get("sort") if body.get("sort") in SORTS else "b"
    return quality, lang, sort, _int(body.get("offset"), 0, 5000, 0)


def _kind_id(body):
    kind, tid = body.get("kind"), _int(body.get("id"), 1, 10 ** 12)
    return (kind, tid) if kind in ("m", "t") and tid is not None else (None, None)


@bp.route("/api/init", methods=["POST"])
@api_call("init")
def api_init(user, body):
    not_joined = get_not_joined_chats(user["id"])
    return {"name": (user.get("first_name") or "")[:30], "joined": not not_joined,
            "join": join_links(not_joined) if not_joined else [], "bot": BOT_USERNAME,
            "can_dm": bool(user.get("allows_write_to_pm"))}


@bp.route("/api/latest", methods=["POST"])
@api_call("row")
def api_latest(user, body):
    """'New in library': newest uploads matched to TMDB posters."""
    return {"items": library_row()}


@bp.route("/api/avail", methods=["POST"])
@api_call("avail")
def api_avail(user, body):
    """Batch 'is it in our library?' for the posters the app is showing."""
    raw = body.get("items")
    if not isinstance(raw, list) or len(raw) > 60:
        return {"error": "bad_request"}, 400
    items = []
    for r in raw:
        if not isinstance(r, dict) or r.get("k") not in ("m", "t"):
            continue
        tid = _int(r.get("id"), 1, 10 ** 12)
        title = _str(r.get("title"), 120)
        if tid is None or not title:
            continue
        items.append({"k": r["k"], "id": tid, "title": title, "year": _str(r.get("year"), 4)})
    mark_available(items)
    return {"flags": {f"{i['k']}:{i['id']}": bool(i["avail"]) for i in items}}


@bp.route("/api/library", methods=["POST"])
@api_call("detail")
def api_library(user, body):
    kind, tid = _kind_id(body)
    if not kind:
        return {"error": "bad_request"}, 400
    out = library_state(kind, tid, user["id"])
    if out is None:
        return {"error": "tmdb"}, 502
    return out


@bp.route("/api/files", methods=["POST"])
@api_call("files")
def api_files(user, body):
    kind, tid = _kind_id(body)
    if not kind:
        return {"error": "bad_request"}, 400
    quality, lang, sort, offset = _filters(body)
    out = files_payload(kind, tid, quality, lang, sort, offset)
    if out is None:
        return {"error": "tmdb"}, 502
    return out


@bp.route("/api/filesearch", methods=["POST"])
@api_call("filesearch")
def api_filesearch(user, body):
    """Typed search straight through the library's files (no TMDB)."""
    q_raw = _str(body.get("q"), 80)
    if len(clean_title(q_raw)) < 2:
        return {"error": "empty"}, 400
    q_text, pq, pl = parse_query(q_raw)
    quality, lang, sort, offset = _filters(body)
    quality, lang = quality or pq, lang or pl
    query = safe_query(q_text)
    if not query:
        return {"error": "empty"}, 400
    out = app_search_payload(query, quality, lang, sort, offset)
    if not out["total"] and (quality or lang) and offset == 0:      # filters too strict → drop them
        out = app_search_payload(query, None, None, "b", 0)
        out["note"] = "filters_dropped"
    if not out["total"] and offset == 0:
        out["suggest"] = suggest_titles(q_text, strict=False, limit=3)
    return out


@bp.route("/api/send", methods=["POST"])
@api_call("send")
def api_send(user, body):
    mid = _int(body.get("mid"), 1, 10 ** 12)
    cid = _int(body.get("cid"), -10 ** 14, 10 ** 14)
    if mid is None or cid is None:
        return {"error": "bad_request"}, 400

    caption = fetch_caption(cid, mid)
    if caption is None:                                   # not one of our files
        return {"status": "gone"}, 404

    not_joined = get_not_joined_chats(user["id"])
    if not_joined:
        return {"status": "join", "join": join_links(not_joined)}

    if send_movie_to_user(user["id"], cid, mid, caption=caption):
        return {"status": "sent"}
    return {"status": "failed"}


@bp.route("/api/request", methods=["POST"])
@api_call("request")
def api_request(user, body):
    tmdb = None
    kind, tid = _kind_id(body)
    if kind:
        tmdb = tmdb_detail(kind, tid)               # the title is verified with TMDB, never taken from the browser
        if not tmdb:
            return {"error": "tmdb"}, 502

    status, info = request_core(user, user["id"], "Mini App", _str(body.get("name"), 80), tmdb)
    if status == "available" and kind:                    # the badge said 'not in library' but files exist
        AVAIL_CACHE[(kind, tid)] = (time.time(), True)
    return {"status": status, "name": info.get("name"), "count": info.get("count"), "probe": info.get("probe")}


@bp.route("/api/requests", methods=["POST"])
@api_call("requests")
def api_requests(user, body):
    rows = sb_select(REQ_TABLE, {"select": "title,year,kind,tmdb_id,ready_at", "user_id": f"eq.{user['id']}",
                                 "order": "id.desc", "limit": 50})
    if rows is None:
        return {"error": "db"}, 503
    return {"items": [{"title": r.get("title"), "year": r.get("year"), "kind": r.get("kind"), "id": r.get("tmdb_id"),
                       "status": "ready" if r.get("ready_at") else "waiting"} for r in rows]}
