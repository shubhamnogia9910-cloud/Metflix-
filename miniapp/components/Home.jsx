"use client";
import { useMemo } from "react";
import { useNav } from "./ctx";
import { Empty, Hero, JoinBanner, LazyRow, Row } from "./ui";
import { catalog, expand, flask, useData, useInView, useLocal } from "../lib/client";

const LIBRARY = { key: "library", title: "New in library" };

/** "Because you viewed X": titles similar to the last thing the user opened. */
function BecauseRow({ last }) {
  const [ref, seen] = useInView();
  const { data } = useData(`sim:${last.k}${last.i}`, () => catalog({ op: "detail", k: last.k, id: last.i }).then((d) => d.similar),
    { ttl: 3600000, persist: true, skip: !seen });
  return <div ref={ref}>{data && data.length > 0 && <Row title={`Because you viewed ${last.t}`} items={data} />}</div>;
}

export default function Home() {
  const nav = useNav();
  const { data, error, reload } = useData("home", () => catalog({ op: "home" }), { ttl: 600000, persist: true });
  const recent = useLocal("recent");
  const mylist = useLocal("mylist");
  const recentItems = useMemo(() => recent.map(expand), [recent]);
  const listItems = useMemo(() => mylist.map(expand), [mylist]);
  const rows = data ? data.rows : [];

  return (
    <div className="home">
      <Hero items={data ? data.hero : null} loading={!data && !error} />
      <JoinBanner />
      {error && !data && <Empty title="Couldn't load" text="Check your connection and try again. Internet check karo." action="Retry" onAction={reload} />}
      <LazyRow meta={LIBRARY} loader={() => flask("latest").then((r) => r.items)} ttl={120000} persist={false} />
      {recentItems.length > 0 && <Row title="Continue browsing" items={recentItems} />}
      {listItems.length > 0 && <Row title="My List" items={listItems} onAll={() => nav.tab("me")} />}
      {rows.slice(0, 2).map((m) => <LazyRow key={m.key} meta={m} />)}
      {recent[0] && <BecauseRow last={recent[0]} />}
      {rows.slice(2).map((m) => <LazyRow key={m.key} meta={m} />)}
    </div>
  );
}
