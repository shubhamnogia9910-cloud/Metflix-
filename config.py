"""Settings, environment variables and the small bits of shared in-memory state."""

from dotenv import load_dotenv
import logging
import os
import re
import threading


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
# Where the Next.js Mini App is hosted (e.g. https://metflix-app.vercel.app). Comma separated.
MINIAPP_ORIGINS = [x.strip().rstrip("/") for x in (os.getenv("MINIAPP_ORIGIN") or "").split(",") if x.strip()]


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


CACHE = {}          # query -> (timestamp, [results])
AVAIL_CACHE = {}    # Mini App: (kind, tmdb id) -> (timestamp, is it in the library?)


CHAT_INFO = {}      # chat_id -> {"title":..., "username":...}


INSERTED_IDS = set()


LAST_SEARCH = {}    # user_id -> timestamp (group cooldown)


REQ_TABLE = "movie_requests"


REQUEST_TTL_DAYS = 60


PROCESSING = set()           # request keys being notified right now (double-click guard)


_LAST_CLEANUP = [0.0]


AUTO_NOTIFY_QUIET = 300          # seconds of silence after the last matching upload


PENDING_TTL = 30                 # seconds the pending-request list stays cached in RAM


YEAR_RE = re.compile(r'(?<!\d)(19\d{2}|20\d{2})(?!\d)')


ARTICLES = {"the", "a", "an"}


_PENDING = {"ts": 0.0, "keys": {}}


_SWEEP_TIMER = [None]


_SWEEP_LOCK = threading.Lock()


_LAST_SWEEP_CHECK = [0.0]
