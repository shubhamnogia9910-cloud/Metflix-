"use client";
import { useEffect, useRef, useState } from "react";
import { useNav, useUI, useSession } from "./ctx";
import {
  buzz, catalog, flask, fmtDate, isSaved, isSoon, toggleSave, useAvail, useData, useInView, useLocal,
} from "../lib/client";

// ------------------------------------------------------------------ icons + logo
const PATHS = {
  home: "M3 11l9-8 9 8M5 10v10h5v-6h4v6h5V10",
  compass: "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM16 8l-2 6-6 2 2-6 6-2z",
  search: "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM21 21l-4.3-4.3",
  user: "M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z",
  play: "M7 4.5v15l13-7.5z",
  share: "M4 12v7a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-7M16 6l-4-4-4 4M12 2v13",
  bookmark: "M6 3h12v18l-6-4-6 4z",
  check: "M5 12l5 5L20 7",
  back: "M15 5l-7 7 7 7",
  chev: "M9 5l7 7-7 7",
  download: "M12 3v12M7 10l5 5 5-5M4 21h16",
  bell: "M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9M13.7 21a2 2 0 0 1-3.4 0",
  x: "M6 6l12 12M18 6L6 18",
  plus: "M12 5v14M5 12h14",
  star: "M12 2l3 7 7 .6-5.3 4.7L18.2 22 12 18.3 5.8 22l1.5-7.7L2 9.6 9 9z",
  film: "M4 4h16v16H4zM8 4v16M16 4v16M4 9h4M4 15h4M16 9h4M16 15h4",
};

export function Icon({ name, fill = false, className = "" }) {
  return (
    <svg className={`ic${fill ? " fill" : ""} ${className}`} viewBox="0 0 24 24" aria-hidden="true">
      <path d={PATHS[name]} />
    </svg>
  );
}

export function Logo({ size = 34, tag = true }) {
  return (
    <div className="logo">
      <svg width={size} height={size} viewBox="0 0 48 48" aria-hidden="true">
        <defs>
          <linearGradient id="mfg" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stopColor="#7c3aed" />
            <stop offset="1" stopColor="#e879f9" />
          </linearGradient>
        </defs>
        <rect x="3" y="3" width="42" height="42" rx="13" fill="url(#mfg)" />
        <path d="M14 34V15l10 11 10-11v19" fill="none" stroke="#fff" strokeWidth="4.4" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      <div className="logo-t">
        <span>METFLIX</span>
        {tag && <small>PREMIUM</small>}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ images
const IMG_OK = /^https:\/\/(image\.tmdb\.org\/t\/p\/|img\.youtube\.com\/vi\/)/;
export function Img({ src, className, alt = "" }) {
  const [bad, setBad] = useState(false);
  useEffect(() => setBad(false), [src]);
  if (!src || bad || !IMG_OK.test(src)) return null;
  return (
    <img className={className} src={src} alt={alt} loading="lazy" decoding="async" referrerPolicy="no-referrer" onError={() => setBad(true)} />
  );
}

const initial = (it) => (it.title || "?").trim().charAt(0).toUpperCase();

export function Poster({ item, flag }) {
  const f = flag ? flag(item) : item.avail;
  return (
    <div className="poster" data-i={initial(item)}>
      <Img src={item.poster} />
      {f ? <span className="b-av"><Icon name="check" /></span> : isSoon(item) ? <span className="b-soon">SOON</span> : null}
      {item.rating > 0 && <span className="b-rate">★ {Number(item.rating).toFixed(1)}</span>}
    </div>
  );
}

export function openItem(nav, it) {
  if (it.k === "q") nav.go("files", { q: it.title });
  else nav.go("detail", { k: it.k, id: it.id, preview: it });
}

export function Card({ item, flag, rank = 0, wide = false }) {
  const nav = useNav();
  const open = () => { buzz(); openItem(nav, item); };
  if (wide) {
    const f = flag ? flag(item) : item.avail;
    return (
      <button className="card wide" onClick={open}>
        <div className="wide-img" data-i={initial(item)}>
          <Img src={item.backdrop || item.poster} />
          <span className="wide-date">{item.date ? fmtDate(item.date) : "Soon"}</span>
          {f && <span className="b-av"><Icon name="check" /></span>}
        </div>
        <div className="ct">{item.title}</div>
      </button>
    );
  }
  return (
    <button className={`card${rank ? " ranked" : ""}`} onClick={open}>
      {rank > 0 && <span className="rank">{rank}</span>}
      <div className="card-in">
        <Poster item={item} flag={flag} />
        <div className="ct">{item.title}</div>
        <div className="cs">{[item.year, item.k === "t" ? "Series" : ""].filter(Boolean).join(" · ")}</div>
      </div>
    </button>
  );
}

// ------------------------------------------------------------------ rows
export function SkeletonCards({ n = 6 }) {
  return Array.from({ length: n }, (_, i) => <div className="sk-card" key={i} />);
}

export function Row({ title, items, style, onAll }) {
  const flag = useAvail(items);
  return (
    <section className="row">
      <div className="row-head">
        <h3>{title}</h3>
        {onAll && <button className="all" onClick={onAll}>See all <Icon name="chev" /></button>}
      </div>
      <div className={`scroller ${style || ""}`}>
        {items.map((it, i) => (
          <Card key={`${it.k}${it.id}${i}`} item={it} flag={flag} rank={style === "top10" ? i + 1 : 0} wide={style === "wide"} />
        ))}
      </div>
    </section>
  );
}

/** A row that only loads when it scrolls into view; answers come from the shared cache first. */
export function LazyRow({ meta, loader, ttl = 900000, persist = true }) {
  const nav = useNav();
  const [ref, seen] = useInView();
  const { data, error, reload } = useData(
    `row:${meta.key}`,
    loader || (() => catalog({ op: "row", key: meta.key }).then((r) => r.items)),
    { ttl, persist, skip: !seen },
  );
  if (data && !data.length) return null;
  return (
    <div ref={ref} className="lazy">
      {data ? (
        <Row title={meta.title} items={data} style={meta.style} onAll={meta.preset ? () => nav.go("explore", { preset: meta.preset }) : null} />
      ) : (
        <section className="row">
          <div className="row-head"><h3>{meta.title}</h3></div>
          {error ? <button className="retry" onClick={reload}>Couldn't load · tap to retry</button> : <div className="scroller"><SkeletonCards /></div>}
        </section>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ hero (cinematic, swipeable, auto-advancing)
export function Hero({ items, loading }) {
  const nav = useNav();
  const flag = useAvail(items || []);
  const saved = useLocal("mylist");
  const [idx, setIdx] = useState(0);
  const box = useRef(null);
  const touched = useRef(false);

  useEffect(() => {
    if (!items || items.length < 2) return undefined;
    const t = setInterval(() => {
      const el = box.current;
      if (!el || touched.current) return;
      const next = (Math.round(el.scrollLeft / el.clientWidth) + 1) % items.length;
      el.scrollTo({ left: next * el.clientWidth, behavior: "smooth" });
    }, 5500);
    return () => clearInterval(t);
  }, [items]);

  if (loading || !items) return <div className="hero-sk" />;
  if (!items.length) return <div className="hero-sk static" />;

  return (
    <div className="hero">
      <div className="slides" ref={box} onTouchStart={() => { touched.current = true; }}
        onScroll={(e) => setIdx(Math.round(e.currentTarget.scrollLeft / e.currentTarget.clientWidth))}>
        {items.map((it, i) => (
          <div className="slide" key={`${it.k}${it.id}`}>
            <Img className="bg" src={it.backdrop} />
            <div className="shade" />
            <div className="info">
              <div className="pills">
                <span className="pill">#{i + 1} TRENDING</span>
                {it.genres.map((g) => <span className="pill ghost" key={g}>{g}</span>)}
              </div>
              <h2>{it.title}</h2>
              <div className="meta">
                {it.rating > 0 && <b>★ {it.rating.toFixed(1)}</b>}
                {it.year && <span>{it.year}</span>}
                <span>{it.k === "t" ? "Series" : "Movie"}</span>
                {flag(it) && <span className="pill green"><Icon name="check" /> In library</span>}
              </div>
              <p className="ov">{it.overview}</p>
              <div className="cta">
                <button className="btn gold" onClick={() => { buzz(); openItem(nav, it); }}><Icon name="play" fill /> Details</button>
                <button className={`btn glass${isSaved(saved, it) ? " on" : ""}`} onClick={() => { buzz(); toggleSave(it); }}>
                  <Icon name={isSaved(saved, it) ? "check" : "plus"} /> My List
                </button>
              </div>
            </div>
          </div>
        ))}
      </div>
      <div className="dots">{items.map((it, i) => <i key={it.id} className={i === idx ? "on" : ""} />)}</div>
    </div>
  );
}

// ------------------------------------------------------------------ small pieces
export function Chips({ options, value, onChange, all }) {
  return (
    <div className="chips">
      {all && <button className={`chip${value == null ? " on" : ""}`} onClick={() => onChange(null)}>{all}</button>}
      {options.map(([v, label]) => (
        <button key={v} className={`chip${value === v ? " on" : ""}`} onClick={() => onChange(all && value === v ? null : v)}>{label}</button>
      ))}
    </div>
  );
}

export function Empty({ title, text, action, onAction }) {
  return (
    <div className="empty">
      <div className="big">{title}</div>
      {text && <p>{text}</p>}
      {action && <button className="btn gold" onClick={onAction}>{action}</button>}
    </div>
  );
}

export function JoinBanner() {
  const session = useSession();
  const ui = useUI();
  if (session.joined) return null;
  return (
    <div className="banner">
      Join our channel to download files. Files download karne ke liye channel join karo.
      <div><button onClick={() => ui.showJoin(session.join)}>Join now</button></div>
    </div>
  );
}

// ------------------------------------------------------------------ files
export function FileRow({ it }) {
  const ui = useUI();
  const [st, setSt] = useState("idle");

  async function send() {
    if (st !== "idle") return;
    setSt("busy");
    try {
      const r = await flask("send", { mid: it.mid, cid: it.cid });
      if (r.status === "sent") { setSt("sent"); buzz("ok"); ui.toast("Sent to your Telegram chat ✅ · Chat me bhej diya"); return; }
      setSt("idle");
      if (r.status === "join") ui.showJoin(r.join);
      else if (r.status === "failed") ui.showStart("send");
      else ui.toast("This file is no longer available.");
    } catch (e) {
      setSt("idle");
      ui.fail(e);
    }
  }

  return (
    <div className="file" onClick={send}>
      <div className="badge">{it.size || "—"}</div>
      <div className="info">
        <div className="name">{it.name}</div>
        <div className="tags">{[...(it.quality || []), ...(it.langs || [])].map((t) => <span className="tag" key={t}>{t}</span>)}</div>
      </div>
      <button className={`send${st === "sent" ? " ok" : ""}`} disabled={st === "busy"}>
        {st === "busy" ? "…" : st === "sent" ? "Sent ✓" : "Send"}
      </button>
    </div>
  );
}

const SORT_NAMES = { b: "Best match", l: "Biggest", s: "Smallest", q: "Best quality" };
const SORT_ORDER = ["b", "l", "s", "q"];

/** Quality / language chips, sort, the file rows and "Load more" for one payload from the bot's server. */
export function FileList({ data, onFilter, onMore, busy }) {
  const qualities = data.qualities || [];
  const langs = data.langs || [];
  return (
    <div>
      {qualities.length > 1 && (
        <Chips all="All quality" options={qualities.map((q) => [q, q])} value={data.quality || null}
          onChange={(v) => onFilter({ quality: v, lang: data.lang, sort: data.sort })} />
      )}
      {langs.length > 1 && (
        <Chips all="All languages" options={langs.map((l) => [l, l])} value={data.lang || null}
          onChange={(v) => onFilter({ quality: data.quality, lang: v, sort: data.sort })} />
      )}
      <div className="chips">
        <button className="chip sort"
          onClick={() => onFilter({ quality: data.quality, lang: data.lang, sort: SORT_ORDER[(SORT_ORDER.indexOf(data.sort) + 1) % 4] })}>
          Sort: {SORT_NAMES[data.sort] || "Best match"}
        </button>
      </div>
      <div className="count">{data.total} file{data.total === 1 ? "" : "s"}{data.note ? " · filters removed" : ""}</div>
      {data.items.map((it) => <FileRow key={`${it.cid}:${it.mid}`} it={it} />)}
      {data.items.length < data.total && (
        <button className="btn ghost block" disabled={busy} onClick={onMore}>Load more</button>
      )}
    </div>
  );
}
