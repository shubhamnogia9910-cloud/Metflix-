"""Movie requests stored in the Supabase table `movie_requests`, admin messages and notifying requesters."""

from datetime import datetime
from datetime import timedelta
from datetime import timezone
import json
import re
import requests
import threading
import time

from config import (
    ADMIN_IDS,
    API_URL,
    HEADERS,
    PENDING_TTL,
    PROCESSING,
    REQUEST_CHAT_ID,
    REQUEST_LIMIT_PER_DAY,
    REQUEST_TTL_DAYS,
    REQ_TABLE,
    STYLE_CONTROL,
    SUPABASE_URL,
    _LAST_CLEANUP,
    _PENDING,
    logger,
)
from textutil import year_fits, clean_title, safe_query, title_variants
from tgapi import (
    autodelete_in_groups,
    btn,
    edit_markup,
    esc,
    is_group_chat,
    send_message,
    tg,
)
from library import get_all_results, parse_query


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
        found = get_all_results(p) if p else []
        if found and tmdb and tmdb.get("kind") == "m" and tmdb.get("year"):
            # 'Jailer 2 (2026)' must not make 'Jailer (2023)' look available
            found = [m for m in found if year_fits(m.get("title"), tmdb.get("title"), tmdb.get("year"))]
        if found:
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
