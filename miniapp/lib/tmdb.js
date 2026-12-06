// Server-side TMDB layer (runs on Vercel, never in the browser).
//
// CACHING: every TMDB request below goes through `fetch(..., { next: { revalidate } })`, which is stored in
// Next.js's shared Data Cache. That cache is shared by ALL users and ALL phones, so however many people open
// the app, TMDB is asked for the same list only once per `revalidate` window. On top of that the API route
// sends `Cache-Control: s-maxage` so Vercel's CDN can answer repeat requests without even running this code.

const BASE = "https://api.themoviedb.org/3";
const IMG = "https://image.tmdb.org/t/p/";

// how long (seconds) each kind of answer stays fresh
export const TTL = { list: 1800, hero: 1800, detail: 21600, search: 600, discover: 1800 };

const MOVIE_GENRES = { 28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy", 80: "Crime", 99: "Documentary", 18: "Drama",
  10751: "Family", 14: "Fantasy", 36: "History", 27: "Horror", 10402: "Music", 9648: "Mystery", 10749: "Romance",
  878: "Sci-Fi", 10770: "TV Movie", 53: "Thriller", 10752: "War", 37: "Western" };
const TV_GENRES = { 10759: "Action & Adventure", 16: "Animation", 35: "Comedy", 80: "Crime", 99: "Documentary", 18: "Drama",
  10751: "Family", 10762: "Kids", 9648: "Mystery", 10763: "News", 10764: "Reality", 10765: "Sci-Fi & Fantasy",
  10766: "Soap", 10767: "Talk", 10768: "War & Politics", 37: "Western" };

export const LANG_CODES = new Set(["hi", "te", "ta", "ml", "kn", "bn", "mr", "pa", "en", "ko", "ja"]);
export const SORTS = new Set(["pop", "rate", "new"]);

// the home screen, in order. Each row is loaded by the app on its own, only when it scrolls into view.
export const ROWS = [
  { key: "top10", title: "Top 10 today", style: "top10", preset: { k: "m", sort: "pop" } },
  { key: "trending_movies", title: "Trending movies", preset: { k: "m", sort: "pop" } },
  { key: "upcoming", title: "Coming soon", style: "wide" },
  { key: "trending_tv", title: "Trending series", preset: { k: "t", sort: "pop" } },
  { key: "now_playing", title: "In cinemas now" },
  { key: "popular_hindi", title: "Popular in Hindi", preset: { k: "m", lang: "hi", sort: "pop" } },
  { key: "popular_south", title: "South Indian hits", preset: { k: "m", lang: "te", sort: "pop" } },
  { key: "malayalam", title: "Malayalam favourites", preset: { k: "m", lang: "ml", sort: "pop" } },
  { key: "top_movies", title: "Top rated of all time", preset: { k: "m", sort: "rate" } },
  { key: "popular_tv", title: "Popular series", preset: { k: "t", sort: "pop" } },
  { key: "hindi_series", title: "Hindi series", preset: { k: "t", lang: "hi", sort: "pop" } },
  { key: "kdrama", title: "K-Drama", preset: { k: "t", lang: "ko", genre: 18, sort: "pop" } },
  { key: "anime", title: "Anime", preset: { k: "t", lang: "ja", genre: 16, sort: "pop" } },
  { key: "action", title: "Action blockbusters", preset: { k: "m", genre: 28, sort: "pop" } },
  { key: "comedy", title: "Laugh out loud", preset: { k: "m", genre: 35, sort: "pop" } },
  { key: "thriller", title: "Edge-of-the-seat thrillers", preset: { k: "m", genre: 53, sort: "pop" } },
  { key: "horror", title: "Horror nights", preset: { k: "m", genre: 27, sort: "pop" } },
  { key: "scifi", title: "Sci-Fi worlds", preset: { k: "m", genre: 878, sort: "pop" } },
  { key: "romance", title: "Romance", preset: { k: "m", genre: 10749, sort: "pop" } },
  { key: "family", title: "Family & kids", preset: { k: "m", genre: 10751, sort: "pop" } },
];
const DISCOVER_ROWS = {
  popular_hindi: { k: "m", lang: "hi" }, malayalam: { k: "m", lang: "ml" }, hindi_series: { k: "t", lang: "hi" },
  kdrama: { k: "t", lang: "ko", genre: 18 }, anime: { k: "t", lang: "ja", genre: 16 },
  action: { k: "m", genre: 28 }, comedy: { k: "m", genre: 35 }, thriller: { k: "m", genre: 53 },
  horror: { k: "m", genre: 27 }, scifi: { k: "m", genre: 878 }, romance: { k: "m", genre: 10749 }, family: { k: "m", genre: 10751 },
};

// ---------------------------------------------------------------- helpers
export const today = () => new Date().toISOString().slice(0, 10);
const img = (p, size) => (typeof p === "string" && /^\/[\w.-]+$/.test(p) ? `${IMG}${size}${p}` : null);

export async function tmdbGet(path, params = {}, revalidate = TTL.list) {
  const key = process.env.TMDB_API_KEY;
  if (!key) throw new Error("TMDB_API_KEY is not set");
  const qs = new URLSearchParams({ api_key: key, language: "en-US", ...params });
  const res = await fetch(`${BASE}${path}?${qs}`, { next: { revalidate } });
  if (!res.ok) {
    const err = new Error(`TMDB ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

/** One TMDB result -> the small object the app uses everywhere (null when it is not a movie / series). */
export function norm(r, kind) {
  if (!r || typeof r !== "object" || !r.id) return null;
  if (r.media_type && r.media_type !== "movie" && r.media_type !== "tv") return null;
  const title = r.title || r.name;
  if (!title) return null;
  const k = kind || (r.media_type === "tv" ? "t" : "m");
  const when = r.release_date || r.first_air_date || "";
  const names = k === "t" ? TV_GENRES : MOVIE_GENRES;
  return {
    id: Number(r.id), k, title, year: when.slice(0, 4), date: when,
    rating: Math.round((Number(r.vote_average) || 0) * 10) / 10,
    poster: img(r.poster_path, "w342"), backdrop: img(r.backdrop_path, "w780"),
    overview: (r.overview || "").slice(0, 240), pop: Number(r.popularity) || 0,
    lang: r.original_language || "",
    genres: (r.genre_ids || []).map((g) => names[g]).filter(Boolean).slice(0, 2),
  };
}

const withPoster = (list, kind, limit = 20) =>
  (list || []).map((r) => norm(r, kind)).filter((x) => x && x.poster).slice(0, limit);

async function discover({ k = "m", genre, lang, sort = "pop", page = 1 }) {
  const tv = k === "t";
  const p = { page, include_adult: "false" };
  if (genre) p.with_genres = genre;
  if (lang) p.with_original_language = lang;
  const dateField = tv ? "first_air_date" : "primary_release_date";
  if (sort === "rate") {
    p.sort_by = "vote_average.desc";
    p["vote_count.gte"] = lang ? 100 : 300;
  } else if (sort === "new") {
    p.sort_by = `${dateField}.desc`;
    p[`${dateField}.lte`] = today();
    p["vote_count.gte"] = 3;
  } else {
    p.sort_by = "popularity.desc";
  }
  const d = await tmdbGet(tv ? "/discover/tv" : "/discover/movie", p, TTL.discover);
  return { items: withPoster(d.results, k, 40), page: Number(d.page) || page, pages: Math.min(Number(d.total_pages) || 1, 500) };
}

// ---------------------------------------------------------------- the operations the API route exposes
async function rowItems(key) {
  switch (key) {
    case "top10": return withPoster((await tmdbGet("/trending/movie/day")).results, "m", 10);
    case "trending_movies": return withPoster((await tmdbGet("/trending/movie/week")).results, "m");
    case "trending_tv": return withPoster((await tmdbGet("/trending/tv/week")).results, "t");
    case "now_playing": return withPoster((await tmdbGet("/movie/now_playing", { region: "IN" })).results, "m");
    case "top_movies": return withPoster((await tmdbGet("/movie/top_rated")).results, "m");
    case "popular_tv": return withPoster((await tmdbGet("/tv/popular")).results, "t");
    case "upcoming": {
      let items = withPoster((await tmdbGet("/movie/upcoming", { region: "IN" })).results, "m").filter((x) => x.date >= today());
      if (items.length < 6) {
        items = withPoster((await tmdbGet("/movie/upcoming")).results, "m").filter((x) => x.date >= today());
      }
      return items.sort((a, b) => (a.date < b.date ? -1 : 1));
    }
    case "popular_south": {
      const [te, ta] = await Promise.all([discover({ lang: "te" }), discover({ lang: "ta" })]);
      return [...te.items, ...ta.items].sort((a, b) => b.pop - a.pop).slice(0, 20);
    }
    default:
      if (DISCOVER_ROWS[key]) return (await discover(DISCOVER_ROWS[key])).items.slice(0, 20);
      return null;
  }
}

async function hero() {
  const d = await tmdbGet("/trending/all/day", {}, TTL.hero);
  return (d.results || []).map((r) => norm(r)).filter((x) => x && x.backdrop).slice(0, 6);
}

async function search(q) {
  const d = await tmdbGet("/search/multi", { query: q, include_adult: "false" }, TTL.search);
  return (d.results || []).map((r) => norm(r)).filter(Boolean).slice(0, 20);
}

async function detail(k, id) {
  const tv = k === "t";
  const d = await tmdbGet(`/${tv ? "tv" : "movie"}/${id}`, { append_to_response: "credits,videos,similar" }, TTL.detail);
  if (!d || !d.id) return null;
  const title = (tv ? d.name : d.title) || d.title || d.name;
  if (!title) return null;
  const when = (tv ? d.first_air_date : d.release_date) || "";
  const credits = d.credits || {};
  const makers = tv
    ? (d.created_by || []).map((p) => p.name)
    : (credits.crew || []).filter((p) => p.job === "Director").map((p) => p.name);
  const vids = ((d.videos && d.videos.results) || [])
    .filter((v) => v.site === "YouTube" && (v.type === "Trailer" || v.type === "Teaser") && /^[\w-]{6,20}$/.test(v.key || ""))
    .sort((a, b) => (a.type !== "Trailer") - (b.type !== "Trailer") || (!a.official) - (!b.official));
  return {
    id: Number(d.id), k, title, original: (tv ? d.original_name : d.original_title) || "", tagline: d.tagline || "",
    year: when.slice(0, 4), date: when, lang: d.original_language || "",
    runtime: Number(d.runtime || (d.episode_run_time || [])[0] || 0),
    genres: (d.genres || []).filter((g) => g.name).map((g) => ({ id: g.id, name: g.name })),
    rating: Math.round((Number(d.vote_average) || 0) * 10) / 10, votes: Number(d.vote_count) || 0,
    overview: d.overview || "", poster: img(d.poster_path, "w500"), backdrop: img(d.backdrop_path, "w780"),
    status: d.status || "", released: !!when && when <= today(),
    languages: (d.spoken_languages || []).map((l) => l.english_name).filter(Boolean).slice(0, 4),
    cast: (credits.cast || []).filter((c) => c.name).slice(0, 12)
      .map((c) => ({ name: c.name, role: c.character || "", photo: img(c.profile_path, "w185") })),
    makers: makers.filter(Boolean).slice(0, 3), makersLabel: tv ? "Created by" : "Director",
    trailer: vids.length ? `https://www.youtube.com/watch?v=${vids[0].key}` : null, trailerKey: vids.length ? vids[0].key : null,
    seasons: tv ? Number(d.number_of_seasons) || 0 : 0, episodes: tv ? Number(d.number_of_episodes) || 0 : 0,
    similar: withPoster(d.similar && d.similar.results, k, 12),
  };
}

const int = (v, lo, hi) => {
  const n = Number(v);
  return Number.isInteger(n) && n >= lo && n <= hi ? n : null;
};

/** Validates the query string, runs one operation. Returns { status, body, ttl }. */
export async function handleOp(q) {
  try {
    switch (q.op) {
      case "home":
        return { status: 200, ttl: TTL.hero, body: { hero: await hero(), rows: ROWS } };
      case "row": {
        if (!ROWS.some((r) => r.key === q.key)) return { status: 400, body: { error: "bad_request" } };
        const items = await rowItems(q.key);
        return items ? { status: 200, ttl: TTL.list, body: { key: q.key, items } } : { status: 400, body: { error: "bad_request" } };
      }
      case "discover": {
        const out = await discover({
          k: q.k === "t" ? "t" : "m", genre: int(q.genre, 1, 99999), lang: LANG_CODES.has(q.lang) ? q.lang : undefined,
          sort: SORTS.has(q.sort) ? q.sort : "pop", page: int(q.page, 1, 500) || 1,
        });
        return { status: 200, ttl: TTL.discover, body: out };
      }
      case "search": {
        const text = String(q.q || "").replace(/\s+/g, " ").trim().slice(0, 80);
        if (text.length < 2) return { status: 400, body: { error: "empty" } };
        return { status: 200, ttl: TTL.search, body: { query: text, items: await search(text) } };
      }
      case "detail": {
        const id = int(q.id, 1, 1e12);
        if ((q.k !== "m" && q.k !== "t") || !id) return { status: 400, body: { error: "bad_request" } };
        const info = await detail(q.k, id);
        return info ? { status: 200, ttl: TTL.detail, body: info } : { status: 404, body: { error: "not_found" } };
      }
      default:
        return { status: 400, body: { error: "bad_request" } };
    }
  } catch (e) {
    if (e && e.status === 404) return { status: 404, body: { error: "not_found" } };   // an id TMDB does not know
    console.error("tmdb error:", e && e.message);
    return { status: 502, body: { error: "tmdb" } };
  }
}
