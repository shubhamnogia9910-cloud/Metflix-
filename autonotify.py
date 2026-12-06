"""Auto-notify: an uploaded file that matches a request tells the requesters by itself."""

from datetime import datetime
from datetime import timedelta
from datetime import timezone
import re
import threading
import time

from config import (
    AVAIL_CACHE,
    ARTICLES,
    AUTO_NOTIFY_QUIET,
    CACHE,
    PROCESSING,
    REQ_TABLE,
    STORAGE_CHANNELS,
    YEAR_RE,
    _LAST_SWEEP_CHECK,
    _SWEEP_LOCK,
    _SWEEP_TIMER,
    logger,
)
from textutil import clean_title
from tgapi import run_bg
from library import insert_movie
from requests_db import (
    finish_request,
    get_pending_requests,
    sb_patch,
    sb_select,
)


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
            AVAIL_CACHE.clear()                 # ...and stale 'in library?' badges in the Mini App
            run_bg(on_new_upload, title)
