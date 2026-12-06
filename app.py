"""
Metflix bot: entry point.
Render start command:  python app.py

The code is split into small modules (so no single file gets huge):
  config.py        settings + environment variables + shared state
  textutil.py      tiny text helpers
  tgapi.py         Telegram helpers (send / edit / delete, buttons, join check)
  tmdb.py          TMDB lookups for the chat flow
  library.py       Supabase library: search, fuzzy suggestions, filters, sending files, saving uploads
  requests_db.py   movie requests (table `movie_requests`), admin messages, notifying users
  autonotify.py    upload -> matching requests -> notify
  handlers.py      what the bot does with messages and buttons
  miniapp_auth.py  Mini App security (Telegram signature, rate limits)
  catalog.py       Mini App data (TMDB rows, details, availability)
  miniapp.py       Mini App JSON API + page routes
  (the Mini App itself is a separate Next.js site in the miniapp/ folder, hosted on Vercel)
"""

import os

from flask import Flask, request

from config import logger
from tgapi import run_bg
from autonotify import maybe_sweep, sweep_ready_requests, handle_channel_post
from handlers import handle_message, handle_callback
import miniapp

app = Flask(__name__)
miniapp.register(app)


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
# notifications are also sent, and Render stays awake, when the bot has had no other traffic.
@app.route("/tick")
def tick():
    run_bg(sweep_ready_requests)
    return "ok"


# ---------------- START APP ----------------
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
  
