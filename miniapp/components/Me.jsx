"use client";
import { useMemo } from "react";
import { useNav, useSession, useUI } from "./ctx";
import { Card, Empty, Icon, Row, openItem } from "./ui";
import { clearLocal, expand, flask, forget, openLink, useAvail, useData, useLocal } from "../lib/client";

export default function Me() {
  const nav = useNav();
  const ui = useUI();
  const session = useSession();
  const reqs = useData("my-requests", () => flask("requests").then((r) => r.items), { ttl: 30000 });
  const mylist = useLocal("mylist");
  const recent = useLocal("recent");
  const listItems = useMemo(() => mylist.map(expand), [mylist]);
  const recentItems = useMemo(() => recent.map(expand), [recent]);
  const flag = useAvail(listItems);

  return (
    <div className="pad">
      <h2 className="ptitle">My Space</h2>
      <div className="me-card">
        <div className="avatar">{(session.name || "M").charAt(0).toUpperCase()}</div>
        <div><b>{session.name || "Metflix member"}</b><div className="li-s">Movies & series on Telegram</div></div>
      </div>

      <div className="sec-h">My requests</div>
      {reqs.loading && <div className="sk" />}
      {reqs.data && !reqs.data.length && <Empty title="No requests yet" text="Search a title that isn't in the library and request it. Jo movie nahi mili, uski request karo." />}
      {reqs.data && reqs.data.map((r, i) => (
        <button key={i} className="req" onClick={() => r.id && (r.kind === "m" || r.kind === "t") && nav.go("detail", { k: r.kind, id: r.id })}>
          <div>{r.title}{r.year ? ` (${r.year})` : ""}<small>{r.kind === "t" ? "Series" : r.kind === "m" ? "Movie" : "Typed name"}</small></div>
          <span className={`pill ${r.status === "ready" ? "green" : "blue"}`}>{r.status === "ready" ? "Being added" : "Waiting"}</span>
        </button>
      ))}
      {reqs.error && !reqs.data && <button className="retry" onClick={reqs.reload}>Couldn't load · tap to retry</button>}

      <div className="sec-h">My List</div>
      {!listItems.length && <Empty title="Your list is empty" text="Tap “My List” on any title to save it here. Yahan save ho jayega." />}
      {listItems.length > 0 && <div className="grid">{listItems.map((it) => <Card key={`${it.k}${it.id}`} item={it} flag={flag} />)}</div>}

      {recentItems.length > 0 && <Row title="Recently viewed" items={recentItems} />}

      <div className="sec-h">More</div>
      {session.bot && <button className="btn ghost block" onClick={() => openLink(`https://t.me/${session.bot}`)}>Open the Metflix bot</button>}
      <button className="btn ghost block" onClick={() => { clearLocal("recent"); clearLocal("searches"); forget("row:"); forget("home"); ui.toast("History cleared"); }}>Clear history & cache</button>
      <div className="foot">Metflix Mini App</div>
    </div>
  );
}
