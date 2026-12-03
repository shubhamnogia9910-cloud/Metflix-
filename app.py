"""
Metflix Bot  —  PHASE 3 + REQUEST FLOW + MINI APP
-----------------------------------------------
✔ Fuzzy search: typo-tolerant "Did you mean" buttons (DB probes + difflib, TMDB fallback)
✔ One-tap suggestions → results
✔ Real /request system: /request <name> or the "Request This Movie" button
  → admin chat gets [Added] [Not Available] buttons → requester is notified automatically
✔ Already-available check before a request is accepted, daily limit, duplicate guard
✔ Stateless callbacks — everything survives Render restarts

NEW in Part A  (TMDB confirm flow)
✔ Movie not found → bot shows TMDB options: "Kya inme se aapki movie hai?"
✔ User picks one → DB is searched again with the exact TMDB title (+ spelling variants)
     found     → normal result card (with the correct TMDB poster)
     not found → "abhi database me nahi hai" + [Request This Movie]
✔ Request carries the TMDB name, year and link to the admin chat
✔ Group chatter protection: weak TMDB matches stay silent in groups

NEW in Part B  (requests live in Supabase, table `movie_requests`)
✔ Requests survive Render restarts (nothing is kept in RAM any more)
✔ Same title = ONE admin message with a live "Requests: N" counter; users are merged
✔ Admin presses [Added] / [Not Available] → EVERY requester gets a Hindi + English message
✔ A request row is deleted right after its user is notified (60-day auto-expiry as backup)
✔ /request <name> now confirms through TMDB first, so requests merge by TMDB id
✔ Old admin buttons (before Part B) keep working

NEW in Part C/D  (auto-notify)
✔ Upload a movie to the storage channel → every pending request it matches is flagged
✔ After 5 quiet minutes (so all qualities can be uploaded) everybody who asked gets the
  Hindi + English "now available" message with their group tagged if their DM is closed
✔ Admin message shows the movie name as tap-to-copy text; [Added] stays as a manual override
✔ Search cache never keeps an empty result and is cleared on every upload
✔ Messages are English + a short Hinglish line

NEW: Telegram Mini App  (served by this same service at  <your-render-url>/app)
✔ Search with poster card, quality / language filters, sorting, "load more"
✔ Tap a file → it is sent to the user's chat (force-join checked, DM-blocked users get a Start hint)
✔ TMDB "is it one of these?" + Request button, and a "My Requests" tab
✔ Latest uploads on the home screen
✔ Telegram signs every call (initData) so nobody can pretend to be another user
✔ Bug fixed: forged deep links can no longer make the bot copy messages from other chats
BotFather → /mybots → your bot → Bot Settings → Configure Mini App → Enable → URL = <your-render-url>/app

Env vars: BOT_TOKEN, BOT_USERNAME, SITE_URL, STORAGE_CHANNELS,
          FORCE_CHANNEL_IDS, FORCE_GROUP_IDS, FORCE_CHANNEL_USERNAME,
          FORCE_GROUP_USERNAME, SUPABASE_URL, SUPABASE_KEY, TMDB_API_KEY,
          REQUEST_CHAT_ID (admin group/channel for requests)
          ADMIN_IDS (comma separated user ids, optional)
"""

import os
import re
import json
import time
import html
import logging
import hmac
import hashlib
import secrets
import functools
import threading
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from urllib.parse import parse_qsl

import requests
from flask import Flask, request, Response, jsonify
from dotenv import load_dotenv

# ---------------- LOAD ENV ----------------
load_dotenv()


def _int_list(name):
    raw = os.getenv(name, "") or ""
    return [int(x) for x in raw.replace(" ", "").split(",") if x]


BOT_TOKEN = os.getenv("BOT_TOKEN")
BOT_USERNAME = (os.getenv("BOT_USERNAME") or "").lstrip("@")
SITE_URL = os.getenv("SITE_URL", "https://aainix.com")
STORAGE_CHANNELS = _int_list("STORAGE_CHANNELS")
FORCE_CHANNEL_IDS = _int_list("FORCE_CHANNEL_IDS")
FORCE_GROUP_IDS = _int_list("FORCE_GROUP_IDS")
FORCE_CHANNEL_USERNAME = (os.getenv("FORCE_CHANNEL_USERNAME") or "").lstrip("@")
FORCE_GROUP_USERNAME = (os.getenv("FORCE_GROUP_USERNAME") or "").lstrip("@")
SUPABASE_URL = (os.getenv("SUPABASE_URL") or "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
TMDB_API_KEY = os.getenv("TMDB_API_KEY")
ADMIN_IDS = _int_list("ADMIN_IDS")
try:
    REQUEST_CHAT_ID = int(os.getenv("REQUEST_CHAT_ID", "").strip())
except ValueError:
    REQUEST_CHAT_ID = None
API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"

HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json",
}

ALL_TABLES = [
    "movies_a_e", "movies_f_j", "movies_k_o",
    "movies_p_t", "movies_u_z", "movies_0_9",
]

# ---------------- SETTINGS ----------------
LIMIT = 9              # files per page
FETCH_CAP = 300        # max rows fetched per table per search
CACHE_TTL = 600        # seconds
CACHE_MAX = 200        # max cached searches (Render free = small RAM)

GROUP_COOLDOWN = 4     # seconds between searches per user in groups
GROUP_MAX_WORDS = 8    # longer group messages are treated as chatter
GROUP_MAX_CHARS = 60
ANON_ADMIN_ID = 1087968824   # Telegram's "GroupAnonymousBot" (admins posting anonymously)

FUZZY_MIN = 0.72             # similarity needed for a "Did you mean" suggestion
FUZZY_STRICT = 0.84          # stricter in groups when the user did not address the bot
REQUEST_LIMIT_PER_DAY = 5    # requests per user per 24h

TMDB_OPTIONS = 4             # how many "is this your movie?" buttons to show
TMDB_STRICT_SIM = 0.75       # in groups (bot not addressed) TMDB option must look this similar

# 🎨 Button colours — change a colour here and it updates everywhere.
# Valid values: "primary" (blue), "success" (green), "danger" (red), None (default)
STYLE_FILE = "primary"      # movie / file buttons
STYLE_CONTROL = "success"   # Send All, filter chips, sort, Verify
STYLE_ACTIVE = "primary"    # currently selected filter chip
STYLE_NAV = "danger"        # First / Prev / Next / Last / Close
STYLE_PAGE = "success"      # current page number

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("bot")

app = Flask(__name__)

CACHE = {}          # query -> (timestamp, [results])
CHAT_INFO = {}      # chat_id -> {"title":..., "username":...}
INSERTED_IDS = set()
LAST_SEARCH = {}    # user_id -> timestamp (group cooldown)


# =========================================================
# 🔧 TELEGRAM HELPERS
# =========================================================

def esc(text):
    """HTML-escape user/DB text before putting it in a parse_mode=HTML message."""
    return html.escape(str(text if text is not None else ""), quote=False)


def tg(method, timeout=10, **data):
    """Single place for every Telegram API call. Never raises."""
    try:
        res = requests.post(f"{API_URL}/{method}", data=data, timeout=timeout).json()
        if not res.get("ok"):
            logger.warning(f"Telegram {method} failed: {res}")
        return res
    except Exception as e:
        logger.error(f"Telegram {method} error: {e}")
        return {"ok": False}


def btn(text, cb=None, url=None, switch=None, style=None):
    """Build one inline button dict (with optional colour style)."""
    b = {"text": text}
    if cb is not None:
        b["callback_data"] = cb
    if url:
        b["url"] = url
    if switch is not None:
        b["switch_inline_query_current_chat"] = switch
    if style:
        b["style"] = style
    return b


def _decorate(data, buttons, reply_to, thread):
    if buttons and buttons.get("inline_keyboard"):
        data["reply_markup"] = json.dumps(buttons)
    if reply_to:
        data["reply_parameters"] = json.dumps(
            {"message_id": reply_to, "allow_sending_without_reply": True})
    if thread:
        data["message_thread_id"] = thread
    return data


def send_message(chat_id, text, buttons=None, reply_to=None, thread=None):
    data = _decorate({"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
                     buttons, reply_to, thread)
    res = tg("sendMessage", **data)
    return res["result"]["message_id"] if res.get("ok") else None


def send_photo(chat_id, photo, caption, buttons=None, reply_to=None, thread=None):
    data = _decorate({"chat_id": chat_id, "photo": photo, "caption": caption,
                      "parse_mode": "HTML"}, buttons, reply_to, thread)
    res = tg("sendPhoto", **data)
    return res["result"]["message_id"] if res.get("ok") else None


def edit_markup(chat_id, message_id, buttons):
    tg("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
       reply_markup=json.dumps(buttons))


def delete_message_later(chat_id, message_id, delay=180):
    def _delete():
        time.sleep(delay)
        tg("deleteMessage", chat_id=chat_id, message_id=message_id)

    threading.Thread(target=_delete, daemon=True).start()


def autodelete_in_groups(chat_id, msg_id, in_group):
    if msg_id and in_group:
        delete_message_later(chat_id, msg_id, 180)


def is_group_chat(chat):
    ctype = chat.get("type")
    if ctype:
        return ctype in ("group", "supergroup")
    return str(chat.get("id", "")).startswith("-")


def thread_of(msg):
    """Forum-topic id, only when the message really belongs to a topic."""
    return msg.get("message_thread_id") if msg.get("is_topic_message") else None


# =========================================================
# 🧹 CLEANING
# =========================================================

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


# =========================================================
# 🗄 SEARCH TABLES
# =========================================================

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


# =========================================================
# 🔒 JOIN CHECK
# =========================================================

def get_not_joined_chats(user_id):
    all_chats = FORCE_CHANNEL_IDS + FORCE_GROUP_IDS
    not_joined = []

    for chat_id in all_chats:
        try:
            res = requests.get(f"{API_URL}/getChatMember",
                               params={"chat_id": chat_id, "user_id": user_id},
                               timeout=5).json()

            if not res.get("ok") or "result" not in res:
                not_joined.append(chat_id)
                continue

            if res["result"].get("status", "") not in ["member", "administrator", "creator"]:
                not_joined.append(chat_id)

        except Exception:
            not_joined.append(chat_id)

    return not_joined


def get_chat_info(chat_id):
    if chat_id in CHAT_INFO:
        return CHAT_INFO[chat_id]
    try:
        res = requests.get(f"{API_URL}/getChat", params={"chat_id": chat_id}, timeout=5).json()
        if res.get("ok"):
            info = {"title": res["result"].get("title", "Join"),
                    "username": res["result"].get("username")}
            CHAT_INFO[chat_id] = info
            return info
    except Exception as e:
        logger.error(f"getChat error: {e}")
    return None


def join_buttons(user_id, not_joined=None):
    """One coloured Join button per missing chat + a green Verify button."""
    if not_joined is None:
        not_joined = get_not_joined_chats(user_id)

    rows = []
    for chat_id in not_joined:
        info = get_chat_info(chat_id)
        if info and info.get("username"):
            rows.append([btn(f"Join {info['title']}", url=f"https://t.me/{info['username']}",
                             style="primary")])

    # fallback if the chats are private / lookup failed
    if not rows and FORCE_CHANNEL_USERNAME:
        rows.append([btn("Join Channel", url=f"https://t.me/{FORCE_CHANNEL_USERNAME}",
                         style="primary")])

    if rows:
        rows.append([btn("Verify", cb="verify", style=STYLE_CONTROL)])

    return {"inline_keyboard": rows}


LOCKED_TEXT = (
    "<b>Access Locked</b>\n\n"
    "Join the channel(s) below, then tap <b>Verify</b> to unlock movies & series.\n"
    "Neeche diye channel join karo, phir <b>Verify</b> dabao."
)


def check_access(chat_id, user_id, reply_to=None, thread=None):
    """True if the user joined everything. Otherwise shows the locked screen."""
    not_joined = get_not_joined_chats(user_id)
    if not not_joined:
        return True
    send_message(chat_id, LOCKED_TEXT, join_buttons(user_id, not_joined),
                 reply_to=reply_to, thread=thread)
    return False


# =========================================================
# 🎬 TMDB
# =========================================================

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


# =========================================================
# 🔍 SEARCH
# =========================================================

def search_in_table(table, clean_query, limit):
    try:
        pattern = "%".join(clean_query.split())

        res = requests.get(
            f"{SUPABASE_URL}/rest/v1/{table}",
            headers=HEADERS,
            params={
                "select": "title,caption,message_id,channel_id",
                "title": f"ilike.%{pattern}%",
                "limit": limit,
            },
            timeout=8,
        )

        if res.status_code != 200:
            logger.error(f"Supabase Error {table}: {res.text}")
            return []

        data = res.json()
        return data if isinstance(data, list) else []

    except Exception as e:
        logger.error(f"Table Search Error ({table}): {e}")
        return []


def _cache_put(query, data):
    now = time.time()
    if len(CACHE) >= CACHE_MAX:
        for k in [k for k, (ts, _) in CACHE.items() if now - ts >= CACHE_TTL]:
            CACHE.pop(k, None)
        while len(CACHE) >= CACHE_MAX:          # still full → drop oldest
            CACHE.pop(min(CACHE, key=lambda k: CACHE[k][0]), None)
    CACHE[query] = (now, data)


def get_all_results(query):
    """Full unique result list for a query (cached)."""
    now = time.time()
    hit = CACHE.get(query)
    if hit and now - hit[0] < CACHE_TTL:
        return hit[1]

    clean_query = clean_title(query).lower()
    if not clean_query:
        return []

    tables = get_search_tables(clean_query)

    with ThreadPoolExecutor(max_workers=len(ALL_TABLES)) as executor:
        futures = [executor.submit(search_in_table, t, clean_query, FETCH_CAP) for t in tables]
        results = []
        for f in futures:
            results.extend(f.result() or [])

    seen, unique = set(), []
    for m in results:
        key = (m.get("message_id"), m.get("channel_id"))
        if key not in seen:
            seen.add(key)
            unique.append(m)

    if unique:                      # an empty answer must not stick: the file may arrive in a minute
        _cache_put(query, unique)
    return unique


# =========================================================
# 🔮 FUZZY SUGGESTIONS ("Did you mean")
# =========================================================

def _words(text):
    return clean_title(text).lower().split()


def best_window(q_words, t_words):
    """Best similarity between the query and any same-length slice of the title."""
    qn = " ".join(q_words)
    k = len(q_words)
    best = (0.0, "")
    for size in sorted({max(1, k - 1), k, k + 1}):
        for i in range(0, len(t_words) - size + 1):
            w = " ".join(t_words[i:i + size])
            sm = SequenceMatcher(None, qn, w)
            if sm.real_quick_ratio() < best[0] or sm.quick_ratio() < best[0]:
                continue
            r = sm.ratio()
            if r > best[0]:
                best = (r, w)
    return best


def fuzzy_probes(words):
    """Short fragments used to pull candidate titles from the DB (typo-safe: start AND end)."""
    probes = [w[:3] for w in words if len(w) >= 3]
    longest = max(words, key=len) if words else ""
    if len(longest) >= 5:
        probes.append(longest[:4])
        probes.append(longest[-3:])
    return list(dict.fromkeys(probes))[:4]


def _probe_table(probe, table):
    try:
        r = requests.get(f"{SUPABASE_URL}/rest/v1/{table}", headers=HEADERS,
                         params={"select": "title", "title": f"ilike.%{probe}%", "limit": 60},
                         timeout=5).json()
        return [i["title"] for i in r if isinstance(i, dict) and i.get("title")] \
            if isinstance(r, list) else []
    except Exception:
        return []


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


def suggest_titles(query, strict=False, limit=5):
    """Up to `limit` movie names the user probably meant (each is guaranteed ≤48 bytes)."""
    try:
        words = _words(query)
        qn = " ".join(words)
        if len(qn) < 4:
            return []

        key = f"~sg~{int(strict)}~{qn}"
        hit = CACHE.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return hit[1]

        threshold = FUZZY_STRICT if strict else FUZZY_MIN
        tasks = [(p, t) for p in fuzzy_probes(words) for t in ALL_TABLES]

        titles = []
        with ThreadPoolExecutor(max_workers=len(ALL_TABLES)) as executor:
            for found in executor.map(lambda pt: _probe_table(*pt), tasks):
                titles.extend(found)

        scored = {}
        for title in set(titles):
            r, w = best_window(words, _words(title))
            if r >= threshold and w and w != qn:
                cur = scored.get(w, [0.0, 0])
                scored[w] = [max(cur[0], r), cur[1] + 1]

        ranked = sorted(scored.items(), key=lambda kv: (-kv[1][0], -kv[1][1]))
        out = [safe_query(w.title()) for w, _ in ranked[:limit]]

        # not enough? ask TMDB for the correct spelling and keep only what we actually have
        if len(out) < 3:
            seen = {clean_title(o).lower() for o in out}
            for t in tmdb_titles(query):
                label = safe_query(t)
                if not label or clean_title(label).lower() in seen or len(out) >= limit:
                    continue
                if get_all_results(label):
                    out.append(label)
                    seen.add(clean_title(label).lower())

        _cache_put(key, out)
        return out

    except Exception as e:
        logger.error(f"Suggest Error: {e}")
        return []


# =========================================================
# 🎞 QUALITY / LANGUAGE / SIZE / SORT
# =========================================================

QUALITY_ORDER = ["480P", "720P", "1080P", "2160P", "4K", "HEVC", "10BIT"]
QUALITY_RANK = {"480P": 1, "720P": 2, "1080P": 3, "2160P": 4, "4K": 4, "HEVC": 0, "10BIT": 0}
QUALITY_RE = re.compile(r'(?<![a-z0-9])(480p|720p|1080p|2160p|4k|hevc|10bit)(?![a-z0-9])', re.I)
SIZE_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(GB|MB)', re.I)

LANGS = ["Hindi", "English", "Telugu", "Tamil", "Malayalam", "Kannada", "Bengali",
         "Punjabi", "Marathi", "Gujarati", "Dual Audio", "Multi Audio"]
_LANG_PATTERNS = {
    "Bengali": r"bengali|bangla",
    "Dual Audio": r"dual[\s\-_.]*audio",
    "Multi Audio": r"multi[\s\-_.]*audio",
}
LANG_RE = {
    name: re.compile(r'(?<![a-z])(?:%s)(?![a-z])' % _LANG_PATTERNS.get(name, name.lower()), re.I)
    for name in LANGS
}

SORTS = ["b", "l", "s", "q"]
SORT_LABEL = {"b": "Best Match", "l": "Biggest", "s": "Smallest", "q": "Best Quality"}

B36 = "0123456789abcdefghijklmnopqrstuvwxyz"
DEFAULT_STATE = (None, None, "b")     # (quality, language, sort)


def extract_quality(text):
    found = [m.upper() for m in QUALITY_RE.findall(text or "")]
    return list(dict.fromkeys(found))


def extract_languages(text):
    return [name for name in LANGS if LANG_RE[name].search(text or "")]


def extract_size(text):
    m = SIZE_RE.search(text or "")
    return f"{m.group(1)} {m.group(2).upper()}" if m else ""


def size_mb(text):
    m = SIZE_RE.search(text or "")
    if not m:
        return 0.0
    v = float(m.group(1))
    return v * 1024 if m.group(2).upper() == "GB" else v


def quality_rank(text):
    ranks = [QUALITY_RANK.get(q, 0) for q in extract_quality(text)]
    return max(ranks) if ranks else 0


def _text(m):
    return m.get("caption") or m.get("title") or ""


def clean_movie_title(text):
    if not text:
        return "Movie"

    text = re.sub(r'@\w+', '', text)
    text = re.sub(r'#\w+', '', text)
    text = re.sub(r'http\S+', '', text)

    for word in ["HDRip", "WEB-DL", "BluRay", "x264", "x265"]:
        text = re.sub(word, '', text, flags=re.IGNORECASE)

    return re.sub(r'\s+', ' ', text).strip()


def get_available_qualities(results):
    found = set()
    for m in results:
        found.update(extract_quality(_text(m)))
    return [q for q in QUALITY_ORDER if q in found]


def get_available_langs(results):
    found = set()
    for m in results:
        found.update(extract_languages(_text(m)))
    return [l for l in LANGS if l in found]


def apply_filters(results, quality=None, lang=None):
    out = results
    if quality:
        out = [m for m in out if quality in extract_quality(_text(m))]
    if lang:
        out = [m for m in out if lang in extract_languages(_text(m))]
    return out


def sort_results(results, sort, query):
    if sort == "l":
        return sorted(results, key=lambda m: -size_mb(_text(m)))
    if sort == "s":
        return sorted(results, key=lambda m: (size_mb(_text(m)) == 0, size_mb(_text(m))))
    if sort == "q":
        return sorted(results, key=lambda m: (-quality_rank(_text(m)), -size_mb(_text(m))))

    # "b" = best match: title starts with query → contains query → rest; newest first
    norm = clean_title(query).lower()

    def rel(m):
        t = clean_title(m.get("title") or "").lower()
        if norm and t.startswith(norm):
            r = 0
        elif norm and norm in t:
            r = 1
        else:
            r = 2
        return (r, -(m.get("message_id") or 0))

    return sorted(results, key=rel)


def parse_query(text):
    """'Jailer 2 1080p Hindi' → ('Jailer 2', '1080P', 'Hindi')."""
    quality = None
    lang = None

    qs = QUALITY_RE.findall(text)
    if qs:
        quality = qs[0].upper()
    ls = extract_languages(text)
    if ls:
        lang = ls[0]

    cleaned = QUALITY_RE.sub(" ", text)
    for name in LANGS:
        cleaned = LANG_RE[name].sub(" ", cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()

    if not cleaned:           # user typed only "hindi" / "1080p" → treat as a normal search
        return text.strip(), None, None
    return cleaned, quality, lang


# ---- state <-> 3-char callback code (survives restarts, tiny) ----

def enc_state(quality, lang, sort):
    qc = "0" if not quality else B36[QUALITY_ORDER.index(quality) + 1]
    lc = "0" if not lang else B36[LANGS.index(lang) + 1]
    return f"{qc}{lc}{sort if sort in SORTS else 'b'}"


def dec_state(code):
    try:
        qc, lc, sc = code[0], code[1], code[2]
        quality = None if qc == "0" else QUALITY_ORDER[B36.index(qc) - 1]
        lang = None if lc == "0" else LANGS[B36.index(lc) - 1]
        sort = sc if sc in SORTS else "b"
        return (quality, lang, sort)
    except Exception:
        return DEFAULT_STATE


def get_view(query, offset=0, state=DEFAULT_STATE):
    """Everything needed to draw one page: (page_items, filtered_total, qualities, langs)."""
    quality, lang, sort = state
    all_results = get_all_results(query)
    qualities = get_available_qualities(all_results)
    langs = get_available_langs(all_results)
    filtered = sort_results(apply_filters(all_results, quality, lang), sort, query)
    return filtered[offset: offset + LIMIT], len(filtered), qualities, langs


# =========================================================
# 🔥 PREMIUM BUTTON BUILDER
# =========================================================

def movie_parts(movie):
    """(size, title) of one file, e.g. ('2.91 GB', 'Jailer 2 (2026) • 1080P') — no emoji clutter."""
    raw = movie.get("caption") or movie.get("title") or "Movie"
    first_line = raw.split("\n")[0]
    if len(first_line.strip()) < 3:
        first_line = movie.get("title") or "Movie"

    size = extract_size(raw)
    title = clean_movie_title(first_line)
    title = SIZE_RE.sub("", title).strip(" »|•-:·")
    title = re.sub(r'\s+', ' ', title) or "Movie"

    extra = [q for q in extract_quality(raw)[:2] if q.lower() not in title.lower()]
    if extra:
        title += " • " + " • ".join(extra)
    return size, title


def movie_label(movie):
    """'2.91 GB » Jailer 2 (2026) 1080p Telugu'"""
    size, title = movie_parts(movie)
    label = f"{size} » {title}" if size else title
    return label[:60]


def _chip_rows(chips, per_row):
    return [chips[i:i + per_row] for i in range(0, len(chips), per_row)]


def build_buttons(results, query, offset, total, state=DEFAULT_STATE, qualities=None, langs=None):
    q = safe_query(query)
    quality, lang, sort = state
    total_pages = max(1, -(-total // LIMIT))
    current_page = offset // LIMIT + 1
    rows = []

    def cb(action, off, st):
        return f"{action}|{off}|{enc_state(*st)}|{q}"

    # ---- quality chips (only when there is something to choose) ----
    if qualities and len(qualities) > 1:
        chips = [btn(("✓ " if not quality else "") + "All Quality",
                     cb("v", 0, (None, lang, sort)),
                     style=STYLE_ACTIVE if not quality else STYLE_CONTROL)]
        for item in qualities:
            on = quality == item
            chips.append(btn(("✓ " if on else "") + item,
                             cb("v", 0, (None if on else item, lang, sort)),
                             style=STYLE_ACTIVE if on else STYLE_CONTROL))
        rows += _chip_rows(chips, 4)

    # ---- language chips ----
    if langs and len(langs) > 1:
        chips = [btn(("✓ " if not lang else "") + "All Languages",
                     cb("v", 0, (quality, None, sort)),
                     style=STYLE_ACTIVE if not lang else STYLE_CONTROL)]
        for item in langs:
            on = lang == item
            chips.append(btn(("✓ " if on else "") + item,
                             cb("v", 0, (quality, None if on else item, sort)),
                             style=STYLE_ACTIVE if on else STYLE_CONTROL))
        rows += _chip_rows(chips, 3)

    # ---- sort + count ----
    next_sort = SORTS[(SORTS.index(sort) + 1) % len(SORTS)]
    rows.append([
        btn(f"Sort: {SORT_LABEL[sort]}", cb("v", 0, (quality, lang, next_sort)), style=STYLE_CONTROL),
        btn(f"{total} files", "noop"),
    ])

    # ---- send all ----
    if results:
        rows.append([btn(f"Send All ({len(results)}) Via PM", cb("a", offset, state),
                         style=STYLE_CONTROL)])

    # ---- files ----
    for movie in results:
        rows.append([btn(movie_label(movie),
                         f"get|{movie['message_id']}|{movie['channel_id']}",
                         style=STYLE_FILE)])

    # ---- pagination ----
    if total_pages > 1:
        nav = []
        if current_page > 1:
            nav.append(btn("« First", cb("v", 0, state), style=STYLE_NAV))
            nav.append(btn("‹ Prev", cb("v", max(0, offset - LIMIT), state), style=STYLE_NAV))
        if current_page < total_pages:
            nav.append(btn("Next ›", cb("v", offset + LIMIT, state), style=STYLE_NAV))
            nav.append(btn("Last »", cb("v", (total_pages - 1) * LIMIT, state), style=STYLE_NAV))
        if nav:
            rows.append(nav)

        pages = []
        for p in range(max(1, current_page - 2), min(total_pages, current_page + 2) + 1):
            if p == current_page:
                pages.append(btn(f"• {p} / {total_pages} •", "noop", style=STYLE_PAGE))
            else:
                pages.append(btn(str(p), cb("v", (p - 1) * LIMIT, state)))
        rows.append(pages)

    rows.append([btn("Close", "close", style=STYLE_NAV)])
    return {"inline_keyboard": rows}


# =========================================================
# 📤 SEND MOVIE
# =========================================================

AAINIX_BRAND = "🍿 Powered By : Metflix"


def fetch_caption(channel_id, message_id):
    """Look the caption up in all tables in parallel."""
    def one(table):
        try:
            r = requests.get(
                f"{SUPABASE_URL}/rest/v1/{table}", headers=HEADERS,
                params={"select": "caption", "message_id": f"eq.{message_id}",
                        "channel_id": f"eq.{channel_id}", "limit": 1},
                timeout=5)
            if r.status_code == 200:
                rows = r.json()
                if rows:
                    return rows[0].get("caption") or ""
        except Exception as e:
            logger.error(f"Caption Fetch Error: {e}")
        return None

    with ThreadPoolExecutor(max_workers=len(ALL_TABLES)) as executor:
        for cap in executor.map(one, ALL_TABLES):
            if cap is not None:
                return cap
    return None


def build_caption(raw_caption):
    text = "📥 Download Movie"

    if raw_caption:
        t = raw_caption.replace("\r\n", "\n").replace("\r", "\n")
        t = re.sub(r'filmy\s*men', 'Metflix', t, flags=re.IGNORECASE)
        t = re.sub(r'https?://\S+', '', t)
        t = re.sub(r'www\.\S+', '', t)
        t = re.sub(r'@\w+', '', t)
        t = re.sub(r'#\w+', '', t)
        t = "\n".join(line.rstrip() for line in t.split("\n")).strip()
        if len(t) >= 3:
            text = t

    # Telegram caption limit is 1024 chars — keep room for branding + promo
    if len(text) > 800:
        text = text[:797].rstrip() + "..."

    if "Powered By : Metflix" not in text:
        text += f"\n\n{AAINIX_BRAND}"

    promo = (
        f'\n\n🎯 <b>Confused ki aaj kya dekhein? AAINIX try karo!</b>\n'
        f'Movie/series decide karna ab easy — bina spoilers, bina confusion.\n'
        f'🌐 <a href="{SITE_URL}">aainix.com</a>'
    )
    return esc(text) + promo


_UNSET = object()


def send_movie_to_user(chat_id, channel_id, message_id, caption=_UNSET):
    """Returns True if the file reached the user.
    Only files that are in the library can be sent: a forged deep link such as
    t.me/bot?start=get_5_-100123 must never make the bot copy messages out of other chats."""
    try:
        if caption is _UNSET:
            caption = fetch_caption(channel_id, message_id)
        if caption is None:
            logger.warning(f"Refused to send {channel_id}/{message_id}: not in the library")
            return False
        final_caption = build_caption(caption)

        res = tg("copyMessage", chat_id=chat_id, from_chat_id=channel_id,
                 message_id=message_id, caption=final_caption, parse_mode="HTML")
        if res.get("ok"):
            logger.info("Movie sent successfully")
            return True

        if res.get("error_code") in (403, 429):    # blocked / flood → retry is pointless
            return False

        # retry 1: copy with the original caption (our caption may have failed to parse)
        res = tg("copyMessage", chat_id=chat_id, from_chat_id=channel_id, message_id=message_id)
        if res.get("ok"):
            return True

        # last resort: at least send the text
        return bool(send_message(chat_id, final_caption))

    except Exception as e:
        logger.error(f"Send movie error: {e}")
        return False


def send_many(target_chat, items, group_chat=None):
    """Background worker for 'Send All' — never blocks the webhook."""
    sent = 0
    for channel_id, message_id in items:
        if send_movie_to_user(target_chat, channel_id, message_id):
            sent += 1
        time.sleep(0.8)  # anti flood

    if sent == 0:
        if group_chat and BOT_USERNAME:
            send_message(group_chat,
                         "Couldn't DM you the files. Please start the bot first, then try again.\n"
                         "Files DM me nahi bhej paya. Pehle bot ko Start karo.",
                         {"inline_keyboard": [[btn("Start Bot", url=f"https://t.me/{BOT_USERNAME}?start=1",
                                                   style=STYLE_CONTROL)]]})
        else:
            send_message(target_chat, "Couldn't send the files. Please try again in a while.\n"
                                    "Files send nahi ho paayi, thodi der baad try karo.")
        return

    send_message(target_chat, f"<b>{sent}</b> / {len(items)} files successfully sent.")


# =========================================================
# 🗃 INSERT (channel posts → DB)
# =========================================================

def insert_movie(title, message_id, caption, channel_id, file_id):
    try:
        clean_title_str = clean_title(title)
        table = get_search_tables(clean_title_str)[0]

        def clean_for_insert(caption_text):
            if not caption_text:
                return ""
            caption_text = caption_text.replace("\r\n", "\n").replace("\r", "\n")
            caption_text = re.sub(r'(?<!\w)@[\w_]+', '', caption_text)
            caption_text = re.sub(r'https?://\S+', '', caption_text)
            caption_text = re.sub(r'www\.\S+', '', caption_text)
            caption_text = re.sub(r'(?<!\w)#\w+', '', caption_text)
            lines = [line.rstrip() for line in caption_text.split("\n")]
            return "\n".join(lines).strip()

        clean_cap = clean_for_insert(caption)
        cache_key = f"{channel_id}_{message_id}"

        if cache_key in INSERTED_IDS:
            logger.info(f"Skipped {table} (cache duplicate)")
            return

        res_check = requests.get(
            f"{SUPABASE_URL}/rest/v1/{table}", headers=HEADERS,
            params={"select": "message_id", "message_id": f"eq.{message_id}",
                    "channel_id": f"eq.{channel_id}", "limit": 1},
            timeout=5)

        if res_check.status_code != 200:
            logger.error(f"Check failed {table} - {res_check.text}")
            return

        if res_check.json():
            INSERTED_IDS.add(cache_key)
            logger.info(f"Skipped {table} (already exists)")
            return

        data = {
            "title": clean_title_str,
            "message_id": message_id,
            "channel_id": channel_id,
            "caption": clean_cap,
            "file_id": file_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

        res = requests.post(f"{SUPABASE_URL}/rest/v1/{table}", json=data, headers=HEADERS, timeout=5)

        if res.status_code in [200, 201]:
            INSERTED_IDS.add(cache_key)
            logger.info(f"Inserted {table} → {message_id}")
            return clean_title_str
        else:
            logger.error(f"Insert failed {table} → {res.text}")

    except Exception as e:
        logger.error(f"insert_movie fatal error: {e}")


# =========================================================
# 🧠 SMART GROUP LOGIC
# =========================================================

CHATTER_WORDS = {
    "hi", "hii", "hello", "hlo", "hey", "ok", "okay", "k", "thanks", "thank", "thx", "you",
    "bro", "bhai", "sir", "please", "plz", "pls", "yes", "no", "haan", "nahi", "nhi", "kya",
    "hai", "hmm", "lol", "good", "morning", "night", "nice", "wow", "bye", "done", "yaar",
    "bhaiya", "mam", "madam", "sorry", "welcome", "gm", "gn", "acha", "accha", "theek", "thik",
}


def looks_like_chatter(text):
    """True for group messages that are clearly not a movie search."""
    t = text.strip()
    words = t.split()
    if not words or t.startswith("/"):
        return True
    if len(words) > GROUP_MAX_WORDS or len(t) > GROUP_MAX_CHARS:
        return True
    if re.search(r'https?://|www\.|t\.me/|@\w+', t, re.I):
        return True
    if len(re.sub(r'[\W_]', '', t)) < 3:
        return True
    if all(w.lower().strip(".,!?") in CHATTER_WORDS for w in words):
        return True
    return False


def extract_query(text):
    """
    '/search@bot jailer' / '@bot jailer' / 'jailer'  →  (query_text, explicit)
    explicit=True means the user addressed the bot directly.
    """
    t = text.strip()
    explicit = False

    m = re.match(r'^/(?:search|s|movie|find)(?:@\w+)?(?:\s+(.*))?$', t, re.I | re.S)
    if m:
        t = (m.group(1) or "").strip()
        explicit = True

    if BOT_USERNAME:
        t2 = re.sub(rf'@{re.escape(BOT_USERNAME)}\b', ' ', t, flags=re.I)
        if t2 != t:
            explicit = True
            t = t2

    return re.sub(r'\s+', ' ', t).strip(), explicit


def group_cooldown_ok(user_id):
    now = time.time()
    if len(LAST_SEARCH) > 2000:
        for k in [k for k, ts in LAST_SEARCH.items() if now - ts > 60]:
            LAST_SEARCH.pop(k, None)
    last = LAST_SEARCH.get(user_id, 0)
    if now - last < GROUP_COOLDOWN:
        return False
    LAST_SEARCH[user_id] = now
    return True


def requester_id(message):
    """The user who triggered a result message (we reply to their message in groups)."""
    r = message.get("reply_to_message") or {}
    return (r.get("from") or {}).get("id")


# =========================================================
# 💬 MESSAGE HANDLERS
# =========================================================

HELP_TEXT = (
    "<b>How to use</b>\n\n"
    "Type a movie or series name.\n"
    "Filters work too: <code>Jailer 2 1080p Hindi</code>\n"
    "Wrong spelling? The bot suggests the right one.\n\n"
    "Not found? Send <code>/request movie name</code> and we'll tell you once it's added.\n\n"
    "In groups: <code>/search name</code> or mention the bot.\n\n"
    "<b>Kaise use karein</b>\n"
    "Movie ka naam type karo. Nahi mili to <code>/request naam</code> bhejo, add hote hi bata denge."
)


def app_markup():
    """'Open Metflix App' button (a t.me link, so it also works inside groups)."""
    if not BOT_USERNAME:
        return None
    return {"inline_keyboard": [[btn("Open Metflix App", url=f"https://t.me/{BOT_USERNAME}?startapp",
                                     style=STYLE_CONTROL)]]}


def handle_start(chat_id, user, text, reply_to=None, thread=None):
    user_id = user.get("id")
    parts = text.split()

    # deep link: /start get_<message_id>_<channel_id>
    if len(parts) > 1 and parts[1].startswith("get_"):
        try:
            mid, cid = parts[1][4:].split("_", 1)
            message_id, channel_id = int(mid), int(cid)
        except Exception:
            send_message(chat_id, "Invalid link.")
            return

        if check_access(chat_id, user_id):
            if not send_movie_to_user(chat_id, channel_id, message_id):
                send_message(chat_id, "Sorry, this file isn't available any more.\n"
                                      "Yeh file ab available nahi hai.")
        return

    name = esc(user.get("first_name", "User"))
    welcome = (
        f"<b>Welcome {name}!</b>\n\n"
        "Latest movies & series are right here. Just type a movie name and get results instantly.\n"
        "Bas movie ka naam type karo, result turant milega.\n\n"
        "<i>Fast Search  •  Instant Access  •  Private Delivery</i>\n\n"
        "Example: <code>Pushpa</code>, <code>KGF 1080p</code>, <code>Animal Hindi</code>"
    )

    not_joined = get_not_joined_chats(user_id)
    if not_joined:
        welcome += ("\n\nPlease join the channels below before you start.\n"
                    "Start karne se pehle neeche diye channels join kar lo.")
        send_message(chat_id, welcome, join_buttons(user_id, not_joined),
                     reply_to=reply_to, thread=thread)
    else:
        send_message(chat_id, welcome, app_markup(), reply_to=reply_to, thread=thread)


def deliver_results(chat_id, q_text, filters, reply_to, thread, in_group, tmdb=None):
    """Search and send the result card. Returns True if a card was sent.
    `tmdb` (optional) = an already-confirmed TMDB pick, so the card shows exactly that poster."""
    query = safe_query(q_text)
    if not query:
        return False

    state = (filters[0], filters[1], "b")
    note = None

    page, total, qualities, langs = get_view(query, 0, state)

    if not total and (filters[0] or filters[1]):          # filters too strict → drop them
        wanted = " ".join(x for x in filters if x)
        note = (f"No {wanted} file found, showing all files instead.\n"
                f"{wanted} wali file nahi mili, saari files dikha raha hu.")
        state = DEFAULT_STATE
        page, total, qualities, langs = get_view(query, 0, state)

    if not page:
        return False

    markup = build_buttons(page, query, 0, total, state, qualities, langs)
    tmdb = tmdb or get_tmdb_data(q_text)

    msg_id = None
    if tmdb and tmdb.get("poster"):
        msg_id = send_photo(chat_id, tmdb["poster"], result_caption(tmdb, note), markup,
                            reply_to=reply_to, thread=thread)

    if not msg_id:   # no poster, or Telegram rejected it
        body = f"Results for <b>{esc(query)}</b>"
        if note:
            body += f"\n<i>{esc(note)}</i>"
        body += "\n\nSelect your file:"
        msg_id = send_message(chat_id, body, markup, reply_to=reply_to, thread=thread)

    autodelete_in_groups(chat_id, msg_id, in_group)
    return True


def send_not_found(chat_id, q_text, shown_text, explicit, in_group, reply_to, thread):
    """Nothing in the DB: show 'Did you mean' (files we have) + TMDB options
    ('Kya inme se aapki movie hai?') + a request fallback."""
    q = safe_query(q_text)
    if not q:
        return

    strict = in_group and not explicit
    sug = suggest_titles(q_text, strict=strict, limit=3)
    cands = tmdb_candidates(q_text, n=TMDB_OPTIONS,
                            min_sim=TMDB_STRICT_SIM if strict else 0.0)

    # don't show a TMDB option that only repeats a DB suggestion
    have = {clean_title(s).lower() for s in sug}
    cands = [c for c in cands if clean_title(c["title"]).lower() not in have]

    if not sug and not cands and strict:
        return          # random chatter that slipped through → no spam in groups

    rows = [[btn(sname, f"s|{safe_query(sname)}", style=STYLE_FILE)] for sname in sug]
    rows += [[btn(tmdb_label(c), f"tm|{c['kind']}|{c['id']}", style=STYLE_FILE)] for c in cands]

    if cands:
        rows.append([btn("Not listed? Request as typed", f"rq|{q}",
                         style=STYLE_CONTROL)])
    else:
        rows.append([btn("Request This Movie", f"rq|{q}", style=STYLE_CONTROL)])
    rows.append([btn("Close", "close", style=STYLE_NAV)])

    if sug or cands:
        text = ("<b>Not found</b>\n\nIs your movie one of these? Pick one:\n"
                "Kya inme se aapki movie hai? Ek chuno:")
    else:
        text = ("<b>No Results Found</b>\n\n"
                f"You searched: <code>{esc(shown_text[:100])}</code>\n\n"
                "Check the spelling, or submit a request below.\n"
                "Spelling check karo, ya neeche se request submit karo.")

    msg_id = send_message(chat_id, text, {"inline_keyboard": rows}, reply_to=reply_to, thread=thread)
    autodelete_in_groups(chat_id, msg_id, in_group)


def offer_request(chat_id, info, reply_to, thread, in_group):
    """User picked a TMDB title that is not in our DB → show it with a Request button."""
    year = f" ({esc(info['year'])})" if info.get("year") else ""
    try:
        rating = f"\n★ <b>{float(info['rating']):.1f}</b> / 10"
    except (TypeError, ValueError):
        rating = ""

    caption = (f"<b>{esc(info['title'])}</b>{year}{rating}\n\n"
               "This isn't in our database yet. Request it and we'll tell you once it's added.\n"
               "Ye abhi database me nahi hai. Request kar do, add hote hi bata denge.")
    markup = {"inline_keyboard": [
        [btn("Request This Movie", f"rt|{info['kind']}|{info['id']}", style=STYLE_CONTROL)],
        [btn("Close", "close", style=STYLE_NAV)],
    ]}

    msg_id = None
    if info.get("poster"):
        msg_id = send_photo(chat_id, info["poster"], caption, markup,
                            reply_to=reply_to, thread=thread)
    if not msg_id:
        msg_id = send_message(chat_id, caption, markup, reply_to=reply_to, thread=thread)

    autodelete_in_groups(chat_id, msg_id, in_group)


def handle_search(msg, text):
    chat = msg["chat"]
    chat_id = chat["id"]
    user = msg.get("from") or {}
    user_id = user.get("id")
    in_group = is_group_chat(chat)
    thread = thread_of(msg)
    reply_to = msg.get("message_id") if in_group else None

    query_text, explicit = extract_query(text)

    if not query_text:
        if explicit:
            send_message(chat_id, "Please type a movie name, e.g. <code>/search Jailer 2</code>\n"
                         "Movie ka naam bhi likho.",
                         reply_to=reply_to, thread=thread)
        return

    # ---- group gating: stay quiet unless it really looks like a search ----
    if in_group:
        if not explicit and looks_like_chatter(query_text):
            return
        if not group_cooldown_ok(user_id):
            return

    # ---- smart query: pull quality / language out of the text ----
    q_text, f_quality, f_lang = parse_query(query_text)

    if deliver_results(chat_id, q_text, (f_quality, f_lang), reply_to, thread, in_group):
        return

    send_not_found(chat_id, q_text, query_text, explicit, in_group, reply_to, thread)


# =========================================================
# 📩 MOVIE REQUESTS  (saved in the Supabase table `movie_requests`)
# =========================================================
# One row = one user waiting for one title. The same title always gets the same
# req_key, so many users share ONE admin message (with a live "Requests: N" count).
# Rows are deleted as soon as the user has been notified (or after REQUEST_TTL_DAYS),
# so the table stays tiny. Nothing lives in RAM, so Render restarts lose nothing.

REQ_TABLE = "movie_requests"
REQUEST_TTL_DAYS = 60
PROCESSING = set()           # request keys being notified right now (double-click guard)
_LAST_CLEANUP = [0.0]


def _sb_url(table):
    return f"{SUPABASE_URL}/rest/v1/{table}"


def sb_select(table, params):
    """List of rows, or None when the call failed (so 'empty' and 'error' stay different)."""
    try:
        r = requests.get(_sb_url(table), headers=HEADERS, params=params, timeout=8)
        if r.status_code == 200:
            data = r.json()
            return data if isinstance(data, list) else None
        logger.error(f"Supabase select {table}: {r.status_code} {r.text[:200]}")
    except Exception as e:
        logger.error(f"Supabase select {table} error: {e}")
    return None


def sb_insert(table, row):
    """Returns 'ok', 'dup' (unique violation) or 'error'."""
    try:
        r = requests.post(_sb_url(table), headers=HEADERS, json=row, timeout=8)
        if r.status_code in (200, 201):
            return "ok"
        if r.status_code == 409:
            return "dup"
        logger.error(f"Supabase insert {table}: {r.status_code} {r.text[:200]}")
    except Exception as e:
        logger.error(f"Supabase insert {table} error: {e}")
    return "error"


def sb_patch(table, params, data):
    try:
        r = requests.patch(_sb_url(table), headers=HEADERS, params=params, json=data, timeout=8)
        if r.status_code in (200, 204):
            return True
        logger.error(f"Supabase patch {table}: {r.status_code} {r.text[:200]}")
    except Exception as e:
        logger.error(f"Supabase patch {table} error: {e}")
    return False


def sb_delete(table, params):
    try:
        r = requests.delete(_sb_url(table), headers=HEADERS, params=params, timeout=8)
        if r.status_code in (200, 204):
            return True
        logger.error(f"Supabase delete {table}: {r.status_code} {r.text[:200]}")
    except Exception as e:
        logger.error(f"Supabase delete {table} error: {e}")
    return False


def request_targets():
    if REQUEST_CHAT_ID:
        return [REQUEST_CHAT_ID]
    return list(ADMIN_IDS)


def clean_request_name(text):
    t = re.sub(r'https?://\S+|www\.\S+|@\w+', ' ', text or '')
    return re.sub(r'\s+', ' ', t).strip()[:80].strip()


def is_admin(user_id, chat_id):
    if user_id in ADMIN_IDS:
        return True
    try:
        res = requests.get(f"{API_URL}/getChatMember",
                           params={"chat_id": chat_id, "user_id": user_id}, timeout=5).json()
        return res.get("ok") and res["result"].get("status") in ("administrator", "creator")
    except Exception:
        return False


def request_key(tmdb, name):
    """Same title → same key. TMDB picks use their id; typed names use the cleaned name."""
    if tmdb:
        return f"{tmdb['kind']}{tmdb['id']}"
    return "n:" + re.sub(r'\s+', ' ', clean_title(name).lower())[:60]


def cleanup_old_requests():
    """Drop requests nobody answered for REQUEST_TTL_DAYS (runs at most once an hour)."""
    now = time.time()
    if now - _LAST_CLEANUP[0] < 3600:
        return
    _LAST_CLEANUP[0] = now
    cutoff = (datetime.now(timezone.utc) - timedelta(days=REQUEST_TTL_DAYS)).isoformat()
    sb_delete(REQ_TABLE, {"created_at": f"lt.{cutoff}"})


def admin_request_text(row, count, latest=None, status=None):
    """The admin message is rebuilt from database data every time — no text parsing."""
    year = f" ({esc(row['year'])})" if row.get("year") else ""
    kind = row.get("kind")
    kind_label = {"m": "Movie", "t": "Series"}.get(kind, "Typed name (no TMDB match)")

    lines = ["<b>New Movie Request</b>", "",
             f"Movie: <code>{esc(row.get('title'))}</code>{year}",
             f"Type: {kind_label}"]
    if kind in ("m", "t") and row.get("tmdb_id"):
        path = "tv" if kind == "t" else "movie"
        lines.append(f"TMDB: https://www.themoviedb.org/{path}/{row['tmdb_id']}")
    lines.append(f"Requests: <b>{count}</b>")
    if latest:
        lines.append(f"Latest: {esc(latest)}")
    if not status:
        lines += ["", "Tap the name to copy it. Upload the movie with this name in the caption "
                      "and everybody who asked is notified automatically."]
    if status:
        lines += ["", f"<b>{status}</b>"]
    return "\n".join(lines)


def admin_markup(anchor_id):
    return {"inline_keyboard": [[
        btn("Added", f"ra|ok|{anchor_id}", style="success"),
        btn("Not Available", f"ra|no|{anchor_id}", style="danger"),
    ]]}


def request_core(user, chat_id, origin, name_raw, tmdb=None):
    """The whole request logic with NO chat messages, shared by the bot and the Mini App.
    Returns (status, info). status: ok | bad_name | available | no_admin | db_error |
    already | limit | admin_fail.   info: name, year, count, probe, show_cb."""
    uid = user.get("id")
    name = clean_request_name(tmdb["title"] if tmdb else name_raw)
    info = {"name": name}
    norm = clean_title(name).lower()

    if len(norm) < 2:
        return "bad_name", info

    # already in the library? then nobody needs to bother the admins
    if tmdb:
        probes = title_variants(tmdb.get("search_names") or [name])
        show_cb = f"tm|{tmdb['kind']}|{tmdb['id']}"
    else:
        probes = [safe_query(parse_query(name)[0])]
        show_cb = None
    for p in probes:
        if p and get_all_results(p):
            info.update(probe=p, show_cb=show_cb)
            return "available", info

    targets = request_targets()
    if not targets:
        return "no_admin", info

    cleanup_old_requests()
    key = request_key(tmdb, name)
    cols = "id,user_id,title,year,kind,tmdb_id,admin_chat,admin_msg"

    rows = sb_select(REQ_TABLE, {"select": cols, "req_key": f"eq.{key}", "order": "id.asc", "limit": 1000})
    if rows is None:
        return "db_error", info

    if any(r.get("user_id") == uid for r in rows):
        return "already", info

    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    mine = sb_select(REQ_TABLE, {"select": "id", "user_id": f"eq.{uid}", "created_at": f"gte.{since}",
                                 "limit": REQUEST_LIMIT_PER_DAY})
    if mine is None:
        return "db_error", info
    if len(mine) >= REQUEST_LIMIT_PER_DAY:
        return "limit", info

    status = sb_insert(REQ_TABLE, {
        "req_key": key,
        "kind": tmdb["kind"] if tmdb else "n",
        "tmdb_id": tmdb["id"] if tmdb else None,
        "title": name,
        "year": (tmdb.get("year") or None) if tmdb else None,
        "user_id": uid,
        "chat_id": chat_id,
        "user_name": (user.get("first_name") or "User")[:40],
        "username": user.get("username"),
    })
    if status == "dup":
        return "already", info
    if status != "ok":
        return "db_error", info

    invalidate_pending()
    rows = sb_select(REQ_TABLE, {"select": cols, "req_key": f"eq.{key}", "order": "id.asc", "limit": 1000})
    if not rows:
        return "db_error", info

    mine_row = next((r for r in rows if r.get("user_id") == uid), None)
    anchor = rows[0]
    count = len(rows)

    by = user.get("first_name", "User")
    if user.get("username"):
        by += f" @{user['username']}"
    latest = f"{by} ({uid}) · {origin}"

    text = admin_request_text(anchor, count, latest)
    markup = admin_markup(anchor["id"])

    if anchor.get("admin_msg"):
        # someone already asked → keep ONE admin message, just refresh its counter
        tg("editMessageText", chat_id=anchor["admin_chat"], message_id=anchor["admin_msg"],
           text=text, parse_mode="HTML", reply_markup=json.dumps(markup))
    else:
        first = None
        for target in targets:
            mid = send_message(target, text, markup)
            if mid and first is None:
                first = (target, mid)

        if not first:       # admins could not be reached → undo, so the user can simply retry
            if mine_row:
                sb_delete(REQ_TABLE, {"id": f"eq.{mine_row['id']}"})
            return "admin_fail", info

        sb_patch(REQ_TABLE, {"id": f"eq.{anchor['id']}"}, {"admin_chat": first[0], "admin_msg": first[1]})

    info.update(year=anchor.get("year"), count=count)
    return "ok", info


MSG_SAVE_FAIL = ("Couldn't save your request right now. Please try again shortly.\n"
                 "Request abhi save nahi ho paayi, thodi der baad try karo.")


def submit_request(user, chat, name_raw, reply_to=None, thread=None, tmdb=None):
    """Save the request and tell the user what happened. Returns True if it was saved.
    `tmdb` = a confirmed TMDB pick (from tmdb_detail); without it the typed name is used."""
    chat_id = chat["id"]
    in_group = is_group_chat(chat)

    def say(text, buttons=None):
        mid = send_message(chat_id, text, buttons, reply_to=reply_to, thread=thread)
        autodelete_in_groups(chat_id, mid, in_group)

    origin = chat.get("title") or ("Group" if in_group else "Private chat")
    status, info = request_core(user, chat_id, origin, name_raw, tmdb)
    name = info.get("name", "")

    if status == "ok":
        year = f" ({esc(info['year'])})" if info.get("year") else ""
        reply = (f"<b>Request submitted ✅</b>\nRequest submit ho gayi.\n\n{esc(name)}{year}\n\n"
                 "We'll notify you here as soon as it's added.\nAdd hote hi bata denge.")
        if info["count"] > 1:
            others = info["count"] - 1
            reply += (f"\n\n{others} more {'person is' if others == 1 else 'people are'} waiting for this too.\n"
                      f"{others} aur log bhi wait kar rahe hain.")
        say(reply)
        return True

    if status == "bad_name":
        say("Please type a movie name, e.g. <code>/request Jailer 2</code>\n"
            "Movie ka naam bhi likho.")
    elif status == "available":
        say(f"<b>{esc(name)}</b> is already available!\n(pehle se available hai)",
            {"inline_keyboard": [[btn("Show Results", info.get("show_cb") or f"s|{info['probe']}",
                                      style=STYLE_CONTROL)]]})
    elif status == "no_admin":
        say("The request system isn't set up yet. Please contact the admin.\n"
            "Request system abhi set nahi hai.")
    elif status == "limit":
        say(f"Daily limit reached ({REQUEST_LIMIT_PER_DAY} requests). Please try again tomorrow.\n"
            "Aaj ki limit poori ho gayi, kal dobara try karo.")
    elif status == "already":
        say(f"You've already requested <b>{esc(name)}</b>. We'll tell you once it's added.\n"
            "Aap ye request pehle hi kar chuke ho.")
    elif status == "admin_fail":
        say("Couldn't send your request. Please try again shortly.\n"
            "Request bhej nahi paya, thodi der baad try karo.")
    else:
        say(MSG_SAVE_FAIL)
    return False


# ---------------- notifying the requesters ----------------

def request_notice(row, ok):
    """Hindi + English message for one requester (and the button that goes with it)."""
    title = esc(row.get("title") or "Movie")
    year = f" ({esc(row['year'])})" if row.get("year") else ""

    if ok:
        text = (f"✅ <b>{title}</b>{year} अब उपलब्ध है!\nनीचे दिया बटन दबाकर देखें।\n\n"
                f"✅ <b>{title}</b>{year} is now available!\nTap the button below to get it.")
        if row.get("kind") in ("m", "t") and row.get("tmdb_id"):
            cb = f"tm|{row['kind']}|{row['tmdb_id']}"
        else:
            cb = f"s|{safe_query(row.get('title') or '')}"
        return text, {"inline_keyboard": [[btn("अभी खोजें · Search Now", cb, style=STYLE_CONTROL)]]}

    text = (f"❌ माफ़ कीजिए, <b>{title}</b>{year} अभी उपलब्ध नहीं है। "
            f"कुछ दिन बाद दोबारा request कर सकते हैं।\n\n"
            f"❌ Sorry, <b>{title}</b>{year} isn't available right now. "
            f"You can request it again in a few days.")
    return text, None


def finish_request(rows, ok, admin_name, admin_chat, admin_msg, key):
    """Tell every requester, delete their rows one by one, then close the admin message.
    Runs in a background thread; safe to re-run because finished rows are already gone."""
    try:
        notified = 0
        failed_in_group = {}      # group chat id → rows whose DM could not be delivered
        text, markup = request_notice(rows[0], ok)    # same title for everybody who asked

        for r in rows:
            if send_message(r["user_id"], text, markup):
                notified += 1
            elif (r.get("chat_id") or 0) < 0:
                failed_in_group.setdefault(r["chat_id"], []).append(r)
            sb_delete(REQ_TABLE, {"id": f"eq.{r['id']}"})
            time.sleep(0.05)

        # people who never started the bot in DM → one tag message in the group they asked from
        for gid, grp in failed_in_group.items():
            mentions = ", ".join(
                f"<a href='tg://user?id={r['user_id']}'>{esc(r.get('user_name') or 'User')}</a>" for r in grp)
            mid = send_message(gid, f"{mentions}\n\n{text}", markup)
            autodelete_in_groups(gid, mid, True)
            if mid:
                notified += len(grp)

        if admin_name is None:
            status = f"Status: Added automatically (upload detected) · {notified}/{len(rows)} users notified"
        else:
            label = "Added" if ok else "Not available"
            status = f"Status: {label} by {esc(admin_name)} · {notified}/{len(rows)} users notified"
        if admin_chat and admin_msg:
            tg("editMessageText", chat_id=admin_chat, message_id=admin_msg, parse_mode="HTML",
               text=admin_request_text(rows[0], len(rows), status=status))
    except Exception as e:
        logger.error(f"finish_request error: {e}")
    finally:
        invalidate_pending()
        PROCESSING.discard(key)


def handle_request_action(q, msg, data, ans):
    """Admin pressed [Added] / [Not Available]. Data = ra|ok|<anchor row id>."""
    parts = data.split("|")
    if len(parts) == 4:                 # button from before Part B
        handle_legacy_request_action(q, msg, data, ans)
        return

    try:
        _, action, aid = parts
        aid = int(aid)
    except Exception:
        ans()
        return

    admin_chat = msg["chat"]["id"]
    admin = q["from"]

    if not is_admin(admin["id"], admin_chat):
        ans("Only admins can do this.\nSirf admin ye kar sakte hain.", alert=True)
        return

    anchor = sb_select(REQ_TABLE, {"select": "req_key", "id": f"eq.{aid}", "limit": 1})
    if anchor is None:
        ans("Database is busy, please press again shortly.\nDatabase abhi busy hai.", alert=True)
        return
    if not anchor:
        ans("This request was already handled.\nYe request pehle hi handle ho chuki hai.", alert=True)
        edit_markup(admin_chat, msg["message_id"], {"inline_keyboard": []})
        return

    key = anchor[0]["req_key"]
    if key in PROCESSING:
        ans("Already being processed...\nYe abhi process ho rahi hai.")
        return

    rows = sb_select(REQ_TABLE, {"select": "*", "req_key": f"eq.{key}", "order": "id.asc", "limit": 1000})
    if rows is None:
        ans("Database is busy, please press again shortly.\nDatabase abhi busy hai.", alert=True)
        return
    if not rows:
        ans("This request was already handled.\nYe request pehle hi handle ho chuki hai.", alert=True)
        return

    PROCESSING.add(key)
    ans(f"Notifying {len(rows)} user(s)...\n{len(rows)} user(s) ko bata rahe hain.")
    threading.Thread(
        target=finish_request,
        args=(rows, action == "ok", admin.get("first_name", "Admin"), admin_chat, msg["message_id"], key),
        daemon=True).start()


def handle_legacy_request_action(q, msg, data, ans):
    """Admin buttons sent before Part B (ra|ok|<user>|<chat>) keep working."""
    try:
        _, action, uid, origin = data.split("|", 3)
        uid, origin = int(uid), int(origin)
    except Exception:
        ans()
        return

    admin_chat = msg["chat"]["id"]
    admin = q["from"]

    if not is_admin(admin["id"], admin_chat):
        ans("Only admins can do this.\nSirf admin ye kar sakte hain.", alert=True)
        return

    text = msg.get("text") or ""
    m = re.search(r'^Movie: (.+)$', text, re.M)
    name = m.group(1).strip() if m else "Your movie"
    m2 = re.search(r'^By: (.+?) \(\d+\)', text, re.M)
    req_name = m2.group(1).strip() if m2 else "User"

    ok = action == "ok"
    status = "Added" if ok else "Not available"

    tg("editMessageText", chat_id=admin_chat, message_id=msg["message_id"],
       text=esc(text) + f"\n\n<b>Status: {status}</b> by {esc(admin.get('first_name', 'Admin'))}",
       parse_mode="HTML")
    ans("Done. The user will be notified.\nUser ko bata diya jaayega.")

    row = {"title": name, "kind": "n", "user_id": uid, "chat_id": origin, "user_name": req_name}
    body, markup = request_notice(row, ok)

    if send_message(uid, body, markup):
        return

    if origin < 0:
        mention = f"<a href='tg://user?id={uid}'>{esc(req_name)}</a>"
        mid = send_message(origin, f"{mention}\n\n{body}", markup)
        autodelete_in_groups(origin, mid, True)


def handle_message(msg):
    chat = msg["chat"]
    chat_id = chat["id"]
    user = msg.get("from") or {}
    text = (msg.get("text") or "").strip()

    if not text:
        return
    if user.get("is_bot") and user.get("id") != ANON_ADMIN_ID:
        return
    if msg.get("is_automatic_forward") or msg.get("via_bot"):
        return

    in_group = is_group_chat(chat)
    thread = thread_of(msg)
    reply_to = msg.get("message_id") if in_group else None

    if re.match(r'^/start(@\w+)?(\s|$)', text):
        handle_start(chat_id, user, text, reply_to=reply_to, thread=thread)
        return

    if re.match(r'^/help(@\w+)?\s*$', text, re.I):
        send_message(chat_id, HELP_TEXT, app_markup(), reply_to=reply_to, thread=thread)
        return

    if re.match(r'^/app(@\w+)?\s*$', text, re.I):
        markup = app_markup()
        send_message(chat_id,
                     "Open the Metflix app: search, request and get your files right inside Telegram.\n"
                     "Metflix app kholo: search, request aur files seedha Telegram me." if markup else
                     "The app isn't available right now.",
                     markup, reply_to=reply_to, thread=thread)
        return

    m = re.match(r'^/(?:request|req)(?:@\w+)?(?:\s+(.*))?$', text, re.I | re.S)
    if m:
        name = clean_request_name(m.group(1) or "")
        q_text = parse_query(name)[0] if name else ""
        # not in the library yet and TMDB knows it → let the user confirm the exact title first
        if (len(clean_title(name)) >= 2 and not get_all_results(safe_query(q_text))
                and tmdb_candidates(q_text, n=1)):
            send_not_found(chat_id, q_text, name, True, in_group, reply_to, thread)
        else:
            submit_request(user, chat, name, reply_to=reply_to, thread=thread)
        return

    handle_search(msg, text)


# =========================================================
# 🎛 CALLBACK HANDLER
# =========================================================

def handle_callback(q):
    state = {"answered": False}

    def ans(text=None, alert=False):
        """Answer the button press exactly once (stops the loading spinner)."""
        if state["answered"]:
            return
        state["answered"] = True
        payload = {"callback_query_id": q["id"]}
        if text:
            payload["text"] = text
            payload["show_alert"] = "true" if alert else "false"
        tg("answerCallbackQuery", timeout=5, **payload)

    data = q.get("data") or ""
    user_id = q["from"]["id"]
    msg = q.get("message")

    if not msg:
        ans()
        return

    chat = msg["chat"]
    chat_id = chat["id"]
    message_id = msg["message_id"]
    in_group = is_group_chat(chat)
    thread = thread_of(msg)

    try:
        # ---------- passive buttons ----------
        if data == "noop":
            ans()
            return

        if data == "verify":
            if not get_not_joined_chats(user_id):
                ans("Verified! Now pick your movie.\nAb movie select karo.", alert=True)
            else:
                ans("You haven't joined yet. Please join the channel first.\nAbhi tak join nahi kiya.", alert=True)
            return

        # ---------- admin decision on a movie request ----------
        if data.startswith("ra|"):
            handle_request_action(q, msg, data, ans)
            return

        # ---------- only the person who searched may use a group result ----------
        if in_group:
            owner = requester_id(msg)
            if owner and owner != ANON_ADMIN_ID and owner != user_id:
                ans("This result belongs to someone else. Type your own movie name.\n"
                    "Ye result kisi aur ke liye hai.", alert=True)
                return

        # ---------- close ----------
        if data == "close":
            ans()
            tg("deleteMessage", chat_id=chat_id, message_id=message_id)

        # ---------- view (page / filters / sort) and send-all ----------
        elif data.startswith("v|") or data.startswith("a|"):
            action, off, code, query = data.split("|", 3)
            offset = int(off)
            view_state = dec_state(code)

            page, total, qualities, langs = get_view(query, offset, view_state)

            if not page:
                ans("No files for this combination.\nIs combination me koi file nahi mili." if offset == 0
                    else "No more files found.\nAur files nahi mili.",
                    alert=True)
                return

            if action == "v":
                ans()
                edit_markup(chat_id, message_id,
                            build_buttons(page, query, offset, total, view_state, qualities, langs))
                return

            # send all (this page, with current filters)
            ans()
            if not check_access(chat_id, user_id, thread=thread):
                return

            if in_group:
                send_message(chat_id, "Sending the files to your DM...\nFiles aapke DM me bhej raha hu...",
                             thread=thread)

            target = user_id if in_group else chat_id
            items = [(m["channel_id"], m["message_id"]) for m in page]

            threading.Thread(target=send_many,
                             args=(target, items, chat_id if in_group else None),
                             daemon=True).start()

        # ---------- single movie ----------
        elif data.startswith("get|"):
            _, mid, cid = data.split("|")
            ans()

            if not check_access(chat_id, user_id, thread=thread):
                return

            if in_group:   # group → deep link to DM
                name = esc(q["from"].get("first_name", "User"))
                mention = f"<a href='tg://user?id={user_id}'>{name}</a>"
                send_message(
                    chat_id,
                    f"{mention}, tap the button below and the movie opens in your DM.\n"
                    "Neeche button dabao, movie DM me open hogi.",
                    {"inline_keyboard": [[btn("Get Movie",
                                              url=f"https://t.me/{BOT_USERNAME}?start=get_{mid}_{cid}",
                                              style=STYLE_CONTROL)]]},
                    thread=thread)
                return

            send_movie_to_user(chat_id, int(cid), int(mid))

        # ---------- "Did you mean" suggestion ----------
        elif data.startswith("s|"):
            ans()
            label = data[2:]
            reply_to = (msg.get("reply_to_message") or {}).get("message_id") if in_group else None
            if deliver_results(chat_id, label, (None, None), reply_to, thread, in_group):
                tg("deleteMessage", chat_id=chat_id, message_id=message_id)
            else:
                send_message(chat_id, "No files found for this name.\nIs naam se koi file nahi mili.",
                             reply_to=reply_to, thread=thread)

        # ---------- TMDB option picked: "yahi meri movie hai" ----------
        elif data.startswith("tm|"):
            ans()
            try:
                _, kind, tid = data.split("|")
                tid = int(tid)
            except Exception:
                return

            reply_to = (msg.get("reply_to_message") or {}).get("message_id") if in_group else None
            info = tmdb_detail(kind, tid)
            if not info:
                send_message(chat_id, "Couldn't get details from TMDB. Please try again shortly.\n"
                                  "TMDB se details nahi mil paayi.",
                             reply_to=reply_to, thread=thread)
                return

            delivered = False
            for name in title_variants(info["search_names"]):
                if deliver_results(chat_id, name, (None, None), reply_to, thread, in_group, tmdb=info):
                    delivered = True
                    break

            if not delivered:
                offer_request(chat_id, info, reply_to, thread, in_group)

            tg("deleteMessage", chat_id=chat_id, message_id=message_id)

        # ---------- Request button on a TMDB-confirmed title ----------
        elif data.startswith("rt|"):
            ans()
            try:
                _, kind, tid = data.split("|")
                tid = int(tid)
            except Exception:
                return

            reply_to = (msg.get("reply_to_message") or {}).get("message_id") if in_group else None
            info = tmdb_detail(kind, tid)
            if not info:
                send_message(chat_id, "Couldn't get details from TMDB. Please try again shortly.\n"
                                  "TMDB se details nahi mil paayi.",
                             reply_to=reply_to, thread=thread)
                return

            if submit_request(q["from"], chat, info["title"], reply_to=reply_to,
                              thread=thread, tmdb=info):
                tg("deleteMessage", chat_id=chat_id, message_id=message_id)

        # ---------- "Request This Movie" (name exactly as the user typed it) ----------
        elif data.startswith("rq|"):
            ans()
            reply_to = (msg.get("reply_to_message") or {}).get("message_id") if in_group else None
            if submit_request(q["from"], chat, data[3:], reply_to=reply_to, thread=thread):
                tg("deleteMessage", chat_id=chat_id, message_id=message_id)

        # ---------- buttons from the old version (before Phase 2) ----------
        elif data.startswith(("page|", "quality|", "getall|")):
            ans("This is an old result. Please type the movie name again.\nYe purana result hai.", alert=True)

        else:
            ans()

    except Exception as e:
        logger.error(f"Callback error ({data}): {e}")
        ans()


# =========================================================
# 🤖 AUTO-NOTIFY  (an upload that matches a request tells the requesters by itself)
# =========================================================
# 1. A file lands in a storage channel → insert_movie() saves it.
# 2. on_new_upload() checks the pending requests; every request the file belongs to
#    gets ready_at = now (updated again by each further matching file).
# 3. When nothing new has matched for AUTO_NOTIFY_QUIET seconds (so 480p / 720p / 1080p of the
#    same movie can all be uploaded first), sweep_ready_requests() notifies everybody
#    and deletes their rows.
# The sweep is triggered three ways, so a Render restart can never lose a notification:
# a timer after each match, any incoming update (at most once a minute), and GET /tick.

AUTO_NOTIFY_QUIET = 300          # seconds of silence after the last matching upload
PENDING_TTL = 30                 # seconds the pending-request list stays cached in RAM
YEAR_RE = re.compile(r'(?<!\d)(19\d{2}|20\d{2})(?!\d)')
ARTICLES = {"the", "a", "an"}
_PENDING = {"ts": 0.0, "keys": {}}
_SWEEP_TIMER = [None]
_SWEEP_LOCK = threading.Lock()
_LAST_SWEEP_CHECK = [0.0]


def run_bg(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


def _word_variants(title):
    """'Spider-Man: No Way Home' → [spiderman no way home] and [spider man no way home]."""
    out = []
    for v in (title, re.sub(r'[-–—:.]+', ' ', title)):
        w = clean_title(v).lower().split()
        if w and w not in out:
            out.append(w)
    return out


def _find_run(hay, needle):
    n = len(needle)
    for i in range(len(hay) - n + 1):
        if hay[i:i + n] == needle:
            return i
    return -1


def upload_matches_request(file_title, req_title, req_year=None):
    """Does this uploaded file belong to the requested title?
    Careful on purpose: when unsure it says False, and the admin's [Added] button still works."""
    f_words = clean_title(file_title or "").lower().split()
    if not f_words:
        return False
    try:
        ry = int(req_year) if req_year else None
    except (TypeError, ValueError):
        ry = None

    for words in _word_variants(req_title or ""):
        i = _find_run(f_words, words)
        if i < 0:
            continue
        # a one-word title must open the file name (optionally after The/A/An),
        # otherwise "Sisters" would match "Brothers And Sisters"
        if len(words) == 1 and not (i == 0 or (i == 1 and f_words[0] in ARTICLES)):
            continue
        rest = f_words[:i] + f_words[i + len(words):]
        years = [int(y) for y in YEAR_RE.findall(" ".join(rest))]
        near = bool(ry) and any(abs(y - ry) <= 1 for y in years)
        if len(words) == 1 and len(words[0]) <= 3 and not near:
            continue                    # "It", "Up": only with a confirming year
        if ry and years and not near:
            continue                    # another year → probably a remake or a sequel
        return True
    return False


def get_pending_requests():
    """{req_key: first row} of everything still waiting (cached for PENDING_TTL seconds)."""
    now = time.time()
    if now - _PENDING["ts"] < PENDING_TTL:
        return _PENDING["keys"]
    rows = sb_select(REQ_TABLE, {"select": "req_key,title,year", "order": "id.asc", "limit": 2000})
    if rows is None:
        return _PENDING["keys"]         # database hiccup → keep the last known list
    keys = {}
    for r in rows:
        keys.setdefault(r["req_key"], r)
    _PENDING["ts"], _PENDING["keys"] = now, keys
    return keys


def invalidate_pending():
    _PENDING["ts"] = 0.0


def on_new_upload(file_title):
    """A new file just entered the library → flag every request it satisfies."""
    try:
        hits = [k for k, r in get_pending_requests().items()
                if upload_matches_request(file_title, r.get("title"), r.get("year"))]
        if not hits:
            return
        stamp = datetime.now(timezone.utc).isoformat()
        for k in hits:
            sb_patch(REQ_TABLE, {"req_key": f"eq.{k}"}, {"ready_at": stamp})
        logger.info(f"Upload '{file_title}' matches request(s): {hits}")
        schedule_sweep()
    except Exception as e:
        logger.error(f"on_new_upload error: {e}")


def schedule_sweep(delay=None):
    """Re-arm the 'quiet period' timer (each matching upload pushes it back)."""
    delay = (AUTO_NOTIFY_QUIET + 5) if delay is None else delay
    old = _SWEEP_TIMER[0]
    if old:
        old.cancel()
    timer = threading.Timer(delay, sweep_ready_requests)
    timer.daemon = True
    timer.start()
    _SWEEP_TIMER[0] = timer


def sweep_ready_requests():
    """Notify every request whose matching uploads have been quiet for AUTO_NOTIFY_QUIET seconds."""
    if not _SWEEP_LOCK.acquire(blocking=False):
        return
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=AUTO_NOTIFY_QUIET)).isoformat()
        due = sb_select(REQ_TABLE, {"select": "req_key", "ready_at": f"lt.{cutoff}", "limit": 1000})
        for key in dict.fromkeys(r["req_key"] for r in (due or [])):
            if key in PROCESSING:
                continue
            rows = sb_select(REQ_TABLE, {"select": "*", "req_key": f"eq.{key}",
                                         "order": "id.asc", "limit": 1000})
            if not rows:
                continue
            PROCESSING.add(key)
            finish_request(rows, True, None, rows[0].get("admin_chat"), rows[0].get("admin_msg"), key)
    except Exception as e:
        logger.error(f"sweep error: {e}")
    finally:
        _SWEEP_LOCK.release()


def maybe_sweep():
    """Called on every incoming update; does real work at most once a minute."""
    now = time.time()
    if now - _LAST_SWEEP_CHECK[0] < 60:
        return
    _LAST_SWEEP_CHECK[0] = now
    run_bg(sweep_ready_requests)


# =========================================================
# 📢 CHANNEL POST (storage → DB)
# =========================================================

def handle_channel_post(msg):
    chat_id = msg["chat"]["id"]

    if chat_id not in STORAGE_CHANNELS:
        return

    caption = msg.get("caption") or msg.get("text") or ""

    file_id = None
    if "video" in msg:
        file_id = msg["video"]["file_id"]
    elif "document" in msg:
        file_id = msg["document"]["file_id"]
    elif "photo" in msg:
        file_id = msg["photo"][-1]["file_id"]

    if caption and file_id:
        title = insert_movie(caption.split("\n")[0], msg["message_id"], caption, chat_id, file_id)
        if title:
            CACHE.clear()                       # new file → stale search results must go
            run_bg(on_new_upload, title)


# =========================================================
# 📱 MINI APP  (a Telegram Web App served by this same Flask service)
# =========================================================
# GET  /app            the page itself
# POST /api/<name>     JSON API. Every call carries Telegram's signed `initData`; the server
#                      verifies the signature, so the user id can never be forged.

APP_PAGE = 20                     # files per page inside the app
INITDATA_MAX_AGE = 86400          # an app session is valid for a day
RATE_LIMITS = {                   # per user: (max calls, per seconds)
    "init": (20, 60), "search": (40, 60), "title": (30, 60),
    "send": (12, 60), "request": (6, 60), "requests": (20, 60),
}
_RATE = {}
_LATEST = {"ts": 0.0, "items": []}


def verify_init_data(init_data, max_age=INITDATA_MAX_AGE):
    """Check Telegram's HMAC signature on the app's initData. Returns the user dict or None."""
    try:
        if not isinstance(init_data, str) or not init_data or len(init_data) > 4096 or not BOT_TOKEN:
            return None
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        got = pairs.pop("hash", None)
        if not got:
            return None
        check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        want = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want, got):
            return None
        if time.time() - int(pairs.get("auth_date", "0")) > max_age:
            return None
        user = json.loads(pairs.get("user", "{}"))
        if not isinstance(user, dict) or isinstance(user.get("id"), bool) or not isinstance(user.get("id"), int):
            return None
        return user
    except Exception:
        return None


def rate_ok(uid, bucket):
    limit, window = RATE_LIMITS[bucket]
    now = time.time()
    hits = [t for t in _RATE.get((uid, bucket), []) if now - t < window]
    if len(hits) >= limit:
        _RATE[(uid, bucket)] = hits
        return False
    hits.append(now)
    _RATE[(uid, bucket)] = hits
    if len(_RATE) > 5000:
        for k in [k for k, v in _RATE.items() if not any(now - t < 120 for t in v)]:
            _RATE.pop(k, None)
    return True


def api_call(bucket):
    """JSON in / JSON out, Telegram-verified user, per-user rate limit, errors never leak details."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper():
            body = request.get_json(silent=True)
            if not isinstance(body, dict):
                return jsonify(error="bad_request"), 400
            user = verify_init_data(body.get("initData"))
            if not user:
                return jsonify(error="unauthorized"), 401
            if not rate_ok(user["id"], bucket):
                return jsonify(error="rate_limited"), 429
            try:
                out = fn(user, body)
            except Exception:
                logger.exception(f"api {bucket} error")
                return jsonify(error="server_error"), 500
            if isinstance(out, tuple):
                return jsonify(out[0]), out[1]
            return jsonify(out)
        return wrapper
    return deco


def _int(v, lo, hi, default=None):
    if isinstance(v, bool) or not isinstance(v, int):
        return default
    return v if lo <= v <= hi else default


def _str(v, n=80):
    return re.sub(r'\s+', ' ', v).strip()[:n] if isinstance(v, str) else ""


def app_item(m):
    raw = _text(m)
    size, title = movie_parts(m)
    return {"name": title[:90], "size": size, "quality": extract_quality(raw)[:3],
            "langs": extract_languages(raw)[:3], "mid": m.get("message_id"), "cid": m.get("channel_id")}


def app_search_payload(query, quality, lang, sort, offset):
    results = get_all_results(query)
    filtered = sort_results(apply_filters(results, quality, lang), sort, query)
    return {"query": query, "total": len(filtered), "offset": offset,
            "items": [app_item(m) for m in filtered[offset: offset + APP_PAGE]],
            "qualities": get_available_qualities(results), "langs": get_available_langs(results),
            "quality": quality, "lang": lang, "sort": sort}


def tmdb_card(info, kind="m"):
    if not info:
        return None
    return {"title": info.get("title") or "", "year": info.get("year") or "", "rating": info.get("rating") or 0,
            "overview": (info.get("overview") or "")[:300], "poster": info.get("poster"),
            "kind": info.get("kind", kind), "id": info.get("id")}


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
        return _LATEST["items"]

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
        if len(out) >= n:
            break

    if out:
        _LATEST["ts"], _LATEST["items"] = now, out
    return out


@app.route("/app")
def mini_app():
    nonce = secrets.token_urlsafe(16)
    resp = Response(MINI_APP_HTML.replace("__NONCE__", nonce), mimetype="text/html")
    resp.headers["Content-Security-Policy"] = (
        f"default-src 'none'; script-src 'nonce-{nonce}' https://telegram.org; "
        "style-src 'unsafe-inline'; img-src https://image.tmdb.org data:; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@app.route("/api/init", methods=["POST"])
@api_call("init")
def api_init(user, body):
    not_joined = get_not_joined_chats(user["id"])
    return {"name": (user.get("first_name") or "")[:30], "joined": not not_joined,
            "join": join_links(not_joined) if not_joined else [],
            "latest": get_latest_titles(), "bot": BOT_USERNAME,
            "can_dm": bool(user.get("allows_write_to_pm"))}


@app.route("/api/search", methods=["POST"])
@api_call("search")
def api_search(user, body):
    q_raw = _str(body.get("q"), 80)
    if len(clean_title(q_raw)) < 2:
        return {"error": "empty"}, 400

    q_text, pq, pl = parse_query(q_raw)
    quality = body.get("quality") if body.get("quality") in QUALITY_ORDER else pq
    lang = body.get("lang") if body.get("lang") in LANGS else pl
    sort = body.get("sort") if body.get("sort") in SORTS else "b"
    offset = _int(body.get("offset"), 0, 5000, 0)
    query = safe_query(q_text)
    if not query:
        return {"error": "empty"}, 400

    out = app_search_payload(query, quality, lang, sort, offset)
    if not out["total"] and (quality or lang) and offset == 0:      # filters too strict → drop them
        out = app_search_payload(query, None, None, "b", 0)
        out["note"] = "filters_dropped"

    if offset == 0:
        if out["items"]:
            out["tmdb"] = tmdb_card(get_tmdb_data(q_text))
        else:
            sug = suggest_titles(q_text, strict=False, limit=3)
            have = {clean_title(s).lower() for s in sug}
            out["suggest"] = sug
            out["options"] = [c for c in tmdb_candidates(q_text, n=TMDB_OPTIONS)
                              if clean_title(c["title"]).lower() not in have]
    return out


@app.route("/api/title", methods=["POST"])
@api_call("title")
def api_title(user, body):
    kind = body.get("kind")
    tid = _int(body.get("id"), 1, 10 ** 12)
    if kind not in ("m", "t") or tid is None:
        return {"error": "bad_request"}, 400

    info = tmdb_detail(kind, tid)
    if not info:
        return {"error": "tmdb"}, 502
    card = tmdb_card(info)

    for name in title_variants(info["search_names"]):
        payload = app_search_payload(name, None, None, "b", 0)
        if payload["total"]:
            payload.update(info=card, in_library=True)
            return payload

    mine = sb_select(REQ_TABLE, {"select": "id", "req_key": f"eq.{request_key(info, info['title'])}",
                                 "user_id": f"eq.{user['id']}", "limit": 1})
    return {"info": card, "in_library": False, "requested": bool(mine)}


@app.route("/api/send", methods=["POST"])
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


@app.route("/api/request", methods=["POST"])
@api_call("request")
def api_request(user, body):
    tmdb = None
    kind, tid = body.get("kind"), _int(body.get("id"), 1, 10 ** 12)
    if kind in ("m", "t") and tid is not None:
        tmdb = tmdb_detail(kind, tid)
        if not tmdb:
            return {"error": "tmdb"}, 502

    status, info = request_core(user, user["id"], "Mini App", _str(body.get("name"), 80), tmdb)
    return {"status": status, "name": info.get("name"), "count": info.get("count"), "probe": info.get("probe")}


@app.route("/api/requests", methods=["POST"])
@api_call("requests")
def api_requests(user, body):
    rows = sb_select(REQ_TABLE, {"select": "title,year,kind,ready_at", "user_id": f"eq.{user['id']}",
                                 "order": "id.desc", "limit": 50})
    if rows is None:
        return {"error": "db"}, 503
    return {"items": [{"title": r.get("title"), "year": r.get("year"), "kind": r.get("kind"),
                       "status": "ready" if r.get("ready_at") else "waiting"} for r in rows]}


MINI_APP_HTML = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover">
<meta name="color-scheme" content="dark">
<title>Metflix</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style nonce="__NONCE__">
:root{--bg:#0a0e17;--bg2:#10172a;--card:#151d32;--line:#232e4a;--text:#e9edf7;--muted:#8b96b0;
--gold:#f6b93b;--gold2:#ffd36b;--blue:#4f8cff;--green:#2ecc71;--red:#ff5d6c;--r:14px}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;background:var(--bg);color:var(--text);
font:15px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
body{padding-bottom:calc(72px + env(safe-area-inset-bottom))}
button{font:inherit;color:inherit;border:0;background:none;cursor:pointer}
.top{position:sticky;top:0;z-index:5;background:linear-gradient(var(--bg) 82%,rgba(10,14,23,0));
padding:calc(10px + env(safe-area-inset-top)) 14px 10px}
.brand{display:flex;align-items:center;gap:8px;margin-bottom:10px;font-weight:800;letter-spacing:2px;font-size:17px;color:var(--gold)}
.brand i{font-style:normal;font-size:11px;letter-spacing:.5px;color:var(--muted);font-weight:500;margin-left:auto}
.search{display:flex;align-items:center;gap:8px;background:var(--card);border:1px solid var(--line);
border-radius:var(--r);padding:0 12px}
.search:focus-within{border-color:var(--gold)}
.search input{flex:1;min-width:0;background:none;border:0;outline:0;color:var(--text);font-size:16px;padding:13px 0}
.search input::placeholder{color:var(--muted)}
.search input::-webkit-search-cancel-button,.search input::-webkit-search-decoration{-webkit-appearance:none;appearance:none}
.search button{color:var(--muted);font-size:20px;line-height:1;padding:4px}
#view{padding:4px 14px 14px;min-height:60vh}
.sec{margin:16px 2px 8px;color:var(--muted);font-size:12px;letter-spacing:1px;text-transform:uppercase}
.chips{display:flex;gap:8px;overflow-x:auto;padding:2px 0 6px;scrollbar-width:none}
.chips::-webkit-scrollbar{display:none}
.chip{flex:none;padding:7px 13px;border-radius:99px;background:var(--card);border:1px solid var(--line);color:var(--text);font-size:13px}
.chip.on{background:var(--gold);border-color:var(--gold);color:#201600;font-weight:700}
.chip.sort{border-style:dashed;color:var(--gold2)}
.card{display:flex;gap:12px;background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:10px;margin:6px 0 12px}
.card img,.card .noimg{width:72px;height:104px;border-radius:10px;object-fit:cover;background:var(--bg2);flex:none}
.card.big img,.card.big .noimg{width:96px;height:140px}
.card h2{margin:2px 0 4px;font-size:17px;line-height:1.25}
.card .meta{color:var(--muted);font-size:13px}
.card .meta b{color:var(--gold2)}
.card p{margin:8px 0 0;color:#c4ccdf;font-size:13px;display:-webkit-box;-webkit-line-clamp:5;-webkit-box-orient:vertical;overflow:hidden}
.count{color:var(--muted);font-size:13px;margin:4px 2px 8px}
.file{display:flex;align-items:center;gap:10px;background:var(--card);border:1px solid var(--line);
border-radius:var(--r);padding:10px;margin-bottom:8px}
.file:active{background:var(--bg2)}
.badge{flex:none;min-width:62px;text-align:center;padding:8px 6px;border-radius:10px;background:var(--bg2);
border:1px solid var(--line);color:var(--gold2);font-weight:700;font-size:12px}
.info{flex:1;min-width:0}
.name{font-size:14px;overflow:hidden;text-overflow:ellipsis;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
.tags{display:flex;gap:5px;flex-wrap:wrap;margin-top:5px}
.tag{font-size:11px;padding:2px 7px;border-radius:6px;background:var(--bg2);color:var(--muted);border:1px solid var(--line)}
.send{flex:none;padding:9px 14px;border-radius:10px;background:var(--gold);color:#201600;font-weight:700;font-size:13px}
.send:disabled{opacity:.7}
.send.ok{background:var(--green);color:#04210f}
.btn{display:block;width:100%;padding:14px;border-radius:var(--r);background:var(--gold);color:#201600;font-weight:800;font-size:15px;text-align:center;margin:10px 0}
.btn.ghost{background:none;border:1px solid var(--line);color:var(--text);font-weight:600}
.btn:disabled{opacity:.6}
.opt{display:flex;align-items:center;gap:10px;width:100%;text-align:left;background:var(--card);border:1px solid var(--line);
border-radius:var(--r);padding:12px;margin-bottom:8px}
.opt span{flex:1}
.opt small{color:var(--muted)}
.empty{text-align:center;padding:26px 8px;color:var(--muted)}
.empty .big{font-size:20px;color:var(--text);font-weight:700;margin-bottom:6px}
.empty p{margin:6px 0 14px}
.lat{display:flex;align-items:center;gap:10px;width:100%;text-align:left;padding:12px 4px;border-bottom:1px solid var(--line)}
.lat span{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lat b{color:var(--gold);font-size:18px}
.banner{background:#2b2108;border:1px solid #5c4710;color:var(--gold2);padding:12px;border-radius:var(--r);margin:6px 0 12px;font-size:13px}
.banner button{margin-top:8px;color:#201600;background:var(--gold);padding:8px 14px;border-radius:10px;font-weight:700}
.pill{font-size:11px;padding:3px 9px;border-radius:99px;font-weight:700}
.pill.wait{background:#202a47;color:var(--blue)}
.pill.ready{background:#10331f;color:var(--green)}
.req{display:flex;align-items:center;gap:10px;background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:12px;margin-bottom:8px}
.req div{flex:1;min-width:0}
.req small{display:block;color:var(--muted);margin-top:2px}
.sk{height:64px;border-radius:var(--r);margin-bottom:8px;background:linear-gradient(90deg,var(--card) 25%,var(--bg2) 50%,var(--card) 75%);
background-size:200% 100%;animation:sh 1.2s infinite}
@keyframes sh{to{background-position:-200% 0}}
.nav{position:fixed;left:0;right:0;bottom:0;z-index:6;display:flex;background:rgba(16,23,42,.97);border-top:1px solid var(--line);
padding:6px 10px calc(6px + env(safe-area-inset-bottom))}
.nav button{flex:1;padding:8px;color:var(--muted);font-size:12px;border-radius:10px}
.nav button b{display:block;font-size:19px;line-height:1.2}
.nav button.on{color:var(--gold)}
#toast{position:fixed;left:50%;bottom:calc(86px + env(safe-area-inset-bottom));transform:translateX(-50%);z-index:20;
max-width:90%;background:#1d2742;border:1px solid var(--line);padding:10px 16px;border-radius:12px;font-size:14px;
opacity:0;pointer-events:none;transition:opacity .2s;text-align:center}
#toast.show{opacity:1}
.shade{position:fixed;inset:0;z-index:30;background:rgba(0,0,0,.6);display:flex;align-items:flex-end}
.sheet{width:100%;background:var(--bg2);border-radius:20px 20px 0 0;padding:18px 16px calc(18px + env(safe-area-inset-bottom));border-top:1px solid var(--line)}
.sheet h3{margin:0 0 6px;font-size:18px}
.sheet p{margin:0 0 10px;color:var(--muted)}
</style>
</head>
<body>
<div class="top">
  <div class="brand">METFLIX <i id="hello"></i></div>
  <div class="search"><span aria-hidden="true">🔍</span>
    <input id="q" type="search" inputmode="search" enterkeyhint="search" placeholder="Search movies &amp; series" autocomplete="off" autocapitalize="off" maxlength="80">
    <button id="clr" aria-label="Clear" hidden>×</button>
  </div>
</div>
<div id="view"></div>
<div class="nav">
  <button id="t-home" class="on"><b>🏠</b>Home</button>
  <button id="t-reqs"><b>📩</b>My Requests</button>
</div>
<div id="toast"></div>
<script nonce="__NONCE__">
(function () {
  "use strict";
  var tg = window.Telegram && window.Telegram.WebApp;
  var INIT = (tg && tg.initData) || "";
  var $ = function (id) { return document.getElementById(id); };
  var SORTS = ["b", "l", "s", "q"];
  var SORT_NAME = { b: "Best match", l: "Biggest", s: "Smallest", q: "Best quality" };
  var S = { view: "home", seq: 0, base: "", joined: true, join: [], latest: [], bot: "", canDM: true,
            res: null, title: null, reqs: null, quality: null, lang: null, sort: "b" };

  /* ---------- tiny helpers (all text is added as text nodes, never parsed as HTML) ---------- */
  function h(tag, props) {
    var el = document.createElement(tag);
    var p = props || {};
    Object.keys(p).forEach(function (k) {
      var v = p[k];
      if (v == null || v === false) return;
      if (k === "class") el.className = v;
      else if (k.indexOf("on") === 0) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v);
    });
    for (var i = 2; i < arguments.length; i++) add(el, arguments[i]);
    return el;
  }
  function add(el, kid) {
    if (kid == null || kid === false) return;
    if (Array.isArray(kid)) { kid.forEach(function (k) { add(el, k); }); return; }
    el.appendChild(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  function safeUrl(u) { return /^https:\/\/(t\.me|image\.tmdb\.org)\//.test(u || "") ? u : ""; }
  function openLink(u) {
    u = safeUrl(u); if (!u) return;
    if (tg && /^https:\/\/t\.me\//.test(u) && tg.openTelegramLink) tg.openTelegramLink(u);
    else window.open(u, "_blank", "noopener");
  }
  var toastTimer = null;
  function toast(msg) {
    var t = $("toast"); t.textContent = msg; t.classList.add("show");
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { t.classList.remove("show"); }, 2600);
  }
  function buzz(kind) {
    try { if (kind === "ok") tg.HapticFeedback.notificationOccurred("success"); else tg.HapticFeedback.impactOccurred("light"); } catch (e) {}
  }
  function api(path, body) {
    var payload = Object.assign({}, body || {}, { initData: INIT });
    return fetch("/api/" + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (data) {
          if (!res.ok) { var e = new Error(data.error || "error"); e.code = res.status; throw e; }
          return data;
        });
      });
  }
  function fail(e) {
    if (e && !e.code) console.error(e);
    toast(e && e.code === 401 ? "Session expired. Close and reopen the app."
        : e && e.code === 429 ? "Slow down a little… thoda ruko."
        : "Something went wrong. Please try again.");
  }
  function skeleton(n) { var d = h("div"); for (var i = 0; i < n; i++) d.appendChild(h("div", { class: "sk" })); return d; }
  function sheet(title, text, actions) {
    var shade = h("div", { class: "shade", onclick: function (ev) { if (ev.target === shade) shade.remove(); } },
      h("div", { class: "sheet" }, h("h3", null, title), h("p", null, text), actions));
    document.body.appendChild(shade);
    return shade;
  }

  /* ---------- views ---------- */
  function setView(v) {
    S.view = v;
    $("t-home").classList.toggle("on", v !== "requests");
    $("t-reqs").classList.toggle("on", v === "requests");
    try { if (v === "results" || v === "title") tg.BackButton.show(); else tg.BackButton.hide(); } catch (e) {}
    render();
    window.scrollTo(0, 0);
  }
  function render() {
    var view = $("view"); view.replaceChildren();
    if (S.view === "home") view.appendChild(renderHome());
    else if (S.view === "results") view.appendChild(renderResults());
    else if (S.view === "title") view.appendChild(renderTitle());
    else view.appendChild(renderRequests());
  }
  function keepScroll(fn) { var y = window.scrollY; fn(); window.scrollTo(0, y); }

  function joinBanner() {
    if (S.joined) return null;
    return h("div", { class: "banner" }, "Join our channel to download files. Files download karne ke liye channel join karo.",
      h("div", null, h("button", { onclick: showJoin }, "Join now")));
  }
  function showJoin() {
    var shade;
    var acts = h("div", null,
      (S.join || []).map(function (j) { return h("button", { class: "btn", onclick: function () { openLink(j.url); } }, "Join " + j.title); }),
      h("button", { class: "btn ghost", onclick: function () { refreshInit().then(function () { shade.remove(); render(); }); } }, "I've joined ✓"));
    shade = sheet("Join to continue", "Join the channel(s), then tap “I've joined”. Join karke wapas aao.", acts);
  }
  function showStart(why) {
    var shade;
    var text = why === "notify"
      ? "To tell you when it's added, the bot must be able to message you. Open the bot and press Start. Bot kholke Start dabao."
      : "I couldn't message you. Open the bot and press Start, then try again. Bot kholke Start dabao.";
    shade = sheet("Open the bot first", text, h("div", null,
      h("button", { class: "btn", onclick: function () { openLink("https://t.me/" + S.bot + "?start=1"); } }, "Open bot"),
      h("button", { class: "btn ghost", onclick: function () { shade.remove(); } }, "Close")));
  }

  function renderHome() {
    var box = h("div", null, joinBanner());
    box.appendChild(h("div", { class: "sec" }, "Latest uploads"));
    if (!S.latest.length) { box.appendChild(h("div", { class: "empty" }, "Type a movie or series name above. Upar naam likho.")); return box; }
    S.latest.forEach(function (t) {
      box.appendChild(h("button", { class: "lat", onclick: function () { searchFor(t); } }, h("span", null, t), h("b", null, "›")));
    });
    return box;
  }

  function tmdbCard(info, big) {
    if (!info) return null;
    var poster = safeUrl(info.poster);
    var rating = Number(info.rating);
    return h("div", { class: "card" + (big ? " big" : "") },
      poster ? h("img", { src: poster, alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : h("div", { class: "noimg" }),
      h("div", null,
        h("h2", null, info.title + (info.year ? " (" + info.year + ")" : "")),
        h("div", { class: "meta" }, rating > 0 ? h("b", null, "★ " + rating.toFixed(1)) : null,
          rating > 0 ? " · " : null, info.kind === "t" ? "Series" : "Movie"),
        big && info.overview ? h("p", null, info.overview) : null));
  }

  function searchFor(q, keep) {
    q = (q || "").trim(); if (q.length < 2) return;
    var my = ++S.seq;
    $("q").value = q; $("clr").hidden = false;
    if (!keep) { S.quality = null; S.lang = null; S.sort = "b"; }
    S.res = null; S.base = q; setView("results");
    api("search", { q: q, quality: S.quality, lang: S.lang, sort: S.sort, offset: 0 }).then(function (r) {
      if (my !== S.seq) return;
      S.res = r; S.base = r.query || q; S.quality = r.quality; S.lang = r.lang; S.sort = r.sort; render();
    }).catch(function (e) { if (my === S.seq) { S.res = { error: true }; render(); } fail(e); });
  }
  function loadMore(btn) {
    btn.disabled = true;
    api("search", { q: S.base, quality: S.quality, lang: S.lang, sort: S.sort, offset: S.res.items.length }).then(function (r) {
      S.res.items = S.res.items.concat(r.items); S.res.total = r.total; keepScroll(render);
    }).catch(function (e) { btn.disabled = false; fail(e); });
  }

  function chipRow(label, all, current, onPick) {
    if (!all || all.length < 2) return null;
    return h("div", { class: "chips" },
      h("button", { class: "chip" + (current ? "" : " on"), onclick: function () { onPick(null); } }, "All " + label),
      all.map(function (x) { return h("button", { class: "chip" + (current === x ? " on" : ""), onclick: function () { onPick(current === x ? null : x); } }, x); }));
  }
  function fileRow(it) {
    var btn = h("button", { class: "send" }, "Send");
    var row = h("div", { class: "file", onclick: function () { sendFile(it, btn); } },
      h("div", { class: "badge" }, it.size || "—"),
      h("div", { class: "info" }, h("div", { class: "name" }, it.name),
        h("div", { class: "tags" }, (it.quality || []).concat(it.langs || []).map(function (t) { return h("span", { class: "tag" }, t); }))),
      btn);
    return row;
  }
  function sendFile(it, btn) {
    if (btn.disabled || btn.classList.contains("ok")) return;
    var old = btn.textContent; btn.disabled = true; btn.textContent = "…";
    function reset() { btn.disabled = false; btn.textContent = old; }
    api("send", { mid: it.mid, cid: it.cid }).then(function (r) {
      if (r.status === "sent") { btn.disabled = false; btn.textContent = "Sent ✓"; btn.classList.add("ok"); buzz("ok"); toast("Sent to your Telegram chat ✅ · Chat me bhej diya"); }
      else if (r.status === "join") { reset(); S.join = r.join || []; S.joined = false; showJoin(); }
      else if (r.status === "failed") { reset(); showStart(); }
      else { reset(); toast("This file is no longer available."); }
    }).catch(function (e) { reset(); fail(e); });
  }

  function renderResults() {
    var r = S.res, box = h("div");
    if (!r) { box.appendChild(skeleton(5)); return box; }
    if (r.error) { box.appendChild(h("div", { class: "empty" }, h("div", { class: "big" }, "Couldn't load"), "Please try again.")); return box; }
    add(box, joinBanner());
    add(box, tmdbCard(r.tmdb));
    if (!r.items.length) { box.appendChild(notFound(r)); return box; }
    add(box, chipRow("Quality", r.qualities, S.quality, function (v) { S.quality = v; searchFor(S.base, true); }));
    add(box, chipRow("Languages", r.langs, S.lang, function (v) { S.lang = v; searchFor(S.base, true); }));
    box.appendChild(h("div", { class: "chips" }, h("button", { class: "chip sort", onclick: function () {
      S.sort = SORTS[(SORTS.indexOf(S.sort) + 1) % SORTS.length]; searchFor(S.base, true); } }, "Sort: " + SORT_NAME[S.sort])));
    box.appendChild(h("div", { class: "count" }, r.total + " file" + (r.total === 1 ? "" : "s") + (r.note ? " · filters removed" : "")));
    r.items.forEach(function (it) { box.appendChild(fileRow(it)); });
    if (r.items.length < r.total) { var m = h("button", { class: "btn ghost" }, "Load more"); m.addEventListener("click", function () { loadMore(m); }); box.appendChild(m); }
    return box;
  }

  function notFound(r) {
    var box = h("div", null, h("div", { class: "empty" }, h("div", { class: "big" }, "Not in the library yet"),
      h("p", null, "Check the spelling, pick the right title below, or request it. Library me nahi mili.")));
    if ((r.suggest || []).length) {
      box.appendChild(h("div", { class: "sec" }, "Did you mean"));
      box.appendChild(h("div", { class: "chips" }, r.suggest.map(function (s) { return h("button", { class: "chip", onclick: function () { searchFor(s); } }, s); })));
    }
    if ((r.options || []).length) {
      box.appendChild(h("div", { class: "sec" }, "Is it one of these?"));
      r.options.forEach(function (o) {
        box.appendChild(h("button", { class: "opt", onclick: function () { openTitle(o.kind, o.id); } },
          h("span", null, o.title, o.year ? " (" + o.year + ")" : ""), h("small", null, o.kind === "t" ? "Series" : "Movie"), h("b", null, "›")));
      });
    }
    box.appendChild(h("button", { class: "btn ghost", onclick: function () { doRequest({ name: S.base }, null); } }, "Not listed? Request “" + S.base + "”"));
    return box;
  }

  function openTitle(kind, id) {
    var my = ++S.seq; S.res = null; S.title = null; setView("results");
    api("title", { kind: kind, id: id }).then(function (r) {
      if (my !== S.seq) return;
      if (r.in_library) { S.base = r.query; S.quality = null; S.lang = null; S.sort = "b"; S.res = r; S.res.tmdb = r.info; setView("results"); }
      else { S.title = r; setView("title"); }
    }).catch(function (e) { if (my === S.seq) { S.res = { error: true }; render(); } fail(e); });
  }
  function renderTitle() {
    var t = S.title, box = h("div");
    if (!t) return box;
    add(box, tmdbCard(t.info, true));
    if (t.requested) {
      box.appendChild(h("div", { class: "banner" }, "You've requested this ✓ We'll message you here when it's added. Add hote hi bata denge."));
    } else {
      var b = h("button", { class: "btn" }, "Request this " + (t.info.kind === "t" ? "series" : "movie"));
      b.addEventListener("click", function () { doRequest({ kind: t.info.kind, id: t.info.id }, b); });
      box.appendChild(b);
      box.appendChild(h("p", { class: "count" }, "Not in our library yet. Library me abhi nahi hai."));
    }
    return box;
  }

  function doRequest(payload, btn) {
    var go = function () {
      if (btn) btn.disabled = true;
      api("request", payload).then(function (r) {
        if (btn) btn.disabled = false;
        var st = r.status;
        if (st === "ok") {
          buzz("ok"); S.reqs = null;
          toast(r.count > 1 ? "Requested ✅ " + (r.count - 1) + " more waiting too" : "Requested ✅ We'll tell you when it's added");
          if (S.view === "title" && S.title) { S.title.requested = true; render(); }
          else { setView("requests"); loadRequests(); }
        } else if (st === "available") { toast("Already available! Opening… "); searchFor(r.probe || payload.name || ""); }
        else if (st === "already") { toast("You've already requested this. Pehle hi request ho chuki hai."); if (S.title) { S.title.requested = true; render(); } }
        else if (st === "limit") toast("Daily limit reached. Kal dobara try karo.");
        else if (st === "bad_name") toast("Please type a longer name.");
        else toast("Couldn't save your request. Please try again shortly.");
      }).catch(function (e) { if (btn) btn.disabled = false; fail(e); });
    };
    if (S.canDM) return go();
    var ask = tg && tg.requestWriteAccess;
    if (!ask) { showStart("notify"); return; }
    try { tg.requestWriteAccess(function (ok) { if (ok) { S.canDM = true; go(); } else showStart("notify"); }); }
    catch (e) { showStart("notify"); }
  }

  function renderRequests() {
    var box = h("div", null, h("div", { class: "sec" }, "My requests"));
    if (S.reqs === null) { box.appendChild(skeleton(3)); return box; }
    if (!S.reqs.length) {
      box.appendChild(h("div", { class: "empty" }, h("div", { class: "big" }, "No requests"),
        h("p", null, "Search a title that isn't in the library and request it. Jo movie nahi mili, uski request karo.")));
      return box;
    }
    S.reqs.forEach(function (r) {
      box.appendChild(h("div", { class: "req" }, h("div", null, r.title + (r.year ? " (" + r.year + ")" : ""),
        h("small", null, r.kind === "t" ? "Series" : r.kind === "m" ? "Movie" : "Typed name")),
        h("span", { class: "pill " + (r.status === "ready" ? "ready" : "wait") }, r.status === "ready" ? "Being added" : "Waiting")));
    });
    return box;
  }
  function loadRequests() {
    S.reqs = null; render();
    api("requests", {}).then(function (r) { S.reqs = r.items || []; if (S.view === "requests") render(); })
      .catch(function (e) { S.reqs = []; if (S.view === "requests") render(); fail(e); });
  }

  function refreshInit() {
    return api("init", {}).then(function (r) {
      S.joined = r.joined; S.join = r.join || []; S.latest = r.latest || []; S.bot = r.bot || ""; S.canDM = !!r.can_dm;
      $("hello").textContent = r.name ? "Hi, " + r.name : "";
    }).catch(fail);
  }

  /* ---------- start ---------- */
  function boot() {
    if (!INIT) {
      $("view").appendChild(h("div", { class: "empty" }, h("div", { class: "big" }, "Open inside Telegram"),
        h("p", null, "This app works from the Metflix bot in Telegram. Telegram ke andar se kholo.")));
      return;
    }
    try { tg.ready(); tg.expand(); tg.setHeaderColor("#0a0e17"); tg.setBackgroundColor("#0a0e17"); tg.BackButton.onClick(function () { S.seq++; setView("home"); }); } catch (e) {}
    var input = $("q"), timer = null;
    input.addEventListener("input", function () {
      $("clr").hidden = !input.value; clearTimeout(timer);
      timer = setTimeout(function () { searchFor(input.value); }, 450);
    });
    input.addEventListener("keydown", function (ev) { if (ev.key === "Enter") { clearTimeout(timer); input.blur(); searchFor(input.value); } });
    $("clr").addEventListener("click", function () { input.value = ""; $("clr").hidden = true; S.seq++; setView("home"); });
    $("t-home").addEventListener("click", function () { S.seq++; setView("home"); });
    $("t-reqs").addEventListener("click", function () { S.seq++; setView("requests"); loadRequests(); });
    render();
    refreshInit().then(function () { if (S.view === "home") render(); });
  }
  boot();
})();
</script>
</body>
</html>
'''


# =========================================================
# 🌐 WEBHOOK
# =========================================================

@app.route("/webhook", methods=["POST"])
def webhook():
    update = request.get_json(silent=True) or {}

    try:
        maybe_sweep()
        if "message" in update:
            handle_message(update["message"])
        elif "callback_query" in update:
            handle_callback(update["callback_query"])
        elif "channel_post" in update:
            handle_channel_post(update["channel_post"])
    except Exception:
        # always return 200 so Telegram doesn't retry the same update forever
        logger.exception("Webhook error")

    return {"ok": True}


# ---------------- HEALTH CHECK ----------------
@app.route("/")
def home():
    return "BOT RUNNING"


# Optional: point a free cron job (e.g. cron-job.org, every 5 min) at /tick so pending
# notifications are also sent when the bot has had no other traffic.
@app.route("/tick")
def tick():
    run_bg(sweep_ready_requests)
    return "ok"


# ---------------- START APP ----------------
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
