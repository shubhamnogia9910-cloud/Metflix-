"""The movie library: Supabase search, fuzzy suggestions, filters / sorting, sending files, saving uploads."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from datetime import timezone
from difflib import SequenceMatcher
import re
import requests
import time

from config import (
    ALL_TABLES,
    BOT_USERNAME,
    CACHE,
    CACHE_MAX,
    CACHE_TTL,
    FETCH_CAP,
    FUZZY_MIN,
    FUZZY_STRICT,
    HEADERS,
    INSERTED_IDS,
    LIMIT,
    SITE_URL,
    STYLE_CONTROL,
    SUPABASE_URL,
    logger,
)
from textutil import (
    _words,
    clean_title,
    get_search_tables,
    safe_query,
)
from tgapi import (
    btn,
    esc,
    send_message,
    tg,
)
from tmdb import tmdb_titles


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
