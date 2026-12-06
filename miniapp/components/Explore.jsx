"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useUI } from "./ctx";
import { Card, Chips, Empty, SkeletonCards } from "./ui";
import { LANG_OPTS, MOVIE_GENRES, SORT_OPTS, TV_GENRES, catalog, load, useAvail } from "../lib/client";

const DEFAULT = { k: "m", genre: null, lang: null, sort: "pop" };
let REMEMBERED = DEFAULT; // the filters survive leaving and coming back

export default function Explore({ params }) {
  const ui = useUI();
  const [f, setF] = useState(() => {
    if (params.preset) REMEMBERED = { ...DEFAULT, ...params.preset };
    return REMEMBERED;
  });
  const [items, setItems] = useState([]);
  const [page, setPage] = useState(0);
  const [pages, setPages] = useState(1);
  const [busy, setBusy] = useState(true);
  const [err, setErr] = useState(false);
  const seq = useRef(0);
  const sentinel = useRef(null);
  const flag = useAvail(items);

  const run = useCallback((filters, want) => {
    const my = ++seq.current;
    setBusy(true);
    setErr(false);
    const key = `disc:${filters.k}:${filters.genre}:${filters.lang}:${filters.sort}:${want}`;
    load(key, () => catalog({ op: "discover", ...filters, page: want }), { ttl: 900000 })
      .then((d) => {
        if (my !== seq.current) return;
        setItems((cur) => (want === 1 ? d.items : [...cur, ...d.items]));
        setPage(d.page);
        setPages(d.pages);
        setBusy(false);
      })
      .catch((e) => { if (my === seq.current) { setBusy(false); setErr(true); ui.fail(e); } });
  }, [ui]);

  useEffect(() => {
    setItems([]); setPage(0); setPages(1);
    run(f, 1);
  }, [f.k, f.genre, f.lang, f.sort]);

  useEffect(() => {
    const el = sentinel.current;
    if (!el || busy || err || page === 0 || page >= pages || typeof IntersectionObserver === "undefined") return undefined;
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) run(f, page + 1); }, { rootMargin: "500px" });
    io.observe(el);
    return () => io.disconnect();
  }, [page, pages, busy, err, f]);

  const change = (patch) => { REMEMBERED = { ...f, ...patch }; setF(REMEMBERED); };

  return (
    <div className="pad">
      <h2 className="ptitle">Explore</h2>
      <div className="seg">
        <button className={f.k === "m" ? "on" : ""} onClick={() => f.k !== "m" && change({ k: "m", genre: null })}>Movies</button>
        <button className={f.k === "t" ? "on" : ""} onClick={() => f.k !== "t" && change({ k: "t", genre: null })}>Series</button>
      </div>
      <Chips all="All genres" options={f.k === "t" ? TV_GENRES : MOVIE_GENRES} value={f.genre} onChange={(v) => change({ genre: v })} />
      <Chips all="Any language" options={LANG_OPTS} value={f.lang} onChange={(v) => change({ lang: v })} />
      <Chips options={SORT_OPTS} value={f.sort} onChange={(v) => change({ sort: v || "pop" })} />
      <div className="grid">
        {items.map((it, i) => <Card key={`${it.k}${it.id}${i}`} item={it} flag={flag} />)}
        {busy && <SkeletonCards n={items.length ? 3 : 9} />}
      </div>
      {!busy && !items.length && <Empty title="Nothing here" text="Try another genre or language. Koi aur filter try karo." />}
      {err && <button className="retry" onClick={() => run(f, page + 1)}>Couldn't load · tap to retry</button>}
      <div className="foot" ref={sentinel}>{!busy && page > 0 && page >= pages ? "That's everything" : ""}</div>
    </div>
  );
}
