"use client";
import { useEffect, useState } from "react";
import { useNav, useSession, useUI } from "./ctx";
import { Chips, Empty, FileList, Icon, Img, Poster, Row } from "./ui";
import {
  buzz, catalog, flask, fmtDate, fmtRuntime, forget, isSaved, openLink, pushRecent, shareLink, toggleSave, useData, useLocal,
} from "../lib/client";

function Ring({ value }) {
  const pct = Math.max(0, Math.min(10, value)) * 10;
  const c = 2 * Math.PI * 18;
  return (
    <div className="ring" title="TMDB rating">
      <svg viewBox="0 0 44 44" width="46" height="46" aria-hidden="true">
        <defs>
          <linearGradient id="rg" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stopColor="#a78bfa" />
            <stop offset="1" stopColor="#f0abfc" />
          </linearGradient>
        </defs>
        <circle cx="22" cy="22" r="18" fill="none" stroke="#2a1f45" strokeWidth="4" />
        <circle cx="22" cy="22" r="18" fill="none" stroke="url(#rg)" strokeWidth="4" strokeLinecap="round"
          strokeDasharray={`${(c * pct) / 100} ${c}`} transform="rotate(-90 22 22)" />
      </svg>
      <b>{value > 0 ? value.toFixed(1) : "–"}</b>
    </div>
  );
}

export default function Detail({ params }) {
  const { k, id, preview } = params;
  const nav = useNav();
  const ui = useUI();
  const session = useSession();
  const saved = useLocal("mylist");
  const tmdb = useData(`d:${k}${id}`, () => catalog({ op: "detail", k, id }), { ttl: 3600000, persist: true });
  const lib = useData(`lib:${k}${id}`, () => flask("library", { kind: k, id }), { ttl: 60000 });
  const [files, setFiles] = useState(null);
  const [fbusy, setFbusy] = useState(false);
  const [req, setReq] = useState(null);
  const [reqBusy, setReqBusy] = useState(false);
  const [more, setMore] = useState(false);

  const full = tmdb.data;
  const info = full || preview || null;

  useEffect(() => { if (full) pushRecent(full); }, [full]);
  useEffect(() => { if (lib.data) setFiles(lib.data.files); }, [lib.data]);

  if (!info) {
    return (
      <div className="detail">
        <div className="d-hero"><div className="d-top"><button onClick={nav.back} aria-label="Back"><Icon name="back" /></button></div></div>
        <div className="d-body">
          {tmdb.error ? <Empty title="Couldn't load this title" text="Please try again. Dobara try karo." action="Retry" onAction={tmdb.reload} /> : <div className="sk" />}
        </div>
      </div>
    );
  }

  const inLib = !!(lib.data && lib.data.in_library);
  const requested = req ? req.requested : !!(lib.data && lib.data.requested);
  const waiting = req ? req.waiting : lib.data ? lib.data.waiting : 0;
  const isSavedNow = isSaved(saved, info);

  const fetchFiles = (filters, append) => {
    setFbusy(true);
    flask("files", { kind: k, id, ...filters, offset: append && files ? files.items.length : 0 })
      .then((r) => { setFiles((prev) => (append && prev ? { ...r, items: [...prev.items, ...r.items] } : r)); setFbusy(false); })
      .catch((e) => { setFbusy(false); ui.fail(e); });
  };

  async function onRequest() {
    setReqBusy(true);
    const r = await ui.request({ kind: k, id });
    setReqBusy(false);
    if (!r) return;
    if (r.status === "ok" || r.status === "already") setReq({ requested: true, waiting: r.count || waiting + 1 });
    else if (r.status === "available") { forget(`lib:${k}${id}`); lib.reload(); }
  }

  const meta = [info.year, info.k === "t" ? "Series" : "Movie", full && fmtRuntime(info.runtime), full && info.k === "t" && info.seasons ? `${info.seasons} season${info.seasons > 1 ? "s" : ""}` : ""].filter(Boolean);

  return (
    <div className="detail">
      <div className="d-hero">
        <Img src={info.backdrop || info.poster} />
        <div className="shade" />
        <div className="d-top">
          <button onClick={() => { buzz(); nav.back(); }} aria-label="Back"><Icon name="back" /></button>
          <button onClick={() => shareLink(info, session.bot)} aria-label="Share"><Icon name="share" /></button>
        </div>
      </div>

      <div className="d-body">
        <div className="d-head">
          <Poster item={{ ...info, rating: 0, avail: undefined }} />
          <div className="d-title">
            <h1>{info.title}</h1>
            {full && info.tagline && <div className="tag-l">{info.tagline}</div>}
            <div className="d-meta">
              {full && <Ring value={info.rating} />}
              <span>{meta.join(" · ")}</span>
            </div>
          </div>
        </div>

        {full && info.genres.length > 0 && (
          <Chips options={info.genres.map((g) => [g.id, g.name])} value={null}
            onChange={(gid) => nav.go("explore", { preset: { k, genre: gid, sort: "pop" } })} />
        )}

        <div className="d-actions">
          {inLib ? (
            <button className="btn gold grow" onClick={() => { const el = document.getElementById("files"); if (el) el.scrollIntoView({ behavior: "smooth", block: "start" }); }}>
              <Icon name="download" /> Get files
            </button>
          ) : requested ? (
            <button className="btn done grow" disabled><Icon name="check" /> Requested{waiting > 1 ? ` · ${waiting} waiting` : ""}</button>
          ) : (
            <button className="btn gold grow" disabled={reqBusy || lib.loading} onClick={onRequest}>
              <Icon name="bell" /> {full && !info.released ? "Notify me" : "Request this"}
            </button>
          )}
          {full && info.trailer && <button className="ibtn" aria-label="Trailer" onClick={() => openLink(info.trailer)}><Icon name="play" fill /></button>}
          <button className={`ibtn${isSavedNow ? " on" : ""}`} aria-label="My List" onClick={() => { buzz(); const on = toggleSave(info); ui.toast(on ? "Added to My List" : "Removed from My List"); }}>
            <Icon name="bookmark" fill={isSavedNow} />
          </button>
        </div>

        {!full && !tmdb.error && <div className="d-sec"><div className="sk" /><div className="sk" /></div>}
        {tmdb.error && !full && <div className="banner">Couldn't load all details. Please try again.</div>}

        {full && info.overview && (
          <section className="d-sec">
            <h3 className="sh">Storyline</h3>
            <p className={`ovt${more ? "" : " clamp"}`}>{info.overview}</p>
            {info.overview.length > 180 && <button className="more" onClick={() => setMore(!more)}>{more ? "Show less" : "Read more"}</button>}
          </section>
        )}

        <section className="d-sec" id="files">
          {lib.loading && !lib.data && <div className="sk" />}
          {inLib && files && (
            <>
              <h3 className="sh">Files <span className="pill green">In library</span></h3>
              <FileList data={files} busy={fbusy}
                onFilter={(f) => fetchFiles(f, false)} onMore={() => fetchFiles({ quality: files.quality, lang: files.lang, sort: files.sort }, true)} />
            </>
          )}
          {lib.data && !inLib && (
            <div className="notlib">
              <b>Not in the library yet</b>
              <span>{requested ? "We'll message you here the moment it's added. Add hote hi bata denge."
                : full && !info.released ? "Releases on " + fmtDate(info.date) + ". Tap “Notify me” and we'll tell you when it's added."
                  : "Request it and we'll tell you when it's added. Request karo, add hote hi bata denge."}</span>
              {waiting > 0 && <span className="pill blue">{waiting} waiting</span>}
            </div>
          )}
          {lib.error && !lib.data && <button className="retry" onClick={lib.reload}>Couldn't check the library · tap to retry</button>}
        </section>

        {full && info.trailerKey && (
          <section className="d-sec">
            <h3 className="sh">Trailer</h3>
            <button className="trailer" onClick={() => openLink(info.trailer)}>
              <Img src={`https://img.youtube.com/vi/${info.trailerKey}/hqdefault.jpg`} />
              <span className="play"><Icon name="play" fill /></span>
            </button>
          </section>
        )}

        {full && info.cast.length > 0 && (
          <section className="d-sec">
            <h3 className="sh">Cast</h3>
            <div className="cast">
              {info.cast.map((p, i) => (
                <div className="person" key={i}>
                  <div className="face" data-i={p.name.charAt(0)}><Img src={p.photo} /></div>
                  <div className="pn">{p.name}</div>
                  <div className="pr">{p.role}</div>
                </div>
              ))}
            </div>
          </section>
        )}

        {full && (
          <section className="d-sec">
            <h3 className="sh">Details</h3>
            <div className="facts">
              {info.status && <div className="fact"><small>Status</small><span>{info.status}</span></div>}
              {info.date && <div className="fact"><small>{info.released ? "Released" : "Releases"}</small><span>{fmtDate(info.date)}</span></div>}
              {info.makers.length > 0 && <div className="fact"><small>{info.makersLabel}</small><span>{info.makers.join(", ")}</span></div>}
              {info.languages.length > 0 && <div className="fact"><small>Languages</small><span>{info.languages.join(", ")}</span></div>}
              {info.k === "t" && info.episodes > 0 && <div className="fact"><small>Episodes</small><span>{info.episodes}</span></div>}
              {info.votes > 0 && <div className="fact"><small>TMDB votes</small><span>{info.votes.toLocaleString("en-IN")}</span></div>}
            </div>
          </section>
        )}

        {full && info.similar.length > 0 && (
          <section className="d-sec"><Row title="More like this" items={info.similar} /></section>
        )}
      </div>
    </div>
  );
}
