"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { NavCtx, SessionCtx, UICtx } from "./ctx";
import { Icon, Logo } from "./ui";
import Home from "./Home";
import Explore from "./Explore";
import Search, { FilesPage } from "./Search";
import Detail from "./Detail";
import Me from "./Me";
import { flask, initData, loadLocal, openLink, tg } from "../lib/client";

const PAGES = { home: Home, explore: Explore, search: Search, me: Me, detail: Detail, files: FilesPage };
const TABS = [["home", "Home", "home"], ["explore", "Explore", "compass"], ["search", "Search", "search"], ["me", "My Space", "user"]];

function restoreScroll(y) {
  let tries = 0;
  const step = () => {
    window.scrollTo(0, y);
    tries += 1;
    if (Math.abs(window.scrollY - y) > 2 && tries < 14) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

export default function App() {
  const [stack, setStack] = useState([{ id: 1, page: "home", params: {} }]);
  const [mounted, setMounted] = useState(false);
  const [session, setSession] = useState({ name: "", bot: "", joined: true, join: [], canDM: true });
  const [toastMsg, setToastMsg] = useState("");
  const [sheet, setSheet] = useState(null);
  const idRef = useRef(1);
  const stackRef = useRef(stack);
  stackRef.current = stack;
  const sessionRef = useRef(session);
  sessionRef.current = session;
  const scrolls = useRef({});
  const prevLen = useRef(1);
  const toastTimer = useRef(null);

  // ---------------------------------------------------------------- navigation
  const nav = useMemo(() => ({
    go(page, params = {}) {
      const top = stackRef.current[stackRef.current.length - 1];
      scrolls.current[top.id] = window.scrollY;
      idRef.current += 1;
      const id = idRef.current;
      setStack((s) => [...s, { id, page, params }]);
    },
    back() { setStack((s) => (s.length > 1 ? s.slice(0, -1) : s)); },
    tab(page, params = {}) {
      idRef.current += 1;
      const id = idRef.current;
      setStack([{ id, page, params }]);
    },
  }), []);

  useEffect(() => {
    const top = stack[stack.length - 1];
    if (stack.length < prevLen.current) restoreScroll(scrolls.current[top.id] || 0);
    else window.scrollTo(0, 0);
    prevLen.current = stack.length;
    const t = tg();
    try { if (t) { if (stack.length > 1) t.BackButton.show(); else t.BackButton.hide(); } } catch (e) { /* ignore */ }
  }, [stack]);

  useEffect(() => {
    const t = tg();
    if (!t) return undefined;
    const handler = () => nav.back();
    try { t.BackButton.onClick(handler); } catch (e) { /* ignore */ }
    return () => { try { t.BackButton.offClick(handler); } catch (e) { /* ignore */ } };
  }, [nav]);

  // ---------------------------------------------------------------- toasts, sheets, requests
  const toast = useCallback((msg) => {
    setToastMsg(msg);
    clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToastMsg(""), 2600);
  }, []);

  const fail = useCallback((e) => {
    if (e && !e.code) console.error(e);
    toast(e && e.code === 401 ? "Session expired. Close and reopen the app."
      : e && e.code === 429 ? "Slow down a little… thoda ruko."
        : "Something went wrong. Please try again.");
  }, [toast]);

  const showJoin = useCallback((join) => setSheet({ kind: "join", join: join || [] }), []);
  const showStart = useCallback((why) => setSheet({ kind: "start", why }), []);

  const refreshSession = useCallback(() => flask("init").then((r) => {
    setSession({ name: r.name, bot: r.bot, joined: r.joined, join: r.join || [], canDM: !!r.can_dm });
    return r;
  }), []);

  /** Request a title (or a typed name). Asks Telegram for permission to message the user first, because that is how we tell them. */
  const request = useCallback((payload) => new Promise((resolve) => {
    const go = () => flask("request", payload).then((r) => {
      const st = r.status;
      if (st === "ok") toast(r.count > 1 ? `Requested ✅ ${r.count - 1} more waiting too` : "Requested ✅ We'll tell you when it's added");
      else if (st === "available") toast("Already available! Pehle se available hai.");
      else if (st === "already") toast("You've already requested this ✓");
      else if (st === "limit") toast("Daily limit reached. Kal dobara try karo.");
      else if (st === "bad_name") toast("Please type a longer name.");
      else toast("Couldn't save your request. Please try again shortly.");
      resolve(r);
    }).catch((e) => { fail(e); resolve(null); });

    if (sessionRef.current.canDM) { go(); return; }
    const t = tg();
    if (!t || !t.requestWriteAccess) { showStart("notify"); resolve(null); return; }
    try {
      t.requestWriteAccess((ok) => {
        if (ok) { setSession((s) => ({ ...s, canDM: true })); go(); } else { showStart("notify"); resolve(null); }
      });
    } catch (e) { showStart("notify"); resolve(null); }
  }), [toast, fail, showStart]);

  const ui = useMemo(() => ({ toast, fail, showJoin, showStart, request, refreshSession }), [toast, fail, showJoin, showStart, request, refreshSession]);

  // ---------------------------------------------------------------- start-up
  useEffect(() => {
    setMounted(true);
    const t = tg();
    if (t) {
      try { t.ready(); t.expand(); t.setHeaderColor("#08050f"); t.setBackgroundColor("#08050f"); } catch (e) { /* ignore */ }
    }
    if (!initData()) return;
    loadLocal();
    refreshSession().catch(fail);
    const m = /^([mt])(\d{1,9})$/.exec((t && t.initDataUnsafe && t.initDataUnsafe.start_param) || "");
    if (m) nav.go("detail", { k: m[1], id: Number(m[2]) });
  }, []);

  if (!mounted) return <div className="splash"><Logo size={56} /></div>;
  if (!initData()) {
    return (
      <div className="splash">
        <Logo size={56} />
        <h2>Open inside Telegram</h2>
        <p>This app works from the Metflix bot in Telegram. Telegram ke andar se kholo.</p>
      </div>
    );
  }

  const top = stack[stack.length - 1];
  const Page = PAGES[top.page];
  const root = stack[0].page;

  return (
    <NavCtx.Provider value={nav}>
      <SessionCtx.Provider value={session}>
        <UICtx.Provider value={ui}>
          {top.page !== "detail" && (
            <header className="top">
              <Logo />
              {session.name && <span className="hello">Hi, {session.name}</span>}
            </header>
          )}
          <main className="page" key={top.id}><Page params={top.params} /></main>
          <nav className="tabbar">
            {TABS.map(([id, label, icon]) => (
              <button key={id} className={root === id ? "on" : ""}
                onClick={() => { if (root === id && stack.length === 1) window.scrollTo({ top: 0, behavior: "smooth" }); else nav.tab(id); }}>
                <Icon name={icon} />
                {label}
              </button>
            ))}
          </nav>
          <div className={`toast${toastMsg ? " show" : ""}`}>{toastMsg}</div>
          {sheet && (
            <div className="scrim" onClick={(e) => { if (e.target === e.currentTarget) setSheet(null); }}>
              <div className="sheet">
                {sheet.kind === "join" ? (
                  <>
                    <h3>Join to continue</h3>
                    <p>Join the channel(s), then tap “I've joined”. Join karke wapas aao.</p>
                    {sheet.join.map((j) => <button key={j.url} className="btn gold block" onClick={() => openLink(j.url)}>Join {j.title}</button>)}
                    <button className="btn ghost block" onClick={() => refreshSession().then(() => setSheet(null)).catch(fail)}>I've joined ✓</button>
                  </>
                ) : (
                  <>
                    <h3>Open the bot first</h3>
                    <p>{sheet.why === "notify"
                      ? "To tell you when it's added, the bot must be able to message you. Open the bot and press Start. Bot kholke Start dabao."
                      : "I couldn't message you. Open the bot and press Start, then try again. Bot kholke Start dabao."}</p>
                    <button className="btn gold block" onClick={() => openLink(`https://t.me/${session.bot}?start=1`)}>Open bot</button>
                    <button className="btn ghost block" onClick={() => setSheet(null)}>Close</button>
                  </>
                )}
              </div>
            </div>
          )}
        </UICtx.Provider>
      </SessionCtx.Provider>
    </NavCtx.Provider>
  );
}
