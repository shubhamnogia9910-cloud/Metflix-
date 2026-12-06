// Browser-side helpers for the Mini App: Telegram, API calls, caching, availability, local lists.
import { useEffect, useRef, useState, useSyncExternalStore } from "react";

export const API = (process.env.NEXT_PUBLIC_API_URL || "").replace(/\/$/, "");
export const IMG = "https://image.tmdb.org/t/p/";

// ------------------------------------------------------------------ Telegram
export const tg = () => (typeof window !== "undefined" && window.Telegram && window.Telegram.WebApp) || null;
export const initData = () => (tg() && tg().initData) || "";

export function buzz(kind) {
  try {
    if (kind === "ok") tg().HapticFeedback.notificationOccurred("success");
    else tg().HapticFeedback.impactOccurred("light");
  } catch (e) { /* not inside Telegram */ }
}

const LINK_OK = /^https:\/\/(t\.me\/[\w/?=&%.+-]+|www\.youtube\.com\/watch\?v=[\w-]{6,20})$/;
export function openLink(url) {
  if (!LINK_OK.test(url || "")) return;
  const t = tg();
  if (/^https:\/\/t\.me\//.test(url) && t && t.openTelegramLink) t.openTelegramLink(url);
  else if (t && t.openLink) t.openLink(url);
  else window.open(url, "_blank", "noopener");
}

export function shareLink(item, bot) {
  const link = `https://t.me/${bot}?startapp=${item.k}${item.id}`;
  const text = `${item.title}${item.year ? ` (${item.year})` : ""} on Metflix`;
  openLink(`https://t.me/share/url?url=${encodeURIComponent(link)}&text=${encodeURIComponent(text)}`);
}

// ------------------------------------------------------------------ talking to the servers
function fail(res, data) {
  const e = new Error((data && data.error) || "error");
  e.code = res.status;
  e.data = data;
  return e;
}

/** The bot's own server (Render): library, files, requests. Every call carries Telegram's signed initData. */
export async function flask(path, body = {}) {
  const res = await fetch(`${API}/api/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...body, initData: initData() }),
  });
  let data = {};
  try { data = await res.json(); } catch (e) { /* empty body */ }
  if (!res.ok) throw fail(res, data);
  return data;
}

/** This site's own cached TMDB route (Vercel). Public data, no login needed. */
export async function catalog(params) {
  const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== ""));
  const res = await fetch(`/api/tmdb?${qs}`);
  let data = {};
  try { data = await res.json(); } catch (e) { /* empty body */ }
  if (!res.ok) throw fail(res, data);
  return data;
}

// ------------------------------------------------------------------ cache: memory + localStorage + stale-while-revalidate
//  * memory   : instant, lives while the app is open
//  * persist  : localStorage, so the next time the app opens it paints immediately from the last answer
//  * the answer is refreshed in the background once it is older than `ttl` (the screen never waits for it)
const mem = new Map();
const inflight = new Map();
const LS = "mf_c_";

export function peek(key, persist) {
  const m = mem.get(key);
  if (m) return m;
  if (persist) {
    try {
      const raw = localStorage.getItem(LS + key);
      if (raw) {
        const e = JSON.parse(raw);
        mem.set(key, e);
        return e;
      }
    } catch (e) { /* storage blocked */ }
  }
  return null;
}

export function put(key, value, persist) {
  const e = { t: Date.now(), v: value };
  mem.set(key, e);
  if (persist) {
    try { localStorage.setItem(LS + key, JSON.stringify(e)); } catch (err) { /* storage full / blocked */ }
  }
}

export function forget(prefix) {
  [...mem.keys()].filter((k) => k.startsWith(prefix)).forEach((k) => mem.delete(k));
  try {
    Object.keys(localStorage).filter((k) => k.startsWith(LS + prefix)).forEach((k) => localStorage.removeItem(k));
  } catch (e) { /* ignore */ }
}

export function load(key, loader, { ttl = 300000, persist = false, force = false } = {}) {
  const e = peek(key, persist);
  if (e && !force && Date.now() - e.t < ttl) return Promise.resolve(e.v);
  if (inflight.has(key)) return inflight.get(key);
  const p = loader()
    .then((v) => { put(key, v, persist); return v; })
    .finally(() => inflight.delete(key));
  inflight.set(key, p);
  return p;
}

/** { data, error, loading, reload }. Shows the cached answer at once (even a stale one) and refreshes it if needed. */
export function useData(key, loader, { ttl = 300000, persist = false, skip = false } = {}) {
  const [tick, setTick] = useState(0);
  const loaderRef = useRef(loader);
  loaderRef.current = loader;
  const [state, setState] = useState(() => {
    const e = key ? peek(key, persist) : null;
    return { data: e ? e.v : null, error: null, loading: !!key && !e && !skip };
  });

  useEffect(() => {
    if (!key) return undefined;
    let dead = false;
    const e = peek(key, persist);
    setState((s) => (e ? { data: e.v, error: null, loading: false } : { data: null, error: null, loading: !skip }));
    if (skip) return undefined;
    if (e && tick === 0 && Date.now() - e.t < ttl) return undefined;
    load(key, () => loaderRef.current(), { ttl, persist, force: tick > 0 })
      .then((v) => { if (!dead) setState({ data: v, error: null, loading: false }); })
      .catch((err) => { if (!dead) setState((s) => ({ data: s.data, error: err, loading: false })); });
    return () => { dead = true; };
  }, [key, skip, tick]);

  return { ...state, reload: () => setTick((t) => t + 1) };
}

export function useInView(margin = "300px") {
  const ref = useRef(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || seen) return undefined;
    if (typeof IntersectionObserver === "undefined") { setSeen(true); return undefined; }
    const io = new IntersectionObserver((es) => {
      if (es.some((x) => x.isIntersecting)) { setSeen(true); io.disconnect(); }
    }, { rootMargin: margin });
    io.observe(el);
    return () => io.disconnect();
  }, [seen]);
  return [ref, seen];
}

// ------------------------------------------------------------------ "is it in our library?" for the posters on screen
// Posters from every row are collected for a moment and sent to the bot's server in ONE request.
const AV = new Map();
const AV_FAIL = new Map();
const AV_PENDING = new Set(); // asked, answer not back yet: never ask twice
const avSubs = new Set();
let avVersion = 0;
let avQueue = new Map();
let avTimer = null;
const avKey = (it) => `${it.k}:${it.id}`;
const avBump = () => { avVersion += 1; avSubs.forEach((f) => f()); };

export function seedAvail(items) {
  let changed = false;
  (items || []).forEach((it) => {
    if (it.avail !== undefined && AV.get(avKey(it)) !== it.avail) { AV.set(avKey(it), it.avail); changed = true; }
  });
  if (changed) avBump();
}

async function flushAvail() {
  avTimer = null;
  const batch = [...avQueue.values()];
  avQueue = new Map();
  batch.forEach((c) => AV_PENDING.add(avKey(c)));
  for (let i = 0; i < batch.length; i += 60) {
    const chunk = batch.slice(i, i + 60);
    try {
      const r = await flask("avail", { items: chunk });
      Object.entries(r.flags || {}).forEach(([k, v]) => AV.set(k, !!v));
    } catch (e) {
      chunk.forEach((c) => AV_FAIL.set(avKey(c), Date.now()));
    }
    chunk.forEach((c) => AV_PENDING.delete(avKey(c)));
  }
  avBump();
}

export function requestAvail(items) {
  let any = false;
  (items || []).forEach((it) => {
    if ((it.k !== "m" && it.k !== "t") || !it.id) return;
    const k = avKey(it);
    if (AV.has(k) || avQueue.has(k) || AV_PENDING.has(k) || Date.now() - (AV_FAIL.get(k) || 0) < 60000) return;
    avQueue.set(k, { k: it.k, id: it.id, title: it.title, year: it.year || "" });
    any = true;
  });
  if (any && !avTimer) avTimer = setTimeout(flushAvail, 120);
}

/** Returns flag(item) -> true | false | undefined (unknown yet) and asks the server about the items it has not seen. */
export function useAvail(items) {
  useSyncExternalStore((cb) => { avSubs.add(cb); return () => avSubs.delete(cb); }, () => avVersion, () => 0);
  useEffect(() => { if (items && items.length) { seedAvail(items); requestAvail(items); } }, [items]);
  return (it) => (it.avail !== undefined ? it.avail : AV.get(avKey(it)));
}

// ------------------------------------------------------------------ My List / recently viewed / recent searches
// Stored in Telegram CloudStorage (follows the user across devices) or localStorage; never on our servers.
const LOCAL = { mylist: [], recent: [], searches: [] };
const LIMITS = { mylist: 40, recent: 20, searches: 8 };
const lSubs = new Set();
let lVersion = 0;
const lBump = () => { lVersion += 1; lSubs.forEach((f) => f()); };
const cloud = () => {
  const t = tg();
  return t && t.CloudStorage && t.isVersionAtLeast && t.isVersionAtLeast("6.9") ? t.CloudStorage : null;
};
const parse = (v) => { try { return v ? JSON.parse(v) : null; } catch (e) { return null; } };

export function loadLocal() {
  return Promise.all(Object.keys(LOCAL).map((key) => new Promise((resolve) => {
    const c = cloud();
    if (c) { c.getItem(key, (err, v) => resolve([key, parse(v)])); return; }
    try { resolve([key, parse(localStorage.getItem(`mf_${key}`))]); } catch (e) { resolve([key, null]); }
  }))).then((pairs) => {
    pairs.forEach(([k, v]) => { if (Array.isArray(v)) LOCAL[k] = v; });
    lBump();
  });
}

function saveLocal(key) {
  LOCAL[key] = LOCAL[key].slice(0, LIMITS[key]);
  const s = JSON.stringify(LOCAL[key]);
  const c = cloud();
  if (c) { c.setItem(key, s, () => {}); } else { try { localStorage.setItem(`mf_${key}`, s); } catch (e) { /* ignore */ } }
  lBump();
}

export function useLocal(key) {
  useSyncExternalStore((cb) => { lSubs.add(cb); return () => lSubs.delete(cb); }, () => lVersion, () => 0);
  return LOCAL[key];
}

const POSTER_RE = /^https:\/\/image\.tmdb\.org\/t\/p\/w\d+/;
export const compact = (it) => ({ k: it.k, i: it.id, t: (it.title || "").slice(0, 60), p: (it.poster || "").replace(POSTER_RE, ""), y: it.year || "" });
export const expand = (c) => ({ k: c.k, id: c.i, title: c.t, year: c.y, poster: c.p ? `${IMG}w342${c.p}` : null, rating: 0, date: "" });

export const isSaved = (list, it) => list.some((c) => c.k === it.k && c.i === it.id);

export function toggleSave(it) {
  const had = isSaved(LOCAL.mylist, it);
  LOCAL.mylist = had ? LOCAL.mylist.filter((c) => !(c.k === it.k && c.i === it.id)) : [compact(it), ...LOCAL.mylist];
  saveLocal("mylist");
  return !had;
}

export function pushRecent(it) {
  LOCAL.recent = [compact(it), ...LOCAL.recent.filter((c) => !(c.k === it.k && c.i === it.id))];
  saveLocal("recent");
}

export function pushSearch(q) {
  LOCAL.searches = [q, ...LOCAL.searches.filter((s) => s.toLowerCase() !== q.toLowerCase())];
  saveLocal("searches");
}

export function clearLocal(key) {
  LOCAL[key] = [];
  saveLocal(key);
}

// ------------------------------------------------------------------ formatting + constants
export const fmtRuntime = (m) => (!m ? "" : m >= 60 ? `${Math.floor(m / 60)}h ${m % 60 ? `${m % 60}m` : ""}`.trim() : `${m}m`);
export const fmtDate = (s) => {
  if (!s) return "";
  const d = new Date(`${s}T00:00:00Z`);
  return Number.isNaN(d.getTime()) ? s : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
};
export const isSoon = (it) => !!it.date && it.date > new Date().toISOString().slice(0, 10);

export const MOVIE_GENRES = [[28, "Action"], [12, "Adventure"], [16, "Animation"], [35, "Comedy"], [80, "Crime"], [99, "Documentary"],
  [18, "Drama"], [10751, "Family"], [14, "Fantasy"], [36, "History"], [27, "Horror"], [10402, "Music"], [9648, "Mystery"],
  [10749, "Romance"], [878, "Sci-Fi"], [53, "Thriller"], [10752, "War"]];
export const TV_GENRES = [[10759, "Action & Adventure"], [16, "Animation"], [35, "Comedy"], [80, "Crime"], [99, "Documentary"],
  [18, "Drama"], [10751, "Family"], [9648, "Mystery"], [10765, "Sci-Fi & Fantasy"], [10768, "War & Politics"], [10764, "Reality"], [10762, "Kids"]];
export const LANG_OPTS = [["hi", "Hindi"], ["te", "Telugu"], ["ta", "Tamil"], ["ml", "Malayalam"], ["kn", "Kannada"], ["bn", "Bengali"],
  ["mr", "Marathi"], ["pa", "Punjabi"], ["en", "English"], ["ko", "Korean"], ["ja", "Japanese"]];
export const SORT_OPTS = [["pop", "Popular"], ["rate", "Top rated"], ["new", "Newest"]];
