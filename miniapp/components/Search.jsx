"use client";
import { useEffect, useRef, useState } from "react";
import { useNav, useUI } from "./ctx";
import { Chips, Empty, FileList, Icon, Img, JoinBanner, openItem } from "./ui";
import { catalog, flask, isSoon, pushSearch, useAvail, useData, useLocal } from "../lib/client";

function ListItem({ it, flag }) {
  const nav = useNav();
  const f = flag(it);
  return (
    <button className="li" onClick={() => openItem(nav, it)}>
      <div className="thumb" data-i={(it.title || "?").trim().charAt(0).toUpperCase()}><Img src={it.poster} /></div>
      <div className="li-info">
        <div className="li-t">{it.title}</div>
        <div className="li-s">{[it.year, it.k === "t" ? "Series" : "Movie", it.rating > 0 ? `★ ${it.rating.toFixed(1)}` : ""].filter(Boolean).join(" · ")}</div>
      </div>
      {f ? <span className="pill green"><Icon name="check" /> In library</span> : isSoon(it) ? <span className="pill blue">Soon</span> : <span className="pill ghost">Request</span>}
    </button>
  );
}

export default function Search({ params }) {
  const nav = useNav();
  const ui = useUI();
  const searches = useLocal("searches");
  const [q, setQ] = useState(params.q || "");
  const [term, setTerm] = useState((params.q || "").trim());
  const timer = useRef(null);
  const input = useRef(null);
  const active = term.length >= 2;

  useEffect(() => { if (!params.q && input.current) input.current.focus(); }, []);

  const tm = useData(active ? `s:${term.toLowerCase()}` : null, () => catalog({ op: "search", q: term }), { ttl: 600000 });
  const lib = useData(active ? `fs:${term.toLowerCase()}` : null, () => flask("filesearch", { q: term, offset: 0 }), { ttl: 120000 });
  const home = useData("home", () => catalog({ op: "home" }), { ttl: 600000, persist: true });
  const items = active && tm.data ? tm.data.items : [];
  const flag = useAvail(items);
  const filesTotal = active && lib.data ? lib.data.total : 0;

  useEffect(() => { if (active && tm.data && (tm.data.items.length || filesTotal)) pushSearch(term); }, [tm.data, lib.data]);

  const onChange = (v) => {
    setQ(v);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setTerm(v.trim()), 400);
  };
  const pick = (v) => { setQ(v); setTerm(v.trim()); };
  const loading = active && (tm.loading || lib.loading);
  const empty = active && !loading && !items.length && !filesTotal;
  const trending = home.data ? home.data.hero.map((h) => h.title) : [];

  return (
    <div className="pad">
      <h2 className="ptitle">Search</h2>
      <div className="searchbar">
        <Icon name="search" />
        <input ref={input} type="search" value={q} placeholder="Movies, series, actors…" maxLength={80} autoComplete="off"
          onChange={(e) => onChange(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") { clearTimeout(timer.current); setTerm(q.trim()); e.currentTarget.blur(); } }} />
        {q && <button className="x" aria-label="Clear" onClick={() => pick("")}><Icon name="x" /></button>}
      </div>
      <JoinBanner />

      {!active && (
        <>
          {searches.length > 0 && <><div className="sec-h">Recent searches</div><Chips options={searches.map((s) => [s, s])} value={null} onChange={pick} /></>}
          {trending.length > 0 && <><div className="sec-h">Trending now</div><Chips options={trending.map((s) => [s, s])} value={null} onChange={pick} /></>}
        </>
      )}

      {loading && <div>{[0, 1, 2, 3].map((i) => <div className="sk" key={i} />)}</div>}

      {active && !loading && tm.data && tm.data.items.length > 0 && items.map((it) => <ListItem key={`${it.k}${it.id}`} it={it} flag={flag} />)}

      {active && !loading && filesTotal > 0 && (
        <button className="filebar" onClick={() => nav.go("files", { q: term })}>
          <Icon name="film" />
          <span><b>{filesTotal}</b> files match “{term}” in the library</span>
          <Icon name="chev" />
        </button>
      )}

      {empty && (
        <>
          <Empty title={`No results for “${term}”`} text="Check the spelling, or request it. Spelling check karo ya request karo." />
          {lib.data && lib.data.suggest && lib.data.suggest.length > 0 && (
            <><div className="sec-h">Did you mean</div><Chips options={lib.data.suggest.map((s) => [s, s])} value={null} onChange={pick} /></>
          )}
          <button className="btn gold block" onClick={() => ui.request({ name: term })}><Icon name="bell" /> Request “{term}”</button>
        </>
      )}
      {active && tm.error && !tm.data && <div className="banner">Catalog is offline right now, showing library files only.</div>}
    </div>
  );
}

/** Typed search straight through the library's files. */
export function FilesPage({ params }) {
  const nav = useNav();
  const ui = useUI();
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(true);
  const [f, setF] = useState({ quality: null, lang: null, sort: "b" });

  const fetchIt = (filters, append, have) => {
    setBusy(true);
    flask("filesearch", { q: params.q, ...filters, offset: append ? have : 0 })
      .then((r) => { setData((prev) => (append && prev ? { ...r, items: [...prev.items, ...r.items] } : r)); setBusy(false); })
      .catch((e) => { setBusy(false); ui.fail(e); });
  };
  useEffect(() => { fetchIt(f, false, 0); }, []);

  return (
    <div className="pad">
      <div className="back-row"><button className="ibtn" onClick={nav.back} aria-label="Back"><Icon name="back" /></button><h2 className="ptitle">Files</h2></div>
      <div className="sec-h">“{params.q}”</div>
      {!data && busy && [0, 1, 2, 3].map((i) => <div className="sk" key={i} />)}
      {data && data.items.length > 0 && (
        <FileList data={data} busy={busy} onFilter={(nf) => { setF(nf); fetchIt(nf, false, 0); }} onMore={() => fetchIt(f, true, data.items.length)} />
      )}
      {data && !data.items.length && <Empty title="No files found" text="This isn't in the library yet. Library me nahi mili." />}
    </div>
  );
}
