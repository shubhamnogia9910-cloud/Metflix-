"""Mini App security: Telegram initData verification, per-user rate limits, the JSON API decorator."""

from urllib.parse import parse_qsl
import functools
import hashlib
import hmac
import json
import re
import time

from flask import jsonify, request

from config import BOT_TOKEN, logger


INITDATA_MAX_AGE = 86400          # an app session is valid for a day


RATE_LIMITS = {                   # per user: (max calls, per seconds)
    "init": (20, 60), "row": (20, 60), "avail": (120, 60), "detail": (60, 60), "files": (60, 60),
    "filesearch": (60, 60), "send": (12, 60), "request": (6, 60), "requests": (20, 60),
}


_RATE = {}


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
