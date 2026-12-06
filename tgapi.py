"""Telegram helpers: sending / editing / deleting messages, buttons, channel-join checks."""

import html
import json
import requests
import threading
import time

from config import (
    API_URL,
    BOT_USERNAME,
    CHAT_INFO,
    FORCE_CHANNEL_IDS,
    FORCE_CHANNEL_USERNAME,
    FORCE_GROUP_IDS,
    STYLE_CONTROL,
    logger,
)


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


def app_markup():
    """'Open Metflix App' button (a t.me link, so it also works inside groups)."""
    if not BOT_USERNAME:
        return None
    return {"inline_keyboard": [[btn("Open Metflix App", url=f"https://t.me/{BOT_USERNAME}?startapp",
                                     style=STYLE_CONTROL)]]}


def run_bg(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()
