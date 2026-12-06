"""What the bot does with messages and button presses (search, results, requests, admin buttons)."""

import re
import threading
import time

from config import (
    ANON_ADMIN_ID,
    BOT_USERNAME,
    GROUP_COOLDOWN,
    GROUP_MAX_CHARS,
    GROUP_MAX_WORDS,
    LAST_SEARCH,
    LIMIT,
    STYLE_ACTIVE,
    STYLE_CONTROL,
    STYLE_FILE,
    STYLE_NAV,
    STYLE_PAGE,
    TMDB_OPTIONS,
    TMDB_STRICT_SIM,
    logger,
)
from textutil import clean_title, safe_query, title_variants
from tgapi import (
    app_markup,
    autodelete_in_groups,
    btn,
    check_access,
    edit_markup,
    esc,
    get_not_joined_chats,
    is_group_chat,
    join_buttons,
    send_message,
    send_photo,
    tg,
    thread_of,
)
from tmdb import (
    get_tmdb_data,
    result_caption,
    tmdb_candidates,
    tmdb_detail,
    tmdb_label,
)
from library import (
    DEFAULT_STATE,
    SORTS,
    SORT_LABEL,
    dec_state,
    enc_state,
    get_all_results,
    get_view,
    movie_label,
    parse_query,
    send_many,
    send_movie_to_user,
    suggest_titles,
)
from requests_db import clean_request_name, handle_request_action, submit_request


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
