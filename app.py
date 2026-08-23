import os
import logging
import requests
import time
import threading
import re
import json
from flask import Flask, request
from dotenv import load_dotenv
from datetime import datetime, timezone
from difflib import get_close_matches
from concurrent.futures import ThreadPoolExecutor

CACHE = {}
CACHE_TTL = 600  # seconds
CACHE_TIME = {}

# ---------------- LOAD ENV ----------------
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
BOT_USERNAME = os.getenv("BOT_USERNAME")  # 🔥 ADD
SITE_URL = os.getenv("SITE_URL", "https://aainix.com")  # 🔥 ADD — Aainix promo link, falls back to production domain if env var isn't set
STORAGE_CHANNELS = list(map(int, os.getenv("STORAGE_CHANNELS").split(",")))
FORCE_CHANNEL_IDS = list(map(int, os.getenv("FORCE_CHANNEL_IDS", "").split(","))) if os.getenv("FORCE_CHANNEL_IDS") else []
FORCE_GROUP_IDS = list(map(int, os.getenv("FORCE_GROUP_IDS", "").split(","))) if os.getenv("FORCE_GROUP_IDS") else []
FORCE_CHANNEL_USERNAME = os.getenv("FORCE_CHANNEL_USERNAME")
FORCE_GROUP_USERNAME = os.getenv("FORCE_GROUP_USERNAME")
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
TMDB_API_KEY = os.getenv("TMDB_API_KEY")
API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"
SUPABASE_API = f"{SUPABASE_URL}/rest/v1/movies"

HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json"
}

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("bot")

app = Flask(__name__)

# ---------------- BASIC ----------------
def get_search_tables(query):
    """
    Decide which Supabase movie tables to search based on the first letter of the query.
    Handles letters a-z and digits 0-9.
    Adds fallback tables in case nothing matches.
    """
    query = clean_title(query)
    first = query[0].lower() if query else ""
    tables = []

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
    else:
        pass  # nothing for special chars

    # 🔥 fallback tables in case no results found in main table
    fallback_tables = ["movies_a_e", "movies_f_j", "movies_k_o", "movies_p_t", "movies_u_z", "movies_0_9"]
    tables += fallback_tables

    # Remove duplicates just in case
    return list(dict.fromkeys(tables))
    

def search_table(table, clean_query, limit):
    url = f"{SUPABASE_URL}/rest/v1/{table}?select=*&title=ilike.%{clean_query}%&limit={limit}"

    try:
        res = requests.get(url, headers=HEADERS, timeout=5)
        data = res.json()
        if isinstance(data, list):
            return data
    except:
        return []

    return []

    
def send_message(chat_id, text, buttons=None):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    data = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML"
    }

    if buttons:
        data["reply_markup"] = json.dumps(buttons)

    try:
        res = requests.post(url, data=data).json()

        if not res.get("ok"):
            logger.error(f"Telegram Error: {res}")
            return None

        return res["result"]["message_id"]

    except Exception as e:
        logger.error(f"Send Message Error: {e}")
        return None

def copy_message(chat_id, from_chat_id, message_id):
    requests.post(f"{API_URL}/copyMessage", data={
        "chat_id": chat_id,
        "from_chat_id": from_chat_id,
        "message_id": message_id
    })

 
def send_movie_to_user(chat_id, channel_id, message_id):
    try:
        CHANNEL_LINK = "https://t.me/Metflix_Official_Movies"

        # 🔥 find correct table
        table = None

        all_tables = [
            "movies_a_e",
            "movies_f_j",
            "movies_k_o",
            "movies_p_t",
            "movies_u_z",
            "movies_0_9"
        ]

        movie_data = None

        # 🔥 search movie in tables
        for t in all_tables:

            url = (
                f"{SUPABASE_URL}/rest/v1/{t}"
                f"?select=caption"
                f"&message_id=eq.{message_id}"
                f"&channel_id=eq.{channel_id}"
                f"&limit=1"
            )

            try:
                res = requests.get(
                    url,
                    headers=HEADERS,
                    timeout=3
                )

                if res.status_code == 200:
                    data = res.json()

                    if data:
                        movie_data = data[0]
                        table = t
                        break

            except Exception as e:
                logger.error(f"Caption Fetch Error: {e}")

        # 🔥 fallback caption
        text = "📥 Download Movie"

        # ✅ got caption from DB
        if movie_data and movie_data.get("caption"):

            text = movie_data["caption"]

            # ✅ normalize line endings
            text = text.replace("\r\n", "\n").replace("\r", "\n")

            # ✅ replace unwanted nickname
            text = re.sub(
                r'filmy\s*men',
                'Metflix',
                text,
                flags=re.IGNORECASE
            )

            # ✅ remove only links
            text = re.sub(r'https?://\S+', '', text)
            text = re.sub(r'www\.\S+', '', text)

            # ✅ remove usernames only
            text = re.sub(r'@\w+', '', text)

            # ✅ remove hashtags only
            text = re.sub(r'#\w+', '', text)

            # ✅ preserve original formatting
            lines = [line.rstrip() for line in text.split("\n")]
            text = "\n".join(lines).strip()

            # ✅ fallback safety
            if len(text.strip()) < 3:
                text = "📥 Download Movie"

        # ✅ always add branding
        if "Powered By : Metflix" not in text:
            text += "\n\n🍿 Powered By : Metflix"

        # 🔥 clickable caption (movie info — unchanged, still links to the channel)
        final_caption = f'<a href="{CHANNEL_LINK}">{text}</a>'

        # =====================================================
        # 🔥 AAINIX PROMO (this revision — ADDITIVE ONLY)
        #
        # Appended AFTER the existing clickable movie caption,
        # separated by one blank line. This is a SEPARATE <a>
        # tag — it does not touch, wrap, or alter the movie
        # caption's own link (CHANNEL_LINK) above in any way.
        # Every existing line of logic above this point is
        # untouched.
        # =====================================================

        aainix_promo = (
            f'\n\n🎯 <b>Confused ki aaj kya dekhein? AAINIX try karo!</b>\n'
            f'Movie/series decide karna ab easy — bina spoilers, bina confusion.\n'
            f'🌐 <a href="{SITE_URL}">aainix.com</a>'
        )

        final_caption += aainix_promo

        # 🔥 send movie
        data = {
            "chat_id": chat_id,
            "from_chat_id": channel_id,
            "message_id": message_id,
            "caption": final_caption,
            "parse_mode": "HTML"
        }

        res = requests.post(
            f"{API_URL}/copyMessage",
            data=data,
            timeout=10
        )

        result = res.json()

        # ❌ fallback
        if not result.get("ok"):

            logger.warning(f"copyMessage failed: {result}")

            requests.post(
                f"{API_URL}/sendMessage",
                data={
                    "chat_id": chat_id,
                    "text": final_caption,
                    "parse_mode": "HTML"
                },
                timeout=5
            )

        else:
            logger.info("Movie sent successfully")

    except Exception as e:
        logger.error(f"Send movie error: {e}")

def join_buttons(user_id):
    not_joined = get_not_joined_chats(user_id)

    buttons = []

    for chat_id in not_joined:
        try:
            chat = requests.get(f"{API_URL}/getChat", params={
                "chat_id": chat_id
            }).json()

            if not chat.get("ok"):
                continue

            title = chat["result"].get("title", "Join")
            username = chat["result"].get("username")

            if username:
                url = f"https://t.me/{username}"
            else:
                continue  # skip private without username

            buttons.append([{
                "text": f"📢 {title}",
                "url": url
            }])

        except:
            continue

    # ✅ Verify button always last
    if buttons:
        buttons.append([{
            "text": "✅ Verify",
            "callback_data": "verify"
        }])

    return {"inline_keyboard": buttons}

# ---------------- CLEAN ----------------
def clean_title(text):
    text = text.lower()
    remove = ["mkv","mp4","720p","1080p","480p","bluray","hdrip","webdl","x264","hindi","english","dual audio","download"]
    for w in remove:
        text = text.replace(w, "")
    text = re.sub(r'[^a-z0-9\s]', '', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text.title()

# ---------------- TMDB FULL ----------------
def get_tmdb_data(query):
    try:
        # 🔥 CLEAN QUERY FOR TMDB
        query = clean_title(query)

        url = "https://api.themoviedb.org/3/search/movie"
        params = {
            "api_key": TMDB_API_KEY,
            "query": query
        }

        res = requests.get(url, params=params).json()

        logger.info(f"TMDB RESPONSE: {res}")  # 🔥 DEBUG

        if not res.get("results"):
            return None

        movie = res["results"][0]

        title = movie.get("title", "Unknown")
        year = movie.get("release_date", "")[:4]
        rating = movie.get("vote_average", "N/A")
        overview = movie.get("overview", "")
        poster_path = movie.get("poster_path")

        poster = f"https://image.tmdb.org/t/p/w500{poster_path}" if poster_path else None

        return {
            "title": title,
            "year": year,
            "rating": rating,
            "overview": overview,
            "poster": poster
        }

    except Exception as e:
        logger.error(f"TMDB Error: {e}")
        return None


def send_photo(chat_id, photo, caption, buttons=None):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"

    data = {
        "chat_id": chat_id,
        "photo": photo,
        "caption": caption,
        "parse_mode": "HTML"
    }

    if buttons:
        data["reply_markup"] = json.dumps(buttons)

    res = requests.post(url, data=data).json()

    return res["result"]["message_id"]  # 🔥


def expire_message(chat_id, message_id):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageText"

    data = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": "⏳ This request has expired. Please search again."
    }

    requests.post(url, data=data)




def delete_message_later(chat_id, message_id, delay=180):
    def delete():
        time.sleep(delay)

        url = f"https://api.telegram.org/bot{BOT_TOKEN}/deleteMessage"
        data = {
            "chat_id": chat_id,
            "message_id": message_id
        }

        try:
            requests.post(url, data=data)
        except Exception as e:
            print("Delete error:", e)

    threading.Thread(target=delete).start()

# ---------------- JOIN CHECK (MULTIPLE) ---------------- 

def get_not_joined_chats(user_id):
    not_joined = []

    all_chats = []

    if FORCE_CHANNEL_IDS:
        all_chats.extend(FORCE_CHANNEL_IDS)

    if FORCE_GROUP_IDS:
        all_chats.extend(FORCE_GROUP_IDS)

    for chat_id in all_chats:
        try:
            res = requests.get(f"{API_URL}/getChatMember", params={
                "chat_id": chat_id,
                "user_id": user_id
            }).json()

            if not res.get("ok") or "result" not in res:
                not_joined.append(chat_id)
                continue

            status = res["result"].get("status", "")

            if status not in ["member", "administrator", "creator"]:
                not_joined.append(chat_id)

        except:
            not_joined.append(chat_id)

    return not_joined

def is_joined(user_id):
    try:
        return len(get_not_joined_chats(user_id)) == 0
    except Exception as e:
        logger.error(f"JOIN ERROR: {e}")
        return False
        
# ------------------ SEARCH -------------------

def search_in_table(table, clean_query, limit, offset=0):
    try:
        # 🔥 Smart pattern
        pattern = "%".join(clean_query.split())

        url = (
            f"{SUPABASE_URL}/rest/v1/{table}"
            f"?select=*"
            f"&title=ilike.%{pattern}%"
            f"&limit={limit}"
            f"&offset={offset}"
        )

        res = requests.get(url, headers=HEADERS, timeout=5)

        if res.status_code != 200:
            logger.error(f"Supabase Error {table}: {res.text}")
            return []

        data = res.json()

        if isinstance(data, list):
            return data

    except Exception as e:
        logger.error(f"Table Search Error ({table}): {e}")

    return []
    

def search_movies(query, offset=0, limit=9):
    try:
        now = time.time()

        # ⚡ CACHE HIT (FULL DATA CACHE)
        if query in CACHE and now - CACHE_TIME.get(query, 0) < CACHE_TTL:
            full_data, total = CACHE[query]
            return full_data[offset: offset + limit], total

        clean_query = clean_title(query).lower()
        tables = get_search_tables(clean_query)

        results = []

        # 🔥 SMART FETCH (important for pagination)
        fetch_limit = offset + limit + 50

        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = [
                executor.submit(search_in_table, t, clean_query, fetch_limit, 0)
                for t in tables
            ]

            for f in futures:
                data = f.result()
                if data:
                    results.extend(data)

        # ❌ REMOVE DUPLICATES
        seen = set()
        unique = []
        for m in results:
            key = (m["message_id"], m["channel_id"])
            if key not in seen:
                seen.add(key)
                unique.append(m)

        total = len(unique)

        # ✅ SAVE CACHE (FULL RESULT)
        CACHE[query] = (unique, total)
        CACHE_TIME[query] = now

        # ✅ REAL PAGINATION
        final = unique[offset: offset + limit]

        return final, total

    except Exception as e:
        logger.error(f"Search Error: {e}")
        return [], 0
 
# ---------------- FUZZY ----------------
        
def fuzzy(query):
    try:
        clean_query = clean_title(query).lower()

        if len(clean_query) <= 3:
            return []

        tables = get_search_tables(clean_query)
        suggestions = []

        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = []

            for table in tables:
                url = f"{SUPABASE_URL}/rest/v1/{table}?select=title&title=ilike.%{clean_query}%&limit=5"
                futures.append(executor.submit(requests.get, url, headers=HEADERS, timeout=5))

            for f in futures:
                try:
                    res = f.result().json()
                    if isinstance(res, list):
                        suggestions.extend([i["title"] for i in res if "title" in i])
                except:
                    pass

        # ❌ duplicates remove
        return list(dict.fromkeys(suggestions))[:10]

    except Exception as e:
        logger.error(f"Fuzzy Error: {e}")
        return []
        

# ----------------------------- INSERT -----------------------------
# ✅ Fast duplicate cache
INSERTED_IDS = set()


def insert_movie(title, message_id, caption, channel_id, file_id):
    try:
        # 🔥 Clean + normalized title
        clean_title_str = clean_title(title)

        # 🔥 Get main table only
        table = get_search_tables(clean_title_str)[0]

        # ---------------- CLEAN CAPTION ----------------
        def clean_for_insert(caption_text):
            if not caption_text:
                return ""

            # ✅ normalize line endings only
            caption_text = caption_text.replace("\r\n", "\n").replace("\r", "\n")

            # ✅ remove usernames only
            caption_text = re.sub(r'(?<!\w)@[\w_]+', '', caption_text)

            # ✅ remove links only
            caption_text = re.sub(r'https?://\S+', '', caption_text)
            caption_text = re.sub(r'www\.\S+', '', caption_text)

            # ✅ remove hashtags only
            caption_text = re.sub(r'(?<!\w)#\w+', '', caption_text)

            # ✅ DO NOT TOUCH INTERNAL SPACING
            # keep original spacing exactly same

            # ✅ remove only trailing spaces after cleanup
            lines = [line.rstrip() for line in caption_text.split("\n")]

            # ✅ preserve original formatting exactly
            final_caption = "\n".join(lines).strip()

            return final_caption

        clean_cap = clean_for_insert(caption)

        # ---------------- INSERT CHECK ----------------
        def insert_if_not_exists(table_name):

            # ✅ safer unique cache
            cache_key = f"{channel_id}_{message_id}"

            # 🔥 local cache hit
            if cache_key in INSERTED_IDS:
                return f"Skipped {table_name} (cache duplicate)"

            # 🔥 duplicate check ONLY by message_id + channel_id
            url_check = (
                f"{SUPABASE_URL}/rest/v1/{table_name}"
                f"?select=message_id"
                f"&message_id=eq.{message_id}"
                f"&channel_id=eq.{channel_id}"
                f"&limit=1"
            )

            try:
                res_check = requests.get(
                    url_check,
                    headers=HEADERS,
                    timeout=5
                )

                # 🔥 invalid response safety
                if res_check.status_code != 200:
                    return f"Check failed {table_name} - {res_check.text}"

                existing = res_check.json()

                # 🔥 already exists
                if existing:
                    INSERTED_IDS.add(cache_key)
                    return f"Skipped {table_name} (already exists)"

                # ---------------- INSERT DATA ----------------
                data = {
                    "title": clean_title_str,
                    "message_id": message_id,
                    "channel_id": channel_id,
                    "caption": clean_cap,
                    "file_id": file_id,
                    "created_at": datetime.now(timezone.utc).isoformat()
                }

                # 🔥 insert movie
                res = requests.post(
                    f"{SUPABASE_URL}/rest/v1/{table_name}",
                    json=data,
                    headers=HEADERS,
                    timeout=5
                )

                # ✅ success
                if res.status_code in [200, 201]:
                    INSERTED_IDS.add(cache_key)
                    return f"Inserted {table_name} → {message_id}"

                # ❌ failed
                return f"Insert failed {table_name} → {res.text}"

            except Exception as e:
                return f"Insert error {table_name} → {e}"

        # ---------------- EXECUTE ----------------
        result = insert_if_not_exists(table)

        logger.info(result)

    except Exception as e:
        logger.error(f"insert_movie fatal error: {e}")

# ---------------- BUTTON BUILDER ----------------

# =========================================================
# 🎯 EXTRACT QUALITY
# =========================================================

def extract_quality(text):

    text = text.lower()

    qualities = []

    quality_map = [
        "480p",
        "720p",
        "1080p",
        "2160p",
        "4k",
        "hevc",
        "10bit"
    ]

    for q in quality_map:
        if q.lower() in text:
            qualities.append(q.upper())

    return list(dict.fromkeys(qualities))


# =========================================================
# 🎯 CLEAN TITLE
# =========================================================

def clean_movie_title(text):

    if not text:
        return "Movie"

    text = re.sub(r'@\w+', '', text)
    text = re.sub(r'#\w+', '', text)
    text = re.sub(r'http\S+', '', text)

    remove_words = [
        "HDRip",
        "WEB-DL",
        "BluRay",
        "x264",
        "x265"
    ]

    for word in remove_words:
        text = re.sub(word, '', text, flags=re.IGNORECASE)

    text = re.sub(r'\s+', ' ', text).strip()

    return text


# =========================================================
# 🎯 GET AVAILABLE QUALITIES
# =========================================================

def get_available_qualities(results):

    found = set()

    for movie in results:

        caption = (
            movie.get("caption")
            or movie.get("title")
            or ""
        )

        q = extract_quality(caption)

        for item in q:
            found.add(item)

    priority = [
        "480P",
        "720P",
        "1080P",
        "2160P",
        "4K",
        "HEVC",
        "10BIT"
    ]

    final = []

    for p in priority:
        if p in found:
            final.append(p)

    return final


# =========================================================
# 🎯 FILTER RESULTS
# =========================================================

def filter_results_by_quality(results, selected_quality):

    if selected_quality.lower() == "all":
        return results

    filtered = []

    for movie in results:

        text = (
            movie.get("caption")
            or movie.get("title")
            or ""
        ).lower()

        if selected_quality.lower() in text:
            filtered.append(movie)

    return filtered


# =========================================================
# 🔥 PREMIUM BUTTON BUILDER — METFLIX PURPLE EDITION
# =========================================================

# 🎨 QUALITY EMOJI MAP — Purple vibe with distinct active/inactive feel
QUALITY_EMOJI = {
    "480P":  {"active": "🟣 480P ✦", "inactive": "▫️ 480P"},
    "540P":  {"active": "🟣 540P ✦", "inactive": "▫️ 540P"},
    "576P":  {"active": "🟣 576P ✦", "inactive": "▫️ 576P"},
    "720P":  {"active": "🟣 720P ✦", "inactive": "▫️ 720P"},
    "1080P": {"active": "🟣 1080P ✦", "inactive": "▫️ 1080P"},
    "2160P": {"active": "🟣 2160P ✦", "inactive": "▫️ 2160P"},
    "4K":    {"active": "🟣 4K ✦",    "inactive": "▫️ 4K"},
    "HEVC":  {"active": "🟣 HEVC ✦",  "inactive": "▫️ HEVC"},
    "10BIT": {"active": "🟣 10BIT ✦", "inactive": "▫️ 10BIT"},
}

# 🎬 Movie button emojis — rotating for visual variety
MOVIE_EMOJIS = ["🎬", "🎥", "📽️", "🍿", "🎞️", "🎦", "🌟", "💫", "⚡", "🔥"]

def build_buttons(
    results,
    query,
    offset,
    total,
    selected_quality="all"
):
    buttons = []
    limit = 9
    current_page = (offset // limit) + 1
    total_pages = max(1, (total + limit - 1) // limit)

    # =====================================================
    # 🎨 QUALITY FILTER ROW — Purple active, plain inactive
    # =====================================================

    available_qualities = get_available_qualities(results)
    quality_row = []

    # ALL button
    if selected_quality == "all":
        all_text = "🟣 All ✦"    # Active — purple highlight
    else:
        all_text = "▫️ All"       # Inactive — plain

    quality_row.append({
        "text": all_text,
        "callback_data": f"quality|all|{query}"
    })

    for quality in available_qualities:
        q_upper = quality.upper()
        if selected_quality.lower() == quality.lower():
            # Active — purple dot + checkmark star
            btn_text = QUALITY_EMOJI.get(q_upper, {}).get("active", f"🟣 {quality} ✦")
        else:
            # Inactive — small square, clean look
            btn_text = QUALITY_EMOJI.get(q_upper, {}).get("inactive", f"▫️ {quality}")

        quality_row.append({
            "text": btn_text,
            "callback_data": f"quality|{quality}|{query}"
        })

    # Max 4 per row
    for i in range(0, len(quality_row), 4):
        buttons.append(quality_row[i:i + 4])

    # =====================================================
    # 📨 SEND ALL BUTTON — Full width, premium look
    # =====================================================

    buttons.append([
        {
            "text": "╔══ 📨 Send All Files to DM ══╗",
            "callback_data": f"getall|{query}|{offset}|{selected_quality}"
        }
    ])

    # =====================================================
    # 🎬 MOVIE BUTTONS — Rotating emoji, clean title
    # =====================================================

    for idx, movie in enumerate(results):

        raw_caption = (
            movie.get("caption")
            or movie.get("title")
            or "Movie"
        )

        clean_caption = clean_movie_title(raw_caption)
        qualities = extract_quality(raw_caption)

        # Quality badge — short & clean
        if qualities:
            quality_badge = " · ".join(qualities[:2])
            short_title = clean_caption[:38]
            button_text = f"{MOVIE_EMOJIS[idx % len(MOVIE_EMOJIS)]} {short_title}  [{quality_badge}]"
        else:
            short_title = clean_caption[:48]
            button_text = f"{MOVIE_EMOJIS[idx % len(MOVIE_EMOJIS)]} {short_title}"

        button_text = button_text[:64]

        buttons.append([
            {
                "text": button_text,
                "callback_data": (
                    f"get|"
                    f"{movie['message_id']}|"
                    f"{movie['channel_id']}"
                )
            }
        ])

    # =====================================================
    # 📄 PAGE INFO — Center display
    # =====================================================

    buttons.append([
        {
            "text": f"━━━  📄 Page {current_page} / {total_pages}  ━━━",
            "callback_data": "noop"
        }
    ])

    # =====================================================
    # ⏮ NAVIGATION ROW — Clean arrows
    # =====================================================

    nav_row = []

    if current_page > 1:
        nav_row.append({
            "text": "⏮ First",
            "callback_data": f"page|{query}|0|{selected_quality}"
        })

    if offset > 0:
        prev_offset = max(0, offset - limit)
        nav_row.append({
            "text": "◀️ Prev",
            "callback_data": f"page|{query}|{prev_offset}|{selected_quality}"
        })

    if offset + limit < total:
        next_offset = offset + limit
        nav_row.append({
            "text": "Next ▶️",
            "callback_data": f"page|{query}|{next_offset}|{selected_quality}"
        })

    if current_page < total_pages:
        last_offset = (total_pages - 1) * limit
        nav_row.append({
            "text": "Last ⏭",
            "callback_data": f"page|{query}|{last_offset}|{selected_quality}"
        })

    if nav_row:
        buttons.append(nav_row)

    # =====================================================
    # 🔢 PAGE NUMBER BUTTONS — Current page = purple dot
    # =====================================================

    page_row = []
    start_page = max(1, current_page - 2)
    end_page = min(total_pages, current_page + 2)

    for page in range(start_page, end_page + 1):
        page_offset = (page - 1) * limit
        if page == current_page:
            page_row.append({
                "text": f"🟣 {page} 🟣",   # Active page — purple both sides
                "callback_data": "noop"
            })
        else:
            page_row.append({
                "text": str(page),
                "callback_data": f"page|{query}|{page_offset}|{selected_quality}"
            })

    if page_row:
        buttons.append(page_row)

    return {"inline_keyboard": buttons}

def build_movie_overview(movie):
    """
    Build colorful movie overview for Telegram caption
    movie = {
        'title': 'Bambai Meri Jaan',
        'release_date': '14 Sep 2023',
        'genre': 'Action, Crime',
        'rating': '7.5 (4,450)'
    }
    """
    title = movie.get("title", "Unk nown")
    release = movie.get("release_date", "Unknown")
    genre = movie.get("genre", "Unknown")
    rating = movie.get("rating", "N/A")

    caption = f"""
🎬 <b>{title}</b>
📅 <i>Released On:</i> {release}
🎭 <i>Genre:</i> {genre}
⭐ <i>Rating:</i> {rating}

📥 <b>Download via:</b> @Metflix_Official_Movies
"""

    return caption.strip()
    
# ----------------- WEBHOOK FIXED ----------------
@app.route("/webhook", methods=["POST"])
def webhook():
    update = request.get_json()

    # -------- MESSAGE --------
    if "message" in update:
        msg = update["message"]
        chat_id = msg["chat"]["id"]
        text = msg.get("text", "")

        # 🔥 START MESSAGE + DEEP LINK HANDLE
        if text.startswith("/start"):
            user_name = msg["from"].get("first_name", "User")

            # 🔥 HANDLE DEEP LINK PAYLOAD
            if len(text.split()) > 1:
                payload = text.split()[1]
                user_id = msg["from"]["id"]

                if payload.startswith("get_"):
                    try:
                        data = payload.replace("get_", "").split("_")

                        message_id = int(data[0])
                        channel_id = int(data[1])

                    except:
                        send_message(chat_id, "❌ Invalid link")
                        return {"ok": True}

                    # 🔥 AUTO VERIFY SYSTEM
                    not_joined = get_not_joined_chats(user_id)

                    if not not_joined:
                        # ✅ already joined → direct send
                        send_movie_to_user(chat_id, channel_id, message_id)
                    else:
                        # ❌ not joined → show ACCESS LOCKED UI

                        caption = """🔒 ACCESS LOCKED

━━━━━━━━━━━━━━━━━━━

You need to join our official channel
to unlock all movies and series.

✅ Join our channel
✅ Come back and verify
✅ Enjoy unlimited movies & series

━━━━━━━━━━━━━━━━━━━

🎁 Join now and get access to exclusive
content only for our members. 👇"""

                        buttons = {
                            "inline_keyboard": [
                                [
                                    {
                                        "text": "📢 JOIN CHANNEL",
                                        "url": f"https://t.me/{FORCE_CHANNEL_USERNAME}"
                                    }
                                ],
                                [
                                    {
                                        "text": "🔓 UNLOCK ACCESS",
                                        "callback_data": "verify"
                                    }
                                ]
                            ]
                        }

                        send_message(chat_id, caption, buttons)

                    return {"ok": True}

            # 🔥 NORMAL START
            
            welcome_text = f"""👋 Welcome {user_name}!

🎬 Yahan aapko milengi latest movies & series.

🔍 Simply movie ka naam type karo aur result pao instantly.

⚡ Fast Search | 📥 Instant Access | 🔒 Private Delivery

👇 Start karne se pehle channels join kar lo:

💡 Example: Pushpa, KGF, Animal"""

            if is_joined(msg["from"]["id"]):
                send_message(chat_id, welcome_text)
            else:
                send_message(chat_id, welcome_text, join_buttons(user_id))

            return {"ok": True}

        # 🔍 SEARCH (NO JOIN CHECK HERE)
        results, total = search_movies(text, 0)

        if results:
            tmdb = get_tmdb_data(text)

            if tmdb and tmdb["poster"]:
                caption = f"""🎬 <b>{tmdb['title']}</b> ({tmdb['year']})

⭐ Rating: {tmdb['rating']}/10

📝 {tmdb['overview'][:120]}...

👇 Select your movie:"""

                # 🔹 Build buttons with embedded caption (fast delivery)
                for m in results:
                    if m.get("caption"):
                        m["caption_encoded"] = m["caption"].replace("_", "||")  # simple encoding for deep link

                msg_id = send_photo(
                    chat_id,
                    tmdb["poster"],
                    caption,
                    build_buttons(results, text, 0, total)
                )

                if msg_id and str(chat_id).startswith("-100"):
                    delete_message_later(chat_id, msg_id, 180)

            else:
                msg_id = send_message(
                    chat_id,
                    "🎬 Select movie:",
                    build_buttons(results, text, 0, total)
                )

                if msg_id and str(chat_id).startswith("-100"):
                    delete_message_later(chat_id, msg_id, 180)

        else:
            sug = fuzzy(text)

            if sug:
                msg_id = send_message(
                    chat_id,
                    "❌ Not found\n\nDid you mean:\n" + "\n".join(sug)
                )

                if msg_id and str(chat_id).startswith("-100"):
                    delete_message_later(chat_id, msg_id, 180)
            else:
                not_found_text = f"""├⸻⸻⸻⸻⸻⸻
├ 👻 404 — No Results Found
├⸻⸻⸻⸻⸻⸻
├ 🔍 You searched: {text}
├⸻⸻⸻⸻⸻⸻
├ Check spelling or try again.
├ Or submit a request below.
├⸻⸻⸻⸻⸻⸻"""

                buttons = {
                    "inline_keyboard": [
                        [{"text": "🔍 Search Again", "switch_inline_query_current_chat": ""}],
                        [{"text": "📩 Request Movie", "switch_inline_query_current_chat": "/request "}]
                    ]
                }

                msg_id = send_message(chat_id, not_found_text, buttons)

                if msg_id and str(chat_id).startswith("-100"):
                    delete_message_later(chat_id, msg_id, 180)

        return {"ok": True}

    # -------- CALLBACK --------
    if "callback_query" in update:
        q = update["callback_query"]
        chat_id = q["message"]["chat"]["id"]
        user_id = q["from"]["id"]
        data = q["data"]

        # =========================================================
        # 🎞 QUALITY FILTER
        # =========================================================

        if data.startswith("quality|"):

            _, quality, query = data.split("|")

            results, total = search_movies(query, 0)

            filtered = filter_results_by_quality(
                results,
                quality
            )

            total_filtered = len(filtered)

            if not filtered:

                send_message(
                    chat_id,
                    f"❌ No {quality} files found"
                )

                return {"ok": True}

            requests.post(
                f"{API_URL}/editMessageReplyMarkup",
                data={
                    "chat_id": chat_id,
                    "message_id": q["message"]["message_id"],
                    "reply_markup": json.dumps(
                        build_buttons(
                            filtered,
                            query,
                            0,
                            total_filtered,
                            quality
                        )
                    )
                }
            )

            return {"ok": True}

        # =========================================================
        # ✅ VERIFY
        # =========================================================

        if data == "verify":

            if is_joined(user_id):

                send_message(
                    chat_id,
                    "✅ Verified! Ab movie select karo 🎬"
                )

            else:

                send_message(
                    chat_id,
                    "❌ Join nahi kiya abhi",
                    join_buttons(user_id)
                )

            return {"ok": True}

        # =========================================================
        # 🎬 MOVIE (PRIVATE ONLY + DEEP LINK)
        # =========================================================
        
        if data.startswith("get|"):
            _, message_id, channel_id = data.split("|")
            message_id = int(message_id)
            channel_id = int(channel_id)

            if not is_joined(user_id):

                caption = """🔒 ACCESS LOCKED

━━━━━━━━━━━━━━━━━━━

You need to join our official channel
to unlock all movies and series.

✅ Join our channel
✅ Come back and verify
✅ Enjoy unlimited movies & series

━━━━━━━━━━━━━━━━━━━

🎁 Join now and get access to exclusive
content only for our members. 👇"""

                buttons = {
                    "inline_keyboard": [
                        [
                            {
                                "text": "📢 JOIN CHANNEL",
                                "url": f"https://t.me/{FORCE_CHANNEL_USERNAME}"
                            }
                        ],
                        [
                            {
                                "text": "🔓 UNLOCK ACCESS",
                                "callback_data": "verify"
                            }
                        ]
                    ]
                }

                send_message(chat_id, caption, buttons)
                return {"ok": True}

            # 🔥 GROUP → REDIRECT TO DM
            if str(chat_id).startswith("-"):
                deep_link = f"https://t.me/{BOT_USERNAME}?start=get_{message_id}_{channel_id}"

                user_name = q["from"].get("first_name", "User")
                mention = f"<a href='tg://user?id={user_id}'>{user_name}</a>"

                buttons = {
                    "inline_keyboard": [
                        [
                            {
                                "text": "🎬 Get Movie",
                                "url": deep_link
                            }
                        ]
                    ]
                }

                requests.post(f"{API_URL}/sendMessage", json={
                    "chat_id": chat_id,
                    "text": f"{mention} 🚀 Click below — movie direct DM me open hogi",
                    "reply_markup": json.dumps(buttons),
                    "parse_mode": "HTML"
                })

                return {"ok": True}

            # ✅ PRIVATE CHAT → DIRECT SEND
            send_movie_to_user(chat_id, channel_id, message_id)
            return {"ok": True}

        # =========================================================
        # 📦 GET ALL
        # =========================================================

        if data.startswith("getall|"):

            parts = data.split("|")

            query = parts[1]
            offset = int(parts[2])

            selected_quality = "all"

            if len(parts) > 3:
                selected_quality = parts[3]

            # 🔍 search results
            results, total = search_movies(query, offset)

            # 🎞 quality filter
            results = filter_results_by_quality(
                results,
                selected_quality
            )

            if not results:

                send_message(
                    chat_id,
                    "❌ No files found"
                )

                return {"ok": True}

            # 🔒 JOIN CHECK
            if not is_joined(user_id):

                caption = """🔒 ACCESS LOCKED

━━━━━━━━━━━━━━━━━━━

You need to join our official channel
to unlock all movies and series.

✅ Join our channel
✅ Come back and verify
✅ Enjoy unlimited movies & series

━━━━━━━━━━━━━━━━━━━

🎁 Join now and get access to exclusive
content only for our members. 👇"""

                buttons = {
                    "inline_keyboard": [
                        [
                            {
                                "text": "📢 JOIN CHANNEL",
                                "url": f"https://t.me/{FORCE_CHANNEL_USERNAME}"
                            }
                        ],
                        [
                            {
                                "text": "🔓 UNLOCK ACCESS",
                                "callback_data": "verify"
                            }
                        ]
                    ]
                }

                send_message(
                    chat_id,
                    caption,
                    buttons
                )

                return {"ok": True}

            # 📩 target chat
            if str(chat_id).startswith("-"):

                send_message(
                    chat_id,
                    "📦 Files are being sent in your DM..."
                )

                target_chat = user_id

            else:

                target_chat = chat_id

            sent = 0

            # 📦 send all files
            for movie in results:

                try:

                    send_movie_to_user(
                        target_chat,
                        movie["channel_id"],
                        movie["message_id"]
                    )

                    sent += 1

                    # ⚡ anti flood
                    time.sleep(0.8)

                except Exception as e:

                    logger.error(
                        f"GetAll Error: {e}"
                    )

            # ✅ success message
            send_message(
                target_chat,
                f"✅ Sent {sent} files successfully 🎉"
            )

            return {"ok": True}

        # =========================================================
        # 📄 PAGINATION
        # =========================================================

        if data.startswith("page|"):

            parts = data.split("|")

            query = parts[1]
            offset = int(parts[2])

            selected_quality = "all"

            if len(parts) > 3:
                selected_quality = parts[3]

            # 🔥 GET FULL RESULT FOR TOTAL COUNT
            full_results, full_total = search_movies(query, 0, 999)

            # 🎞 APPLY QUALITY FILTER
            filtered_results = filter_results_by_quality(
                full_results,
                selected_quality
            )

            total = len(filtered_results)

            # 🔥 CURRENT PAGE SLICE
            limit = 9

            results = filtered_results[
                offset: offset + limit
            ]

            # ❌ NO RESULTS
            if not results:

                send_message(
                    chat_id,
                    "❌ No more files found"
                )

                return {"ok": True}

            # 🔥 EDIT SAME MESSAGE
            requests.post(
                f"{API_URL}/editMessageReplyMarkup",
                data={
                    "chat_id": chat_id,
                    "message_id": q["message"]["message_id"],
                    "reply_markup": json.dumps(
                        build_buttons(
                            results,
                            query,
                            offset,
                            total,
                            selected_quality
                        )
                    )
                }
            )

            return {"ok": True}

    if "channel_post" in update:
        msg = update["channel_post"]
        chat_id = msg["chat"]["id"]

        if chat_id in STORAGE_CHANNELS:
            caption = msg.get("caption") or msg.get("text") or ""

            # 🔥 GET FILE_ID (photo / video / document)
            file_id = None

            if "video" in msg:
                file_id = msg["video"]["file_id"]
            elif "document" in msg:
                file_id = msg["document"]["file_id"]
            elif "photo" in msg:
                file_id = msg["photo"][-1]["file_id"]  # highest quality

            if caption and file_id:
                title = caption.split("\n")[0]

                insert_movie(
                    title,
                    msg["message_id"],
                    caption,
                    chat_id,
                    file_id   # 🔥 ADD THIS
                )

        return {"ok": True}

    # 🔥 fallback
    return {"ok": True}

# ---------------- HEALTH CHECK ----------------
@app.route("/")
def home():
    return "BOT RUNNING"

# ---------------- START APP ----------------
if __name__ == "__main__":
    # Port from environment or default 10000
    port = int(os.environ.get("PORT", 10000))
    # Run Flask app on all interfaces
    app.run(host="0.0.0.0", port=port)
