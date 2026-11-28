"""
Metflix Bot  —  PHASE 1
-----------------------
✔ Colourful inline buttons (Bot API 9.4 `style`: primary / success / danger)
✔ Clean premium layout, size + quality labels on file buttons
✔ answerCallbackQuery everywhere (no more stuck loading spinner)
✔ Dead code removed, bugs fixed (see notes in the delivery message)

Env vars: BOT_TOKEN, BOT_USERNAME, SITE_URL, STORAGE_CHANNELS,
          FORCE_CHANNEL_IDS, FORCE_GROUP_IDS, FORCE_CHANNEL_USERNAME,
          FORCE_GROUP_USERNAME, SUPABASE_URL, SUPABASE_KEY, TMDB_API_KEY
"""

import os
import re
import json
import time
import html
import logging
import threading
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

import requests
from flask import Flask, request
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
LIMIT = 9            # files per page
FETCH_CAP = 300      # max rows fetched per table per search
CACHE_TTL = 600      # seconds
CACHE_MAX = 200      # max cached searches (Render free = small RAM)

# 🎨 Button colours — change a colour here and it updates everywhere.
# Valid values: "primary" (blue), "success" (green), "danger" (red), None (default)
STYLE_FILE = "primary"      # movie / file buttons
STYLE_CONTROL = "success"   # Send All, quality chips, Verify
STYLE_ACTIVE = "primary"    # currently selected quality chip
STYLE_NAV = "danger"        # First / Prev / Next / Last / Close
STYLE_PAGE = "success"      # current page number

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("bot")

app = Flask(__name__)

CACHE = {}          # query -> (timestamp, [results])
CHAT_INFO = {}      # chat_id -> {"title":..., "username":...}
INSERTED_IDS = set()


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


def send_message(chat_id, text, buttons=None):
    data = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if buttons and buttons.get("inline_keyboard"):
        data["reply_markup"] = json.dumps(buttons)
    res = tg("sendMessage", **data)
    return res["result"]["message_id"] if res.get("ok") else None


def send_photo(chat_id, photo, caption, buttons=None):
    data = {"chat_id": chat_id, "photo": photo, "caption": caption, "parse_mode": "HTML"}
    if buttons and buttons.get("inline_keyboard"):
        data["reply_markup"] = json.dumps(buttons)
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


def autodelete_in_groups(chat_id, msg_id):
    if msg_id and str(chat_id).startswith("-100"):
        delete_message_later(chat_id, msg_id, 180)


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


def safe_query(text, max_bytes=44):
    """
    Normalise the user's query so it can safely travel inside callback_data
    (Telegram limit = 64 bytes). Removes '|' (our separator) and trims length.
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
    "Movies & series unlock karne ke liye neeche diye channel join karo, "
    "phir <b>Verify</b> dabao.\n\n"
    "Join karte hi unlimited movies aapke liye open ho jaayengi."
)


def check_access(chat_id, user_id):
    """True if the user joined everything. Otherwise shows the locked screen."""
    not_joined = get_not_joined_chats(user_id)
    if not not_joined:
        return True
    send_message(chat_id, LOCKED_TEXT, join_buttons(user_id, not_joined))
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


def result_caption(tmdb, total):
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

    caption += f"\n\n<b>{total}</b> files found. Select your file:"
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

    _cache_put(query, unique)
    return unique


def search_movies(query, offset=0, limit=LIMIT):
    try:
        data = get_all_results(query)
        return data[offset: offset + limit], len(data)
    except Exception as e:
        logger.error(f"Search Error: {e}")
        return [], 0


def fuzzy(query):
    try:
        clean_query = clean_title(query).lower()
        if len(clean_query) <= 3:
            return []

        tables = get_search_tables(clean_query)

        def one(table):
            try:
                r = requests.get(f"{SUPABASE_URL}/rest/v1/{table}", headers=HEADERS,
                                 params={"select": "title", "title": f"ilike.%{clean_query}%",
                                         "limit": 5}, timeout=5).json()
                return [i["title"] for i in r if "title" in i] if isinstance(r, list) else []
            except Exception:
                return []

        suggestions = []
        with ThreadPoolExecutor(max_workers=len(ALL_TABLES)) as executor:
            for titles in executor.map(one, tables):
                suggestions.extend(titles)

        return list(dict.fromkeys(suggestions))[:10]

    except Exception as e:
        logger.error(f"Fuzzy Error: {e}")
        return []


# =========================================================
# 🎞 QUALITY / SIZE / FILTERS
# =========================================================

QUALITY_ORDER = ["480P", "720P", "1080P", "2160P", "4K", "HEVC", "10BIT"]
QUALITY_RE = re.compile(r'(?<![a-z0-9])(480p|720p|1080p|2160p|4k|hevc|10bit)(?![a-z0-9])', re.I)
SIZE_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(GB|MB)', re.I)


def extract_quality(text):
    found = [m.upper() for m in QUALITY_RE.findall(text or "")]
    return list(dict.fromkeys(found))


def extract_size(text):
    m = SIZE_RE.search(text or "")
    return f"{m.group(1)} {m.group(2).upper()}" if m else ""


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
    for movie in results:
        found.update(extract_quality(movie.get("caption") or movie.get("title") or ""))
    return [q for q in QUALITY_ORDER if q in found]


def filter_results_by_quality(results, selected_quality):
    if not selected_quality or selected_quality.lower() == "all":
        return results

    want = selected_quality.upper()
    return [m for m in results
            if want in extract_quality(m.get("caption") or m.get("title") or "")]


def get_view(query, offset=0, quality="all"):
    """Everything needed to draw one page: (page_items, filtered_total, qualities)."""
    all_results = get_all_results(query)
    qualities = get_available_qualities(all_results)
    filtered = filter_results_by_quality(all_results, quality)
    return filtered[offset: offset + LIMIT], len(filtered), qualities


# =========================================================
# 🔥 PREMIUM BUTTON BUILDER
# =========================================================

def movie_label(movie):
    """'2.91 GB » Jailer 2 (2026) 1080p Telugu'  — clean, no emoji clutter."""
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

    label = f"{size} » {title}" if size else title
    return label[:60]


def build_buttons(results, query, offset, total, selected_quality="all", qualities=None):
    q = safe_query(query)
    sel = (selected_quality or "all").lower()
    total_pages = max(1, -(-total // LIMIT))
    current_page = offset // LIMIT + 1
    rows = []

    # ---- quality chips ----
    if qualities:
        chips = [btn(("✓ " if sel == "all" else "") + "All", f"quality|all|{q}",
                     style=STYLE_ACTIVE if sel == "all" else STYLE_CONTROL)]
        for qual in qualities:
            on = sel == qual.lower()
            chips.append(btn(("✓ " if on else "") + qual, f"quality|{qual}|{q}",
                             style=STYLE_ACTIVE if on else STYLE_CONTROL))
        for i in range(0, len(chips), 4):
            rows.append(chips[i:i + 4])

    # ---- send all ----
    if results:
        rows.append([btn(f"Send All ({len(results)}) Via PM",
                         f"getall|{q}|{offset}|{sel.upper() if sel != 'all' else 'all'}",
                         style=STYLE_CONTROL)])

    # ---- files ----
    for movie in results:
        rows.append([btn(movie_label(movie),
                         f"get|{movie['message_id']}|{movie['channel_id']}",
                         style=STYLE_FILE)])

    # ---- pagination ----
    if total_pages > 1:
        qual_cb = sel.upper() if sel != "all" else "all"
        nav = []
        if current_page > 1:
            nav.append(btn("« First", f"page|{q}|0|{qual_cb}", style=STYLE_NAV))
            nav.append(btn("‹ Prev", f"page|{q}|{max(0, offset - LIMIT)}|{qual_cb}", style=STYLE_NAV))
        if current_page < total_pages:
            nav.append(btn("Next ›", f"page|{q}|{offset + LIMIT}|{qual_cb}", style=STYLE_NAV))
            nav.append(btn("Last »", f"page|{q}|{(total_pages - 1) * LIMIT}|{qual_cb}", style=STYLE_NAV))
        if nav:
            rows.append(nav)

        pages = []
        for p in range(max(1, current_page - 2), min(total_pages, current_page + 2) + 1):
            if p == current_page:
                pages.append(btn(f"• {p} / {total_pages} •", "noop", style=STYLE_PAGE))
            else:
                pages.append(btn(str(p), f"page|{q}|{(p - 1) * LIMIT}|{qual_cb}"))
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


def send_movie_to_user(chat_id, channel_id, message_id):
    """Returns True if the file reached the user."""
    try:
        final_caption = build_caption(fetch_caption(channel_id, message_id))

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
                         "Files DM me nahi bhej paya. Pehle bot ko Start karo, phir dobara try karo.",
                         {"inline_keyboard": [[btn("Start Bot", url=f"https://t.me/{BOT_USERNAME}?start=1",
                                                   style=STYLE_CONTROL)]]})
        else:
            send_message(target_chat, "Files send nahi ho paayi. Thodi der baad try karo.")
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
        else:
            logger.error(f"Insert failed {table} → {res.text}")

    except Exception as e:
        logger.error(f"insert_movie fatal error: {e}")


# =========================================================
# 💬 MESSAGE HANDLERS
# =========================================================

def handle_start(chat_id, user, text):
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
            send_movie_to_user(chat_id, channel_id, message_id)
        return

    name = esc(user.get("first_name", "User"))
    welcome = (
        f"<b>Welcome {name}!</b>\n\n"
        "Latest movies & series yahan milengi.\n"
        "Bas movie ka naam type karo, result turant paao.\n\n"
        "<i>Fast Search  •  Instant Access  •  Private Delivery</i>\n\n"
        "Example: <code>Pushpa</code>, <code>KGF</code>, <code>Animal</code>"
    )

    not_joined = get_not_joined_chats(user_id)
    if not_joined:
        welcome += "\n\nStart karne se pehle neeche diye channels join kar lo."
        send_message(chat_id, welcome, join_buttons(user_id, not_joined))
    else:
        send_message(chat_id, welcome)


def handle_search(chat_id, text):
    query = safe_query(text)
    if not query:
        return

    page, total, qualities = get_view(query, 0, "all")

    if page:
        markup = build_buttons(page, query, 0, total, "all", qualities)
        tmdb = get_tmdb_data(text)

        msg_id = None
        if tmdb and tmdb.get("poster"):
            msg_id = send_photo(chat_id, tmdb["poster"], result_caption(tmdb, total), markup)

        if not msg_id:   # no poster, or Telegram rejected it
            msg_id = send_message(
                chat_id,
                f"Results for <b>{esc(query)}</b>\n<b>{total}</b> files found. Select your file:",
                markup)

        autodelete_in_groups(chat_id, msg_id)
        return

    # ---- nothing found ----
    sug = fuzzy(text)

    if sug:
        msg_id = send_message(
            chat_id,
            "<b>Not found</b>\n\nDid you mean:\n" + "\n".join(f"• {esc(s)}" for s in sug))
    else:
        msg_id = send_message(
            chat_id,
            "<b>No Results Found</b>\n\n"
            f"You searched: <code>{esc(text[:100])}</code>\n\n"
            "Spelling check karo ya neeche se request submit karo.",
            {"inline_keyboard": [
                [btn("Search Again", switch="", style="primary")],
                [btn("Request Movie", switch="/request ", style=STYLE_CONTROL)],
            ]})

    autodelete_in_groups(chat_id, msg_id)


def handle_message(msg):
    chat_id = msg["chat"]["id"]
    user = msg.get("from") or {}
    text = (msg.get("text") or "").strip()

    if not text or user.get("is_bot"):
        return

    if text.startswith("/start"):
        handle_start(chat_id, user, text)
        return

    handle_search(chat_id, text)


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

    chat_id = msg["chat"]["id"]
    message_id = msg["message_id"]
    in_group = str(chat_id).startswith("-")

    try:
        # ---------- noop ----------
        if data == "noop":
            ans()

        # ---------- close ----------
        elif data == "close":
            ans()
            tg("deleteMessage", chat_id=chat_id, message_id=message_id)

        # ---------- quality filter ----------
        elif data.startswith("quality|"):
            _, quality, query = data.split("|", 2)
            page, total, qualities = get_view(query, 0, quality)

            if not total:
                ans(f"No {quality} files found", alert=True)
                return

            ans()
            edit_markup(chat_id, message_id,
                        build_buttons(page, query, 0, total, quality, qualities))

        # ---------- pagination ----------
        elif data.startswith("page|"):
            parts = data.split("|")
            query, offset = parts[1], int(parts[2])
            quality = parts[3] if len(parts) > 3 else "all"

            page, total, qualities = get_view(query, offset, quality)

            if not page:
                ans("No more files found", alert=True)
                return

            ans()
            edit_markup(chat_id, message_id,
                        build_buttons(page, query, offset, total, quality, qualities))

        # ---------- verify ----------
        elif data == "verify":
            if not get_not_joined_chats(user_id):
                ans("Verified! Ab movie select karo.", alert=True)
            else:
                ans("Abhi tak join nahi kiya. Pehle channel join karo.", alert=True)

        # ---------- single movie ----------
        elif data.startswith("get|"):
            _, mid, cid = data.split("|")
            ans()

            if not check_access(chat_id, user_id):
                return

            if in_group:   # group → deep link to DM
                name = esc(q["from"].get("first_name", "User"))
                mention = f"<a href='tg://user?id={user_id}'>{name}</a>"
                send_message(
                    chat_id,
                    f"{mention}, neeche button dabao — movie DM me open hogi.",
                    {"inline_keyboard": [[btn("Get Movie",
                                              url=f"https://t.me/{BOT_USERNAME}?start=get_{mid}_{cid}",
                                              style=STYLE_CONTROL)]]})
                return

            send_movie_to_user(chat_id, int(cid), int(mid))

        # ---------- send all ----------
        elif data.startswith("getall|"):
            parts = data.split("|")
            query, offset = parts[1], int(parts[2])
            quality = parts[3] if len(parts) > 3 else "all"

            page, _total, _q = get_view(query, offset, quality)

            if not page:
                ans("No files found", alert=True)
                return

            ans()

            if not check_access(chat_id, user_id):
                return

            if in_group:
                send_message(chat_id, "Files aapke DM me bhej raha hu...")

            target = user_id if in_group else chat_id
            items = [(m["channel_id"], m["message_id"]) for m in page]

            threading.Thread(target=send_many,
                             args=(target, items, chat_id if in_group else None),
                             daemon=True).start()

        else:
            ans()

    except Exception as e:
        logger.error(f"Callback error ({data}): {e}")
        ans()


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
        insert_movie(caption.split("\n")[0], msg["message_id"], caption, chat_id, file_id)


# =========================================================
# 🌐 WEBHOOK
# =========================================================

@app.route("/webhook", methods=["POST"])
def webhook():
    update = request.get_json(silent=True) or {}

    try:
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


# ---------------- START APP ----------------
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
