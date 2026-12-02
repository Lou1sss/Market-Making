"use strict";
/* Market Making — game client. One WebSocket; the server pushes the full room state
   (coalesced, at most 10 Hz) plus incremental trades and event toasts. */

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const S = {
  ws: null,
  connected: false,
  code: null,          // room code from the URL
  pub: null,
  me: null,
  trades: [],
  clockOffset: 0,
  retry: 0,
  fatal: false,
  pending: null,       // action to send once the socket opens (create / join)
  lastRoundKey: "",
  renderedTradeCount: 0,
  roster: null,
  ladders: new Map(),  // market id -> Ladder
  active: "main",      // market the ticket and chart point at
  hoverM: null,        // market under the mouse (X / C hotkeys, and rows hold still)
  flash: [],           // trades to flash on the ladders after the next render
  tab: "tape",
};

/* ---------------- storage ---------------- */
const store = {
  get(k) { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* ignore */ } },
  del(k) { try { localStorage.removeItem(k); } catch { /* ignore */ } },
};

/* ---------------- formatting ---------------- */
const decOf = (tick) => (tick >= 1 ? 0 : String(tick).split(".")[1]?.length ?? 2);
function fmtPx(v, tick = 1) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const d = decOf(tick);
  return Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
}
function fmtNum(v, maxD = 2) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return Number(v).toLocaleString("en-US", { maximumFractionDigits: maxD });
}
function fmtSigned(v, maxD = 2) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return (v > 0 ? "+" : v < 0 ? "−" : "") + fmtNum(Math.abs(v), maxD);
}
// Average entry price: two decimals finer than the tick, trailing zeros dropped.
function fmtAvg(v, tick) {
  if (v == null) return "–";
  return Number(v.toFixed(Math.min(6, decOf(tick) + 2))).toLocaleString("en-US", { maximumFractionDigits: 6 });
}
const mkt = (id) => S.pub?.markets?.find((m) => m.id === id);
const mktName = (id) => mkt(id)?.name ?? id;
const tickOf = (id) => mkt(id)?.tick ?? 1;
function fmtMult(m) {
  if (m.mult == null) return "multiplier set in phase 2";
  let unit = 1;
  while (m.mult * unit < 0.01 && unit < 1e12) unit *= 10; // tiny multipliers: quote per 10^k
  return `${fmtNum(unit, 0)} = ${Number((m.mult * unit).toPrecision(2))} pts`;
}
const signCls = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
const fmtTime = (ms) => new Date(ms).toLocaleTimeString("en-GB", { hour12: false });
const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
function avatar(pl, cls = "av") {
  const name = pl.name.replace(/^Bot·/, "");
  let h = 0;
  for (const ch of name) h = (h * 31 + ch.codePointAt(0)) % 360;
  const bg = pl.bot ? "#4b5566" : `hsl(${h} 58% 52%)`;
  return `<span class="${cls}" style="background:${bg}">${esc(name.slice(0, 1).toUpperCase())}</span>`;
}
const shortName = (name) => String(name).replace(/^Bot·/, "");
function setHTML(el, html) { if (el && el._h !== html) { el.innerHTML = html; el._h = html; } }
function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

/* ---------------- theme ---------------- */
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  store.set("mm:theme", t);
  if (S.pub && S.pub.status !== "lobby") { for (const lad of S.ladders.values()) lad.render(); renderChart(); }
}
document.addEventListener("click", (e) => {
  if (e.target.closest("[data-theme-toggle]")) setTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
});

/* ---------------- toasts ---------------- */
function toast(text, kind = "") {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = text;
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), kind === "error" ? 4000 : 3200);
  while ($("toasts").children.length > 4) $("toasts").firstChild.remove();
}

/* ---------------- socket ---------------- */
function connect() {
  if (S.fatal) return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  S.ws = ws;
  ws.onopen = () => {
    S.connected = true;
    S.retry = 0;
    $("conn-banner").hidden = true;
    if (S.pending) {
      send(S.pending);
      S.pending = null;
    } else if (S.code) {
      const saved = store.get("mm:room:" + S.code);
      if (saved?.token) send({ t: "join", code: S.code, token: saved.token, name: saved.name });
    }
  };
  ws.onmessage = (ev) => onMessage(JSON.parse(ev.data));
  ws.onclose = () => {
    S.connected = false;
    if (S.fatal) return;
    if (S.pub) { $("conn-banner").textContent = "Connection lost. Reconnecting…"; $("conn-banner").hidden = false; }
    const delay = Math.min(5000, 400 * 2 ** S.retry++);
    setTimeout(connect, delay);
  };
}

function send(msg) {
  if (S.ws && S.ws.readyState === WebSocket.OPEN) {
    S.ws.send(JSON.stringify(msg));
    return true;
  }
  toast("Not connected yet. One moment…", "error");
  return false;
}

function onMessage(m) {
  switch (m.t) {
    case "joined": {
      S.code = m.code;
      store.set("mm:room:" + m.code, { token: m.token, name: m.name });
      store.set("mm:name", m.name);
      if (location.pathname !== "/r/" + m.code) history.pushState({}, "", "/r/" + m.code);
      S.trades = [];
      break;
    }
    case "state": {
      const prevStatus = S.pub?.status;
      if (m.roster) S.roster = m.roster;
      S.pub = m.pub;
      S.pub.players = S.roster || [];
      S.me = m.me;
      S.clockOffset = m.pub.now - Date.now();
      if (m.trades_reset) { S.trades = []; S.renderedTradeCount = 0; }
      if (m.trades.length) {
        S.trades.push(...m.trades);
        if (!m.trades_reset) S.flash.push(...m.trades);
      }
      if (S.trades.length > 3000) S.trades.splice(0, S.trades.length - 3000);
      render(prevStatus);
      break;
    }
    case "event": onEvent(m); break;
    case "error": {
      if (m.fatal) {
        S.fatal = true;
        $("conn-banner").textContent = m.msg;
        $("conn-banner").hidden = false;
        return;
      }
      if (!S.pub) {
        // Failed to create / join: back to the home view.
        if (m.ref === "join" && S.code) store.del("mm:room:" + S.code);
        showHomeError(m.msg);
      } else {
        toast(m.msg, "error");
      }
      break;
    }
    case "kicked": {
      S.fatal = true;
      store.del("mm:room:" + S.code);
      S.pub = null;
      history.pushState({}, "", "/");
      S.code = null;
      showView("home");
      showHomeError("The host removed you from the room");
      break;
    }
  }
}

function onEvent(e) {
  if (e.kind === "fill") {
    Sound.fill(e.side);
    const verb = e.side === "buy" ? "Bought" : "Sold";
    toast(`${verb} ${e.qty} ${e.market} @ ${fmtPx(e.price, tickOf(e.m))}${e.cp ? ` from ${e.cp}` : ""}${e.maker ? " · your order was hit" : ""}`, e.side);
    const lad = S.ladders.get(e.m);
    if (lad) { lad.el.classList.remove("hit"); void lad.el.offsetWidth; lad.el.classList.add("hit"); }
  } else if (e.kind === "phase") {
    Sound.phase();
    let text = `Phase ${e.phase}`;
    if (e.reveal?.type === "items") text += " · revealed " + e.reveal.items.map((i) => i.label).join(" ");
    if (e.reveal?.type === "hint") text += " · new hint: " + e.reveal.hint;
    if (e.reveal?.type === "news") text += " · effects: " + effectsText(e.reveal);
    if (e.cancelled) text += ". All orders were cancelled";
    toast(text, "reveal");
  } else if (e.kind === "news") {
    Sound.news();
    toast(`News: ${e.item.headline} (${e.item.estimate})`, "reveal");
  } else if (e.kind === "closing") {
    Sound.closing();
    let text = `Last phase over. ${e.seconds} s to close, with no new information`;
    if (e.reveal?.type === "items") text += " · revealed " + e.reveal.items.map((i) => i.label).join(" ");
    if (e.reveal?.type === "hint") text += " · last hint: " + e.reveal.hint;
    if (e.reveal?.type === "news") text += " · effects: " + effectsText(e.reveal);
    toast(text, "reveal");
  } else if (e.kind === "start") {
    toast(`Round ${e.round} has started`, "reveal");
  } else if (e.kind === "settled") {
    toast(`Round over. The main market settles at ${fmtNum(e.value, 4)}`, "reveal");
  } else if (e.kind === "info") {
    toast(e.text);
  }
}

function effectsText(reveal) {
  return reveal.items.map((i) => `${i.headline.length > 34 ? i.headline.slice(0, 32) + "…" : i.headline} ${i.result}`).join("; ");
}

/* ---------------- views ---------------- */
function showView(name) {
  for (const v of ["home", "lobby", "game"]) $("view-" + v).hidden = v !== name;
  $("topbar").hidden = name === "home";
}

function showHomeError(msg) {
  showView("home");
  const el = $("home-error");
  el.textContent = msg;
  el.hidden = !msg;
}

function render(prevStatus) {
  const p = S.pub;
  if (!p) return;
  renderTop();
  if (p.status === "lobby") {
    showView("lobby");
    renderLobby();
  } else {
    showView("game");
    renderGame(prevStatus);
  }
  document.title = `${p.code} · Market Making`;
  renderCoach();
}

/* ---------------- top bar ---------------- */
function renderTop() {
  const p = S.pub, me = S.me;
  $("g-code").textContent = p.code;
  $("g-round").textContent = p.round ? `Round ${p.round}` : "";
  const lobby = p.status === "lobby", settled = p.status === "settled";
  $("g-status").textContent = lobby ? "Lobby · waiting to start" : "";
  $("clock").style.visibility = lobby ? "hidden" : "visible";
  $("g-phase").innerHTML = lobby ? "" : p.paused_left != null ? `Phase <b>${p.phase}</b> / ${p.settings.phases} · <b>paused for the tutorial</b>`
    : p.closing ? "<b>Closing</b> · no new information" : `Phase <b>${p.phase}</b> / ${p.settings.phases}`;
  const adv = $("btn-advance");
  adv.hidden = !(me.is_host && p.status === "running");
  const closingSecs = p.settings.closing_seconds;
  adv.firstChild.textContent = p.closing || (p.phase >= p.settings.phases && !closingSecs) ? "Settle now"
    : p.phase >= p.settings.phases ? "Start closing" : "Next phase";
  const n = p.settings.phases;
  const sig = `${n}|${p.phase}|${p.status}|${p.closing}|${closingSecs}`;
  if ($("g-phases").dataset.sig !== sig) {
    $("g-phases").dataset.sig = sig;
    $("g-phases").innerHTML = Array.from({ length: n }, (_, i) => {
      const k = i + 1;
      if (settled || p.closing || k < p.phase) return '<div class="seg done"></div>';
      return k === p.phase ? '<div class="seg now"><b></b></div>' : '<div class="seg"></div>';
    }).join("") + (closingSecs ? `<div class="seg closing ${settled ? "done" : p.closing ? "now" : ""}" title="Closing period">${p.closing ? "<b></b>" : ""}</div>` : "");
  }
  tickClock();
}

function tickClock() {
  const p = S.pub;
  const t = $("g-timer");
  if (!p || p.status !== "running") {
    t.textContent = p?.status === "settled" ? "Settled" : "--:--";
    t.classList.toggle("done", p?.status === "settled");
    t.classList.remove("low");
    return;
  }
  t.classList.remove("done");
  const leftMs = p.paused_left != null ? p.paused_left : Math.max(0, p.phase_ends_at - (Date.now() + S.clockOffset));
  const left = Math.round(leftMs / 1000);
  t.textContent = `${String(Math.floor(left / 60)).padStart(2, "0")}:${String(left % 60).padStart(2, "0")}`;
  t.classList.toggle("low", left <= 10 && p.paused_left == null);
  t.classList.toggle("paused", p.paused_left != null);
  const seg = document.querySelector("#g-phases .seg.now");
  const total = p.closing ? p.settings.closing_seconds : p.settings.phase_seconds;
  if (seg) seg.style.setProperty("--p", Math.min(100, 100 - (leftMs / 1000 / Math.max(1, total)) * 100) + "%");
}
setInterval(tickClock, 250);

/* ---------------- lobby ---------------- */
const MARKET_LABEL = { cards: "Card sum", dice: "Dice sum", fermi: "Estimation", events: "News-driven stock" };
const MAIN_LABEL = { cards: "Sum", dice: "Sum", events: "Final value", fermi: "Answer" };
const GROUP_LABEL = { stats: "Statistics", options: "Options" };
const OPTION_DESC = {
  call: "Pays the amount the main value finishes above the strike",
  put: "Pays the amount the main value finishes below the strike",
  straddle: "Pays the distance between the main value and the strike",
  binary: "Pays 100 if the main value finishes above the strike, else 0",
  band: "Pays 100 if the main value lands inside a range, else 0",
};
const LADDERS = {
  max_position: [1, 2, 3, 5, 10, 15, 20, 25, 30, 40, 50, 75, 100, 200],
  max_order_qty: [1, 2, 3, 5, 10, 15, 20, 25, 50, 100],
  max_players: [2, 4, 6, 8, 10, 15, 20, 30, 50, 75, 100, 150, 200],
  sides: [2, 3, 4, 6, 8, 10, 12, 20],
  phases: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
  closing_seconds: [0, 10, 15, 20, 30, 45, 60, 90, 120],
};

const ctl = {
  seg(k, label, opts, cur, help = "", cls = "") {
    return `<div class="f"><span>${label}</span><div class="segc ${cls}" data-k="${k}">${opts.map(([v, t]) =>
      `<button type="button" data-v="${esc(v)}" class="${String(v) === String(cur) ? "on" : ""}">${esc(t)}</button>`).join("")}</div>${help ? `<small>${help}</small>` : ""}</div>`;
  },
  stepper(k, label, cur, fmt = (v) => v) {
    return `<div class="f"><span>${label}</span><div class="stepper" data-k="${k}"><button type="button" data-dir="-1" aria-label="Less">−</button><b>${fmt(cur)}</b><button type="button" data-dir="1" aria-label="More">+</button></div></div>`;
  },
  sw(k, label, on) {
    return `<button type="button" class="sw ${on ? "on" : ""}" data-k="${k}" data-sw role="switch" aria-checked="${!!on}"><i></i>${label}</button>`;
  },
};

let customBuilt = false;
let textTimer = null;

function renderLobby() {
  const p = S.pub, me = S.me;
  const s = { ...p.settings, ...(me.secret_settings || {}) };
  const isHost = me.is_host;
  $("view-lobby").classList.toggle("locked", !isHost);
  $("lobby-code").textContent = p.code;
  const link = `${location.origin}/r/${p.code}`;
  if ($("share-link").value !== link) $("share-link").value = link;
  $("settings-note").textContent = isHost ? "Changes reach everyone instantly" : "Only the host can change settings";

  document.querySelectorAll("#pick .opt").forEach((b) => b.classList.toggle("on", b.dataset.market === s.market));

  // step 1: options for this underlying
  let mf = "";
  const items = s.market === "cards" ? "card" : "die";
  if (s.market === "cards" || s.market === "dice") {
    mf += ctl.seg("count", s.market === "cards" ? "Cards (= phases)" : "Dice (= phases)", [3, 4, 5, 6, 7, 8].map((n) => [n, n]), s.count,
      `One turns over each phase; the last turns over when the closing period starts.`, "num");
    if (s.market === "dice") mf += ctl.stepper("sides", "Faces per die", s.sides);
    mf += ctl.sw("private_hints", `Each player privately sees one ${items}`, s.private_hints);
  } else if (s.market === "fermi") {
    mf += ctl.seg("fermi_mode", "Question", [["bank", "Question bank"], ["custom", "Write my own"]], s.fermi_mode,
      s.fermi_mode === "custom" ? "You know the answer, so you moderate this round and bots sit out." : "");
    if (s.fermi_mode === "bank") {
      mf += ctl.seg("fermi_category", "Category", [["all", "All"], ...(p.categories || []).map((c) => [c, c])], s.fermi_category,
        "Phase 1 has no hint; each later phase adds a narrower range. 4 phases in all.");
    }
  } else if (s.market === "events") {
    mf += ctl.seg("event_rate", "News per phase", [["low", "1"], ["mid", "1–2"], ["high", "2"]], s.event_rate,
      "News breaks during the phase with its expected effect; actual effects come out when the phase ends.", "num");
  }
  const custom = s.market === "fermi" && s.fermi_mode === "custom";
  mf += `<div class="f wide" id="custom-box"></div>`;
  if ($("market-fields")._h !== mf) { $("market-fields").innerHTML = mf; $("market-fields")._h = mf; customBuilt = false; }
  renderCustom(custom, isHost, s);

  // step 2: sub-markets
  renderContractPicker(p, isHost, s);

  // step 3: pace and rules
  const secs = [30, 45, 60, 90, 120];
  if (!secs.includes(Number(s.phase_seconds))) secs.push(Number(s.phase_seconds));
  secs.sort((a, b) => a - b);
  let rf = ctl.seg("phase_seconds", "Phase length", secs.map((v) => [v, `${v} s`]), s.phase_seconds, "", "num");
  if (s.market === "events") rf += ctl.stepper("phases", "Phases", s.phases);
  rf += ctl.stepper("closing_seconds", "Closing period", s.closing_seconds, (v) => (v ? `${v} s` : "off"));
  rf += ctl.stepper("max_position", "Position limit per market", s.max_position, (v) => `±${v}`);
  rf += ctl.stepper("max_order_qty", "Max lots per order", s.max_order_qty);
  setHTML($("rule-fields"), rf);
  let af = ctl.stepper("max_players", "Room size", s.max_players);
  af += ctl.seg("bot_speed", "Bot speed", [["slow", "Slow"], ["normal", "Normal"], ["fast", "Fast"]], s.bot_speed);
  if (s.market === "fermi") {
    af += `<div class="f"><span>Answer tick size</span><select data-k="tick" class="txt" style="width:auto">${(p.ticks || [1]).map((t) =>
      `<option value="${t}" ${Number(t) === Number(s.tick) ? "selected" : ""}>${t}</option>`).join("")}</select></div>`;
  }
  af += ctl.sw("cancel_on_reveal", "Cancel every order when information comes out", s.cancel_on_reveal);
  af += ctl.sw("show_counterparties", "Show who traded with whom", s.show_counterparties);
  setHTML($("adv-fields"), af);

  // sidebar
  renderPlayers($("lobby-players"), true);
  $("lobby-count").textContent = `${p.players.length} / ${p.settings.max_players}`;
  const nBots = p.players.filter((pl) => pl.bot).length;
  $("bot-row").hidden = !isHost;
  $("btn-add-bot").hidden = custom;
  $("bot-level").hidden = custom;
  $("btn-add-bot").disabled = nBots >= (p.max_bots || 10) || p.players.length >= p.settings.max_players;
  $("bot-note").textContent = custom
    ? (nBots ? `Bots sit out custom questions (${nBots} watching)` : "Bots cannot play a custom question")
    : `${nBots} / ${p.max_bots || 10} bots${nBots ? " · " + ["easy", "normal", "hard"].map((l) => [l, p.players.filter((pl) => pl.bot && pl.level === l).length]).filter(([, n]) => n).map(([l, n]) => `${n} ${l}`).join(", ") : ""}`;
  const traders = p.players.length - (custom ? 1 + nBots : 0);
  const n = s.market === "cards" || s.market === "dice" ? s.count : 0;
  const what = s.market === "cards" ? `Sum of ${n} cards` : s.market === "dice" ? `Sum of ${n} d${s.sides}` : s.market === "fermi"
    ? (custom ? "Your own question" : `Estimation · ${s.fermi_category === "all" ? "any topic" : s.fermi_category}`) : "News-driven stock";
  const mins = Math.max(1, Math.round((s.phases * s.phase_seconds + s.closing_seconds) / 60));
  setHTML($("summary"), `
    <div><span>Underlying</span><b>${esc(what)}</b></div>
    <div><span>Markets</span><b>${1 + (s.contracts || []).length}</b></div>
    <div><span>Phases</span><b class="num">${s.phases} × ${s.phase_seconds} s${s.closing_seconds ? ` + ${s.closing_seconds} s` : ""}</b></div>
    <div><span>Length</span><b>about ${plural(mins, "minute")}</b></div>
    <div><span>Traders</span><b>${traders}</b></div>`);
  $("btn-start").hidden = !isHost;
  $("btn-start").textContent = `Start round ${p.round + 1}`;
  $("start-hint").textContent = isHost
    ? (traders < 2 ? "Trades need at least 2 traders, but you can try it on your own." : "")
    : "Waiting for the host to start…";
  $("start-hint").hidden = !$("start-hint").textContent;
}

function renderCustom(custom, isHost, s) {
  const box = $("custom-box");
  if (!box) return;
  if (!custom) { box.innerHTML = ""; box._h = null; box.hidden = true; customBuilt = false; return; }
  box.hidden = false;
  if (!isHost) { customBuilt = false; setHTML(box, `<span>Custom question</span><small>The host is writing a question. It appears when the round starts.</small>`); return; }
  if (!customBuilt || !$("custom-help")) {
    box._h = null;
    box.innerHTML = `<span>Your question (only you can see this)</span>
      <div style="display:grid;gap:10px">
        <label class="fld"><span>Question</span><textarea data-text="custom_question" maxlength="300" placeholder="How many piano tuners are there in Chicago?"></textarea></label>
        <div class="two" style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
          <label class="fld"><span>Answer (settles at this number)</span><input data-text="custom_answer" maxlength="30" inputmode="decimal"></label>
          <label class="fld"><span>Unit</span><input data-text="custom_unit" maxlength="20" placeholder="e.g. tuners, or million km"></label>
        </div>
        <label class="fld"><span>Hints, one per line (up to 9). Phase 1 has none; each later phase reveals one.</span><textarea data-text="custom_hints" maxlength="1000" placeholder="Between 100 and 10,000&#10;Between 200 and 1,000"></textarea></label>
        <small id="custom-help"></small>
      </div>`;
    customBuilt = true;
  }
  box.querySelectorAll("[data-text]").forEach((el) => {
    if (document.activeElement !== el && el.value !== String(s[el.dataset.text] ?? "")) el.value = s[el.dataset.text] ?? "";
  });
  $("custom-help").textContent = `${plural(s.phases, "phase")}. Narrow the range step by step; a precise hint early leaves nothing to trade. For answers in the millions, use a unit like "million seconds".`;
}

function renderContractPicker(p, isHost, s) {
  const chosen = new Set(s.contracts), full = chosen.size >= p.max_extra;
  $("cp-note").innerHTML = `<b class="num">${chosen.size}</b> / ${p.max_extra} · one lot ≈ 10 pts of risk in every market`;
  setHTML($("cp-presets"), `<span>Quick picks</span>` + p.presets.map((pr) =>
    `<button type="button" class="pre" data-preset="${esc(pr.keys.join(","))}">${esc(pr.name)}</button>`).join(""));
  const groups = {};
  for (const c of p.catalog) (groups[c.group] ||= []).push(c);
  let html = `<div class="grp"><span>Main</span><div class="chips"><span class="ch main">${esc(MAIN_LABEL[s.market])}</span></div></div>`;
  for (const [g, items] of Object.entries(groups)) {
    html += `<div class="grp"><span>${esc(GROUP_LABEL[g] || g)}</span><div class="chips">` + items.map((c) => {
      const on = chosen.has(c.key);
      const dis = !c.ok || (!on && full);
      return `<button type="button" class="ch ${on ? "on" : ""}" data-ck="${c.key}" ${dis ? "disabled" : ""} title="${esc(c.ok ? (c.desc || OPTION_DESC[c.key] || "") : c.why)}">${esc(c.label)}</button>`;
    }).join("") + "</div></div>";
  }
  setHTML($("cp-groups"), html);
  const byKey = Object.fromEntries(p.catalog.map((c) => [c.key, c]));
  const mainDesc = { cards: "Sum of the card values", dice: "Sum of the dice", fermi: "The answer to the question", events: "The stock's final value, 0–100" }[s.market];
  const later = s.market === "fermi" ? "lists in phase 2" : "1 lot ≈ 10 pts risk";
  setHTML($("cp-picked"), `<div><b>${esc(MAIN_LABEL[s.market])}</b><span>${esc(mainDesc)}</span><em>main market</em></div>` +
    [...chosen].map((k) => `<div><b>${esc(byKey[k]?.label || k)}</b><span>${esc(byKey[k]?.desc || OPTION_DESC[k] || "")}</span><em>${later}</em></div>`).join(""));
}

function renderPlayers(ul, inLobby) {
  const p = S.pub, me = S.me;
  const canKick = inLobby && me.is_host && p.status !== "running";
  setHTML(ul, p.players.map((pl) => {
    const sub = [pl.id === me.id ? "you" : "", pl.bot ? `bot · ${pl.level || "normal"}` : "", pl.role === "moderator" ? "moderating" : "", pl.role === "observer" ? "sitting out" : ""].filter(Boolean).join(" · ");
    return `<li><span class="dot-on ${pl.connected ? "on" : ""}" title="${pl.connected ? "online" : "offline"}"></span>${avatar(pl)}
      <span class="nm">${esc(shortName(pl.name))}${sub ? `<small>${sub}</small>` : ""}</span>
      ${pl.id === p.host_id ? '<span class="badge host">host</span>' : ""}
      ${pl.rounds ? `<span class="tot ${signCls(pl.total_pnl)}" title="Total over ${plural(pl.rounds, "round")}">${fmtSigned(pl.total_pnl, 1)}</span>` : ""}
      ${canKick && pl.id !== me.id ? `<button class="x" data-kick="${pl.id}" title="Remove from the room" aria-label="Remove ${esc(pl.name)}">✕</button>` : ""}</li>`;
  }).join(""));
}

/* lobby input: every control sends just its own setting */
function sendSettings(partial) { send({ t: "settings", settings: partial }); }
function stepValue(k, cur, dir) {
  const list = LADDERS[k];
  if (!list) return cur + dir;
  if (dir > 0) return list.find((v) => v > cur) ?? list[list.length - 1];
  return [...list].reverse().find((v) => v < cur) ?? list[0];
}
$("view-lobby").addEventListener("click", (e) => {
  if (!S.me?.is_host) return;
  const s = S.pub.settings;
  const opt = e.target.closest("#pick .opt");
  if (opt) { sendSettings({ market: opt.dataset.market, tick: opt.dataset.market === "fermi" ? 0.1 : 1 }); return; }
  const segBtn = e.target.closest(".segc[data-k] button[data-v]");
  if (segBtn) { const k = segBtn.parentElement.dataset.k, v = segBtn.dataset.v; sendSettings({ [k]: /^-?\d+(\.\d+)?$/.test(v) ? Number(v) : v }); return; }
  const stepBtn = e.target.closest(".stepper[data-k] button[data-dir]");
  if (stepBtn) { const k = stepBtn.parentElement.dataset.k; sendSettings({ [k]: stepValue(k, Number(s[k]), Number(stepBtn.dataset.dir)) }); return; }
  const sw = e.target.closest("[data-sw]");
  if (sw) { sendSettings({ [sw.dataset.k]: !s[sw.dataset.k] }); return; }
  const chip = e.target.closest("[data-ck]");
  if (chip && !chip.disabled) { const k = chip.dataset.ck, cur = s.contracts.slice(); sendSettings({ contracts: cur.includes(k) ? cur.filter((x) => x !== k) : [...cur, k] }); return; }
  const pre = e.target.closest("[data-preset]");
  if (pre) sendSettings({ contracts: pre.dataset.preset ? pre.dataset.preset.split(",") : [] });
});
$("view-lobby").addEventListener("change", (e) => {
  const sel = e.target.closest("select[data-k]");
  if (sel && S.me?.is_host) sendSettings({ [sel.dataset.k]: Number(sel.value) });
});
$("view-lobby").addEventListener("input", (e) => {
  const el = e.target.closest("[data-text]");
  if (!el || !S.me?.is_host) return;
  clearTimeout(textTimer);
  textTimer = setTimeout(flushText, 400);
});
function flushText() {
  clearTimeout(textTimer);
  const out = {};
  document.querySelectorAll("#custom-box [data-text]").forEach((el) => { out[el.dataset.text] = el.value; });
  if (Object.keys(out).length) sendSettings(out);
}

/* ---------------- game ---------------- */
function renderGame(prevStatus) {
  const p = S.pub, me = S.me;
  const settled = p.status === "settled";
  const trader = me.role === "player";

  $("strip").hidden = settled;
  if (!settled) { renderMarket(); S.showDesk = false; }
  const deskWasHidden = $("desk").hidden;
  $("desk").hidden = settled && !S.showDesk;  // after settlement the books stay out of the way unless asked for
  syncLadders();
  if (deskWasHidden && !$("desk").hidden) layoutLadders();  // widths were 0 while hidden
  for (const lad of S.ladders.values()) lad.render();
  flashTrades();
  renderTicketMarkets();
  renderTape();
  renderChart();
  renderPnl();
  renderMyOrders();
  renderMyFills();
  renderPlayers($("g-players"), false);
  $("n-players").textContent = p.players.length;

  $("ticket").classList.toggle("disabled", settled || !trader);
  $("results").hidden = !settled;
  if (settled) renderResults();

  // New round: clear the ticket and point it at the main market.
  const key = `${p.round}`;
  if (S.lastRoundKey !== key && p.status === "running") {
    S.lastRoundKey = key;
    $("q-bp").value = "";
    $("q-ap").value = "";
    setActive("main");
  }
  if (prevStatus !== "settled" && settled) window.scrollTo({ top: 0, behavior: "smooth" });
}

function cardHTML(it, isDie, extra = "") {
  const red = it && !isDie && (it.suit === 1 || it.suit === 2);
  return `<div class="card ${isDie ? "die" : ""} ${it ? "" : "back"} ${red ? "red" : ""} ${extra}">${it ? esc(it.label) : isDie ? "?" : ""}</div>`;
}

function renderMarket() {
  const p = S.pub, me = S.me, m = p.market;
  if (!m) return;
  const reveal = $("m-reveal"), stats = $("m-stats"), priv = $("m-private");
  $("m-title").innerHTML = esc(m.title) + (m.unit ? ` <small>(in ${esc(m.unit)})</small>` : "");
  priv.hidden = true;
  if (m.kind === "random") {
    const isDie = m.source === "dice";
    $("m-kind").textContent = isDie ? `Dice · ${m.count} × d${p.settings.sides}` : `Cards · ${m.count} from one deck`;
    $("m-detail").textContent = m.detail;
    const revealed = new Map((p.reveal?.revealed || []).map((r) => [r.slot, r]));
    const mySlot = me.hint?.type === "item" ? me.hint.slot : -1;
    const html = Array.from({ length: m.count }, (_, i) => cardHTML(revealed.get(i), isDie, i === mySlot ? "mine" : "").replace('class="card', `data-slot="${i}" class="card`)).join("");
    if (reveal.dataset.sig !== html) {
      const before = new Set([...reveal.querySelectorAll(".card:not(.back)")].map((e) => e.dataset.slot));
      reveal.innerHTML = html;
      reveal.dataset.sig = html;
      reveal.querySelectorAll(".card:not(.back)").forEach((e) => { if (before.size && !before.has(e.dataset.slot)) e.classList.add("flip"); });
    }
    const nRev = p.reveal?.revealed?.length ?? 0;
    setHTML(stats, `<div class="sum"><b>${p.reveal?.revealed_sum ?? 0}</b><span>Revealed sum</span></div>
      <div class="sum"><b>${nRev} / ${m.count}</b><span>Revealed</span></div>`);
    if (me.hint?.type === "item") {
      priv.hidden = false;
      setHTML(priv, `<span class="tag">Only you can see</span> ${isDie ? "Die" : "Card"} #${me.hint.slot + 1} is <b>${esc(me.hint.label)}</b>`);
    }
  } else if (m.kind === "fermi") {
    $("m-kind").textContent = `Estimation${m.detail ? " · " + m.detail : ""}`;
    $("m-detail").textContent = "";
    const shown = p.reveal?.hints || [];
    const total = m.hint_count;
    const prev = reveal.querySelectorAll(".hints li:not(.pending)").length;
    let html = `<ol class="hints">` + shown.map((h, i) => `<li class="${i >= prev && prev ? "fresh" : ""}"><b>${i + 1}</b>${esc(h)}</li>`).join("");
    if (shown.length < total) html += `<li class="pending">${shown.length ? `${plural(total - shown.length, "more hint")} to come` : `No hint yet: ${plural(total, "hint")} arrive over the next phases`}</li>`;
    html += "</ol>";
    if (reveal.dataset.sig !== JSON.stringify(shown) + total) { reveal.innerHTML = html; reveal.dataset.sig = JSON.stringify(shown) + total; }
    setHTML(stats, "");
    if (me.hint?.type === "answer") {
      priv.hidden = false;
      setHTML(priv, `<span class="tag">Moderator</span> You set this question. The answer is <b>${fmtNum(me.hint.value, 4)}</b>, so you are not trading this round.`);
    }
  } else {
    $("m-kind").textContent = "News-driven stock";
    $("m-detail").textContent = m.detail;
    renderNews();
  }
}

function newsListHTML(news, seen) {
  return `<ol class="news">` + (news.length ? news.slice().reverse().map((n) => {
    const tone = !n.resolved ? "pending" : n.dir > 0 ? "good" : n.dir < 0 ? "bad" : "flat";
    const cls = [tone, n.kind, seen.size && !seen.has(String(n.id) + tone) ? "fresh" : ""].join(" ");
    const res = n.resolved ? `<span class="act ${n.dir > 0 ? "pos" : n.dir < 0 ? "neg" : "zero"}">${esc(n.result)}</span>` : `<span class="act zero">effect at phase end</span>`;
    return `<li class="${cls}" data-id="${n.id}${tone}"><span class="when">P${n.phase}</span>
      <span class="hl">${esc(n.headline)}<small>${esc(n.estimate)}</small></span>
      <span class="rng">${res}</span></li>`;
  }).join("") : `<li class="flat"><span class="when">—</span><span class="hl" style="color:var(--muted)">No news yet. Items break at random moments during each phase.</span><span></span></li>`) + "</ol>";
}

function renderNews() {
  const p = S.pub, settled = p.status === "settled";
  const news = settled ? p.final.news : (p.reveal?.news || []);
  const reveal = $("m-reveal");
  const list = reveal.querySelector(".news");
  const seen = new Set(list ? [...list.children].map((li) => li.dataset.id) : []);  // id + state: flash on news and on its effect
  const html = newsListHTML(news, seen);
  if (reveal.dataset.sig !== html) { reveal.innerHTML = html; reveal.dataset.sig = html; }
  const r = p.reveal || {};
  setHTML($("m-stats"), `<div class="sum"><b>${fmtNum(r.base ?? 50, 1)}</b><span>Start</span></div>
    <div class="sum"><b>${news.length}</b><span>News so far</span></div>
    <div class="sum"><b>${news.filter((n) => !n.resolved).length}</b><span>Awaiting effect</span></div>`);
}

/* ---------------- price ladders ----------------
   One ladder per sub-market. One row per price bucket (default: one tick). Row elements are created
   once and only their contents change, so clicks land even while the book updates 10 times a second. */
const STEP_MULTS = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 1e4, 2e4, 5e4, 1e5, 2e5, 5e5,
  1e6, 2e6, 5e6, 1e7, 1e8, 1e9];
const LAD_GAP = 12, LAD_MIN_W = 270, LAD_CHROME = 150; // px: grid gap, narrowest ladder, header + tools + column titles
const CHART_MIN_W = 300;

/* How the ladders tile the desk. Few markets → fewer, wider and taller ladders with bigger rows;
   many markets → a balanced grid (5 = 3 + 2, 6 = 3 × 2) sized so a whole row of ladders fits on screen.
   With a single market the price chart sits beside it instead of leaving the space empty. */
let LAYOUT = { rows: 15, rowH: 22 };
function layoutLadders() {
  const host = $("ladders");
  if (!host || !S.pub || S.pub.status === "lobby") return;
  const n = Math.max(1, S.ladders.size);
  const mobile = window.innerWidth <= 760;
  const W = host.clientWidth || host.parentElement.clientWidth || 800;
  const chartBeside = !mobile && n === 1 && W >= 560 + LAD_GAP + CHART_MIN_W;
  placeChart(chartBeside);
  const slots = n + (chartBeside ? 1 : 0);
  const maxCols = mobile ? 1 : Math.max(1, Math.floor((W + LAD_GAP) / (LAD_MIN_W + LAD_GAP)));
  const gridRows = Math.ceil(slots / Math.min(slots, maxCols));
  const cols = Math.ceil(slots / gridRows);
  const colW = (W - LAD_GAP * (cols - 1)) / cols;
  const rowH = mobile || gridRows > 1 ? 22 : colW >= 430 ? 26 : colW >= 340 ? 24 : 22;
  host.style.gridTemplateColumns = chartBeside
    ? `minmax(0, 600px) minmax(${CHART_MIN_W}px, 1fr)`
    : `repeat(${cols}, minmax(0, ${n === 1 ? "720px" : "1fr"}))`;
  host.style.setProperty("--row", rowH + "px");
  host.classList.toggle("roomy", rowH >= 24);
  const top = host.getBoundingClientRect().top + window.scrollY;
  const avail = window.innerHeight - Math.min(top, window.innerHeight * 0.45) - 20;
  const any = S.ladders.values().next().value;
  const chrome = any && any.el.offsetHeight ? any.el.offsetHeight - any.dom.offsetHeight : LAD_CHROME;
  let rows = mobile ? 13 : Math.floor((avail / gridRows - chrome - (gridRows - 1) * LAD_GAP / gridRows) / rowH);
  rows = Math.max(gridRows > 1 ? 9 : 15, Math.min(41, rows));
  if (rows % 2 === 0) rows -= 1;
  LAYOUT = { rows, rowH, W: host.clientWidth };
  host.style.setProperty("--chart-h", rows * rowH + chrome - 60 + "px");
  for (const lad of S.ladders.values()) lad.resize();
  renderChart();
}

function placeChart(beside) {
  const chart = $("chart-panel");
  chart.hidden = !beside;
  if (beside && chart.parentElement !== $("ladders")) $("ladders").appendChild(chart);
  else if (!beside && chart.parentElement === $("ladders")) $("view-game").appendChild(chart);
}

function sparkline(id) {
  const xs = S.trades.filter((t) => t.m === id).slice(-40).map((t) => t.price);
  const w = 64, h = 20;
  if (xs.length < 2) return `<svg class="spark" width="${w}" height="${h}" aria-hidden="true"></svg>`;
  const lo = Math.min(...xs), hi = Math.max(...xs), r = hi - lo || 1;
  const pts = xs.map((v, i) => `${((i / (xs.length - 1)) * w).toFixed(1)},${(h - 2 - ((v - lo) / r) * (h - 4)).toFixed(1)}`).join(" ");
  const up = xs[xs.length - 1] >= xs[0];
  return `<svg class="spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true"><polyline points="${pts}" fill="none" stroke="var(${up ? "--bid" : "--ask"})" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/></svg>`;
}

class Ladder {
  constructor(id) {
    Object.assign(this, { id, center: null, step: 1, rows: LAYOUT.rows, rowH: LAYOUT.rowH, round: null, tick: null, acc: 0,
      drag: null, moved: false, autoStep: true, userAt: 0 });
    const el = document.createElement("section");
    el.className = "lad";
    el.dataset.m = id;
    el.innerHTML = `
      <div class="lad-head" title="Make this the active market (ticket and chart follow)">
        <div class="lad-top"><span class="lad-name"></span><span class="mult"></span><span class="lad-tail" hidden>⚠ fat tail</span><span class="spark-box"></span></div>
        <div class="lad-stats"></div>
      </div>
      <div class="lad-tools">
        <span class="qty"><button type="button" data-q="-1" aria-label="Smaller size">−</button><input class="lad-qty" value="1" inputmode="numeric" aria-label="Size for ladder clicks"><button type="button" data-q="1" aria-label="Bigger size">+</button></span>
        <select class="lad-step" aria-label="Price per row"></select>
        <span class="grow"></span><span class="hint">X cancel · C centre</span>
        <button type="button" class="ib lad-center" title="Re-centre (C)" aria-label="Re-centre">⌖</button>
        <button type="button" class="ib danger lad-cxl" title="Cancel my orders in this market (X)" aria-label="Cancel my orders in this market">✕</button>
      </div>
      <div class="dom-head"><span>My bids</span><span>Bids</span><span>Price</span><span>Asks</span><span>My asks</span></div>
      <div class="dom-wrap">
        <button type="button" class="dom-edge top" hidden></button>
        <div class="dom" tabindex="0"></div>
        <button type="button" class="dom-edge bottom" hidden></button>
      </div>
      <div class="lad-unlisted" hidden></div>`;
    this.el = el;
    this.dom = el.querySelector(".dom");
    this.dom.style.setProperty("--dom-h", this.rows * this.rowH + "px");
    this.wire();
  }
  q(sel) { return this.el.querySelector(sel); }
  get mk() { return mkt(this.id); }
  toT(px) { return Math.round(px / this.mk.tick); }
  fromT(t) { const tk = this.mk.tick, v = t * tk; return tk >= 1 ? Math.round(v) : Number(v.toFixed(decOf(tk))); }
  bDown(t) { return Math.floor(t / this.step) * this.step; }
  bUp(t) { return Math.ceil(t / this.step) * this.step; }
  clamp(c) { return Math.max(((this.rows - 1) / 2) * this.step, c); } // bottom row never below 0

  anchor() {
    const m = this.mk;
    if (m.best_bid != null && m.best_ask != null) return Math.round((this.toT(m.best_bid) + this.toT(m.best_ask)) / 2);
    if (m.best_bid != null) return this.toT(m.best_bid);
    if (m.best_ask != null) return this.toT(m.best_ask);
    if (m.last != null) return this.toT(m.last);
    if (m.mean > 0) return this.toT(m.mean);
    return null;
  }

  // Rows wide enough that the inside market and a sensible slice of the distribution fit on screen.
  idealStep(a) {
    const m = this.mk;
    const spreadT = m.best_bid != null && m.best_ask != null ? this.toT(m.best_ask) - this.toT(m.best_bid) : 0;
    const scaleT = S.pub.market?.kind === "fermi" && m.id === "main" ? a * 0.06 : (m.sd / m.tick) * 1.6;
    const target = Math.max(1, spreadT / Math.max(4, this.rows - 6), scaleT / this.rows);
    const base = STEP_MULTS.reduce((best, x) => (Math.abs(Math.log(x / target)) < Math.abs(Math.log(best / target)) ? x : best), 1);
    // Go finer when people quote finer (say 7.5 / 8.5 while rows are 2 apart), as long as the
    // inside market still fits on screen: every quoted price near the top of the book gets its own row.
    // Only with a two-sided market: a lone bid at 385,305 says nothing about the right row size.
    if (spreadT <= 0) return base;
    const fit = STEP_MULTS.find((x) => x >= spreadT / Math.max(2, this.rows - 4)) || base;
    return Math.min(base, Math.max(this.quoteGrain(), fit));
  }

  // Ticks of the prices near the inside market (best few levels each side).
  insideTicks() {
    const m = this.mk;
    return [...m.bids.slice(0, 3), ...m.asks.slice(0, 3)].map(([px]) => this.toT(px));
  }

  // The coarsest row size that still puts each of those prices exactly on a row.
  quoteGrain() {
    const ts = this.insideTicks();
    if (!ts.length) return STEP_MULTS[STEP_MULTS.length - 1];
    let g = 1;
    for (const x of STEP_MULTS) if (ts.every((t) => t % x === 0)) g = x;
    return g;
  }

  autoStepFor(a) {
    if (!this.autoStep || a == null) return;
    this.step = this.idealStep(a);
    this.q(".lad-step").value = String(this.step);
  }

  // Until the player picks a row size, keep it matched to the market. Never move rows under the
  // mouse (or right after a tap): a click meant for 40 must not land on 28.
  get steady() { return S.hoverM === this.id || Date.now() - this.userAt < 4000; }

  retuneStep() {
    if (!this.autoStep || this.center == null || this.steady) return;
    const a = this.anchor();
    if (a == null) return;
    const ideal = this.idealStep(a);
    const hides = ideal < this.step && this.insideTicks().some((t) => t % this.step !== 0);
    const m = this.mk;
    const spreadRows = m.best_bid != null && m.best_ask != null ? (this.toT(m.best_ask) - this.toT(m.best_bid)) / this.step : 0;
    const cramped = ideal > this.step && spreadRows > this.rows - 2; // bid and ask cannot both be on screen
    if (hides || cramped || ideal / this.step >= 4 || this.step / ideal >= 4) {
      this.step = ideal;
      this.q(".lad-step").value = String(ideal);
      this.center = this.clamp(this.bDown(a));
    }
  }

  recenter() {
    const a = this.anchor();
    if (a == null) return;
    this.autoStepFor(a);
    this.center = this.clamp(this.bDown(a));
    this.render();
  }

  scroll(rows) {
    if (this.center == null) return;
    this.userAt = Date.now();
    this.center = this.clamp(this.center + rows * this.step);
    this.render();
  }

  resize() {
    const { rows, rowH } = LAYOUT;
    if (rows === this.rows && rowH === this.rowH) return;
    this.rows = rows;
    this.rowH = rowH;
    this.dom.style.setProperty("--dom-h", rows * rowH + "px");
    this.render();
  }

  ensureRows() {
    const dom = this.dom;
    if (dom.childElementCount === this.rows && dom.firstElementChild.classList.contains("drow")) return;
    dom.innerHTML = Array.from({ length: this.rows }, () =>
      '<div class="drow"><div class="c-mb" data-act="cb"></div><div class="c-bid" data-act="b"></div>' +
      '<div class="c-px" data-act="px"></div><div class="c-ask" data-act="a"></div><div class="c-ma" data-act="ca"></div></div>').join("");
  }

  render() {
    const p = S.pub, me = S.me, m = this.mk;
    if (!p || !m) return;
    const el = this.el, tick = m.tick;
    el.classList.toggle("active", S.active === this.id);
    const nameEl = this.q(".lad-name");
    if (nameEl.textContent !== m.name) { nameEl.textContent = m.name; nameEl.title = m.desc || ""; }
    const multEl = this.q(".mult");
    const mt = fmtMult(m);
    if (multEl.textContent !== mt) {
      multEl.textContent = mt;
      multEl.title = m.mult == null ? "The estimation multiplier is fixed at the end of phase 1: 10 ÷ the reference price"
        : "Points per unit of price. One lot carries about 10 points of risk in every market";
    }
    this.q(".lad-tail").hidden = !m.tail;
    setHTML(this.q(".spark-box"), sparkline(this.id));
    if (this.tick !== tick) {
      this.tick = tick; this.step = 1; this.center = null;
      this.q(".lad-step").innerHTML = STEP_MULTS.map((x) => `<option value="${x}">${fmtNum(x * tick, 6)} / row</option>`).join("");
    }
    if (this.round !== p.round) { this.round = p.round; this.center = null; this.autoStep = true; }
    const unl = this.q(".lad-unlisted");
    unl.hidden = m.listed;
    if (!m.listed) unl.textContent = p.status === "settled" || p.phase >= 2
      ? `${m.name} did not list this round: the main market had no quotes at the end of phase 1.`
      : `${m.name} lists in phase 2, struck at the main market's mid at the end of phase 1.`;
    if (this.center == null) { const a = this.anchor(); if (a != null) { this.autoStepFor(a); this.center = this.clamp(this.bDown(a)); } }
    else { this.retuneStep(); this.center = this.clamp(this.center); } // never show prices below 0

    const bb = m.best_bid, ba = m.best_ask;
    const pos = me.pos?.[this.id] || 0, avg = me.avg?.[this.id];
    const mine = S.trades.filter((t) => t.m === this.id);
    const lastT = mine[mine.length - 1], prevT = mine[mine.length - 2];
    const dir = lastT && prevT ? Math.sign(lastT.price - prevT.price) : 0;
    setHTML(this.q(".lad-stats"), `
      <div class="stat"><span>Bid</span><b class="pos">${fmtPx(bb, tick)}</b></div>
      <div class="stat"><span>Ask</span><b class="neg">${fmtPx(ba, tick)}</b></div>
      <div class="stat"><span>Last</span><b class="${dir > 0 ? "pos" : dir < 0 ? "neg" : ""}">${fmtPx(m.last, tick)}${dir ? (dir > 0 ? " ▲" : " ▼") : ""}</b></div>
      <div class="stat"><span>Position</span><b class="${signCls(pos)}">${fmtSigned(pos, 0) || "0"}${pos && avg != null ? ` <small title="Average entry price">@ ${fmtAvg(avg, tick)}</small>` : ""}</b></div>`);

    const dom = this.dom;
    if (this.center == null) {
      setHTML(dom, me.role === "player" && p.status === "running"
        ? '<div class="dom-empty">No quotes yet.<br>Post one from the order ticket,<br>or wait for someone else.</div>'
        : '<div class="dom-empty">This market has no quotes.</div>');
      this.q(".dom-edge.top").hidden = this.q(".dom-edge.bottom").hidden = true;
      return;
    }
    dom._h = null;
    this.ensureRows();
    const bids = new Map(), asks = new Map(), myB = new Map(), myA = new Map();
    const add = (mp, k, v) => mp.set(k, (mp.get(k) || 0) + v);
    for (const [px, qn] of m.bids) add(bids, this.bDown(this.toT(px)), qn);
    for (const [px, qn] of m.asks) add(asks, this.bUp(this.toT(px)), qn);
    for (const o of me.orders) {
      if (o.m !== this.id) continue;
      o.side === "buy" ? add(myB, this.bDown(this.toT(o.price)), o.remaining) : add(myA, this.bUp(this.toT(o.price)), o.remaining);
    }
    const bbB = bb != null ? this.bDown(this.toT(bb)) : null;
    const baB = ba != null ? this.bUp(this.toT(ba)) : null;
    const lastB = m.last != null ? this.bDown(this.toT(m.last)) : null;
    const settleB = m.value != null ? this.bDown(this.toT(m.value)) : null;
    const avgB = pos && avg != null ? this.bDown(Math.floor(avg / tick + 1e-9)) : null;

    const half = (this.rows - 1) / 2;
    let top = this.center + half * this.step, bottom = this.center - half * this.step;
    // Follow the market: when the inside market has left the screen and the player is not using this ladder, re-centre.
    const touch = [bbB, baB].filter((b) => b != null);
    const off = (b) => b > top || b < bottom;
    const bothFit = bbB != null && baB != null && (baB - bbB) / this.step <= this.rows - 3;
    if (touch.length && !this.steady && (touch.every(off) || (bothFit && touch.some(off)))) {
      const a = this.anchor();
      if (a != null) {
        this.center = this.clamp(this.bDown(a));
        top = this.center + half * this.step;
        bottom = this.center - half * this.step;
      }
    }
    let maxQ = 1;
    for (let t = bottom; t <= top; t += this.step) maxQ = Math.max(maxQ, bids.get(t) || 0, asks.get(t) || 0);
    const rows = dom.children;
    for (let i = 0; i < this.rows; i++) {
      const t = top - i * this.step, row = rows[i];
      const bq = bids.get(t), aq = asks.get(t), mb = myB.get(t), ma = myA.get(t);
      let cls = "drow";
      if (bq) cls += " has-bid";
      if (aq) cls += " has-ask";
      if (t === bbB) cls += " best-bid";
      if (t === baB) cls += " best-ask";
      if (t === lastB || t === settleB) cls += " last";
      if (bbB != null && baB != null && t > bbB && t < baB) cls += " spread";
      if ((t / this.step) % 5 === 0) cls += " round";
      if (t === avgB) cls += " avg";
      if (row.classList.contains("flash")) cls += " flash";
      if (row.className !== cls) row.className = cls;
      row.dataset.t = t;
      const c = row.children;
      setHTML(c[0], mb ? `<span class="mine pill" title="Click to cancel these bids">${mb}<i>✕</i></span>` : "");
      setHTML(c[1], bq ? `<i class="bar" style="width:${(bq / maxQ) * 100}%"></i><span class="q">${bq}</span>` : "");
      setHTML(c[2], fmtPx(this.fromT(t), tick));
      setHTML(c[3], aq ? `<i class="bar" style="width:${(aq / maxQ) * 100}%"></i><span class="q">${aq}</span>` : "");
      setHTML(c[4], ma ? `<span class="mine pill" title="Click to cancel these asks">${ma}<i>✕</i></span>` : "");
    }
    const above = [], below = [];
    for (const [label, b] of [["ask", baB], ["bid", bbB], ["last", lastB], ["avg", avgB]]) {
      if (b == null) continue;
      if (b > top) above.push(`${label} ${fmtPx(this.fromT(b), tick)}`);
      else if (b < bottom) below.push(`${label} ${fmtPx(this.fromT(b), tick)}`);
    }
    const up = this.q(".dom-edge.top"), down = this.q(".dom-edge.bottom");
    up.hidden = !above.length; up.textContent = "▲ " + above.join(" · ");
    down.hidden = !below.length; down.textContent = "▼ " + below.join(" · ");
  }

  flashPrice(price) {
    if (this.center == null) return;
    const t = this.bDown(this.toT(price));
    const row = this.dom.querySelector(`.drow[data-t="${t}"]`);
    if (!row) return;
    row.classList.remove("flash");
    void row.offsetWidth;
    row.classList.add("flash");
    setTimeout(() => row.classList.remove("flash"), 900);
  }

  rowOf(target) {
    const row = target.closest(".drow");
    return row && row.dataset.t !== undefined ? Number(row.dataset.t) : null;
  }

  cancelRow(t, side) {
    const lo = side === "buy" ? this.fromT(t) : this.fromT(t - this.step + 1);
    const hi = side === "buy" ? this.fromT(t + this.step - 1) : this.fromT(t);
    send({ t: "cancel_at", m: this.id, side, lo, hi });
  }

  act(cell) {
    const t = this.rowOf(cell);
    if (t == null) return;
    const qty = Number(this.q(".lad-qty").value || 1);
    const a = cell.dataset.act;
    if (a === "b") send({ t: "order", m: this.id, side: "buy", price: this.fromT(t), qty });
    else if (a === "a") send({ t: "order", m: this.id, side: "sell", price: this.fromT(t), qty });
    else if (a === "cb" && cell.textContent) this.cancelRow(t, "buy");
    else if (a === "ca" && cell.textContent) this.cancelRow(t, "sell");
  }

  wire() {
    const dom = this.dom, el = this.el;
    dom.addEventListener("click", (e) => {
      if (this.moved) { this.moved = false; return; }
      setActive(this.id);
      const cell = e.target.closest("[data-act]");
      if (cell) this.act(cell);
    });
    // Right-click a price: cancel your orders there (bid side, ask side, or both from the price column).
    dom.addEventListener("contextmenu", (e) => {
      const cell = e.target.closest("[data-act]");
      const t = this.rowOf(e.target);
      if (!cell || t == null) return;
      e.preventDefault();
      const a = cell.dataset.act;
      if (a === "b" || a === "cb" || a === "px") this.cancelRow(t, "buy");
      if (a === "a" || a === "ca" || a === "px") this.cancelRow(t, "sell");
    });
    dom.addEventListener("wheel", (e) => {
      e.preventDefault();
      const h = this.rowH;
      this.acc += e.deltaMode === 1 ? e.deltaY * h : e.deltaY;
      const n = Math.trunc(this.acc / h);
      if (n) { this.acc -= n * h; this.scroll(-n * (e.shiftKey ? 5 : 1)); }
    }, { passive: false });
    dom.addEventListener("pointerdown", (e) => {
      this.userAt = Date.now(); // touch has no hover: hold the rows still around a tap too
      if (e.pointerType === "mouse" || this.center == null) return;
      this.drag = { y: e.clientY, center: this.center };
      this.moved = false;
    });
    dom.addEventListener("pointermove", (e) => {
      if (!this.drag) return;
      const rows = Math.round((e.clientY - this.drag.y) / this.rowH);
      if (Math.abs(e.clientY - this.drag.y) > 6) { this.moved = true; this.userAt = Date.now(); }
      const c = this.clamp(this.drag.center + rows * this.step);
      if (c !== this.center) { this.center = c; this.render(); }
    });
    const endDrag = () => { this.drag = null; setTimeout(() => { this.moved = false; }, 0); };
    dom.addEventListener("pointerup", endDrag);
    dom.addEventListener("pointercancel", endDrag);
    dom.addEventListener("keydown", (e) => {
      const k = { ArrowUp: 1, ArrowDown: -1, PageUp: this.rows - 2, PageDown: -(this.rows - 2) }[e.key];
      if (k) { e.preventDefault(); this.scroll(k); }
    });
    el.addEventListener("mouseenter", () => { S.hoverM = this.id; });
    el.addEventListener("mouseleave", () => { if (S.hoverM === this.id) { S.hoverM = null; this.render(); } });
    this.q(".lad-head").addEventListener("click", () => setActive(this.id));
    this.q(".lad-center").addEventListener("click", () => this.recenter());
    this.q(".lad-cxl").addEventListener("click", () => send({ t: "cancel_all", m: this.id }));
    this.q(".dom-edge.top").addEventListener("click", () => this.recenter());
    this.q(".dom-edge.bottom").addEventListener("click", () => this.recenter());
    this.q(".qty").addEventListener("click", (e) => {
      const b = e.target.closest("[data-q]");
      if (!b) return;
      const inp = this.q(".lad-qty");
      inp.value = String(Math.max(1, (Number(inp.value) || 1) + Number(b.dataset.q)));
    });
    this.q(".lad-step").addEventListener("change", (e) => {
      this.step = Number(e.target.value);
      this.autoStep = false; // the player chose a row size: keep it for this round
      this.userAt = Date.now();
      if (this.center != null) this.center = this.clamp(this.bDown(this.center));
      this.render();
    });
  }
}

function syncLadders() {
  const host = $("ladders");
  const ids = (S.pub.markets || []).map((m) => m.id);
  const before = [...S.ladders.keys()].join();
  for (const [id, lad] of S.ladders) if (!ids.includes(id)) { lad.el.remove(); S.ladders.delete(id); }
  ids.forEach((id, i) => {
    let lad = S.ladders.get(id);
    if (!lad) { lad = new Ladder(id); S.ladders.set(id, lad); }
    if (host.children[i] !== lad.el) host.insertBefore(lad.el, host.children[i] || null);
  });
  if ([...S.ladders.keys()].join() !== before || !host.style.gridTemplateColumns || Math.abs(host.clientWidth - (LAYOUT.W || 0)) > 2) layoutLadders();
}

function flashTrades() {
  const list = S.flash;
  S.flash = [];
  if (list.length > 30) return; // a reconnect backlog, not live prints
  for (const t of list) S.ladders.get(t.m)?.flashPrice(t.price);
}

function setActive(id) {
  if (!mkt(id)) id = "main";
  if (S.active === id) return;
  S.active = id;
  if ($("t-market").value !== id) $("t-market").value = id;
  for (const lad of S.ladders.values()) lad.el.classList.toggle("active", lad.id === id);
  renderTicketMarkets();
  renderChart();
}

/* keyboard trading: acts on the ladder under the mouse, else the active market */
document.addEventListener("keydown", (e) => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
  if (e.key === "?") { toggleKeys(); e.preventDefault(); return; }
  if (e.key === "Escape") { toggleKeys(false); return; }
  if ($("view-game").hidden || !S.pub) return;
  const id = S.hoverM || S.active;
  const lad = S.ladders.get(id), m = mkt(id);
  if (!lad || !m) return;
  const k = e.key.toLowerCase();
  const qty = Number(lad.q(".lad-qty").value) || 1;
  if (k === "c") lad.recenter();
  else if (k === "x") send({ t: "cancel_all", m: id });
  else if (k === "b") {
    if (m.best_ask == null) toast(`No offer to buy in ${m.name}`, "error");
    else send({ t: "order", m: id, side: "buy", price: m.best_ask, qty, ioc: true });
  } else if (k === "s") {
    if (m.best_bid == null) toast(`No bid to sell to in ${m.name}`, "error");
    else send({ t: "order", m: id, side: "sell", price: m.best_bid, qty, ioc: true });
  } else if (k === "j") {
    const bid = m.best_bid != null ? { price: m.best_bid, qty } : null;
    const ask = m.best_ask != null ? { price: m.best_ask, qty } : null;
    if (!bid && !ask) toast(`Nothing to join in ${m.name}`, "error");
    else send({ t: "quote", m: id, bid, ask });
  } else if (/^[1-9]$/.test(e.key)) {
    lad.q(".lad-qty").value = e.key;
  } else return;
  e.preventDefault();
});

function toggleKeys(show) {
  const panel = $("keys-panel");
  const open = show ?? panel.hidden;
  panel.hidden = !open;
  $("btn-keys").setAttribute("aria-expanded", String(open));
}
$("btn-keys").addEventListener("click", () => toggleKeys());
document.addEventListener("click", (e) => {
  if (!$("keys-panel").hidden && !e.target.closest("#keys-panel, #btn-keys")) toggleKeys(false);
});

/* sound cues: off by default; tones are synthesized, no files */
const Sound = {
  on: store.get("mm:sound") === true,
  ctx: null,
  ensure() {
    if (!this.ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      this.ctx = new AC();
    }
    if (this.ctx.state === "suspended") this.ctx.resume();
    return this.ctx;
  },
  play(notes, type = "sine") {
    if (!this.on) return;
    const ctx = this.ensure();
    if (!ctx) return;
    let t = ctx.currentTime + 0.01;
    for (const [f, d] of notes) {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.type = type;
      o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, t);
      g.gain.exponentialRampToValueAtTime(0.13, t + 0.012);
      g.gain.exponentialRampToValueAtTime(0.0001, t + d);
      o.connect(g).connect(ctx.destination);
      o.start(t);
      o.stop(t + d + 0.03);
      t += d * 0.85;
    }
  },
  fill(side) { this.play(side === "buy" ? [[880, 0.08], [1175, 0.12]] : [[660, 0.08], [495, 0.12]], "triangle"); },
  news() { this.play([[740, 0.07], [740, 0.09]]); },
  phase() { this.play([[523, 0.09], [659, 0.09], [784, 0.14]]); },
  closing() { this.play([[784, 0.11], [659, 0.11], [523, 0.22]]); },
};
const SPEAKER = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 5 6 9H3v6h3l5 4z"/>';
function renderSoundBtn() {
  const b = $("btn-sound");
  b.innerHTML = SPEAKER + (Sound.on ? '<path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M18.5 5.5a9 9 0 0 1 0 13"/></svg>' : '<path d="m16 9 5 6"/><path d="m21 9-5 6"/></svg>');
  b.title = Sound.on ? "Sound on" : "Sound off";
  b.setAttribute("aria-label", Sound.on ? "Turn sound off" : "Turn sound on");
  b.setAttribute("aria-pressed", String(Sound.on));
}
$("btn-sound").addEventListener("click", () => {
  Sound.on = !Sound.on;
  store.set("mm:sound", Sound.on);
  if (Sound.on) { Sound.ensure(); Sound.play([[660, 0.07], [880, 0.1]]); }
  renderSoundBtn();
});
document.addEventListener("pointerdown", () => { if (Sound.on) Sound.ensure(); }, { once: true });
renderSoundBtn();

let layoutTimer = null;
window.addEventListener("resize", () => { clearTimeout(layoutTimer); layoutTimer = setTimeout(layoutLadders, 80); });

/* ---------------- side panels ---------------- */
function renderTape() {
  const tape = $("tape");
  $("n-tape").textContent = S.trades.length || "";
  if (S.renderedTradeCount > S.trades.length || S.renderedTradeCount === 0) {
    tape.innerHTML = "";
    S.renderedTradeCount = 0;
  }
  const fresh = S.trades.slice(S.renderedTradeCount);
  if (!fresh.length) {
    if (!S.trades.length) tape.innerHTML = '<div class="empty">No trades yet</div>';
    return;
  }
  const animate = S.renderedTradeCount > 0;
  const html = fresh.map((t) => {
    const who = t.buyer ? ` <small>${esc(shortName(t.buyer))} ← ${esc(shortName(t.seller))}</small>` : "";
    return `<div class="trow${animate ? " fresh" : ""}"><span class="t">${fmtTime(t.ts)}</span>
      <span class="m">${esc(mktName(t.m))}${who}</span><span class="${t.aggr === "buy" ? "pos" : "neg"}">${t.aggr === "buy" ? "B" : "S"} ${t.qty}</span><span>${fmtPx(t.price, tickOf(t.m))}</span></div>`;
  }).reverse().join("");
  tape.insertAdjacentHTML("afterbegin", html);
  while (tape.children.length > 200) tape.lastChild.remove();
  S.renderedTradeCount = S.trades.length;
}

function renderMyOrders() {
  const me = S.me;
  $("n-orders").textContent = me.orders.length || "";
  setHTML($("my-orders"), me.orders.length ? me.orders.map((o) => `
    <div class="trow"><span class="${o.side === "buy" ? "pos" : "neg"}">${o.side === "buy" ? "Bid" : "Ask"}</span>
    <span class="m">${esc(mktName(o.m))}</span>
    <span>${o.remaining}${o.remaining !== o.qty ? "/" + o.qty : ""} @ ${fmtPx(o.price, tickOf(o.m))}</span>
    <button class="x" data-cancel="${o.id}" title="Cancel" aria-label="Cancel order">✕</button></div>`).join("")
    : '<div class="empty">No resting orders</div>');
}

function renderMyFills() {
  const fills = S.me.fills;
  $("n-fills").textContent = fills.length || "";
  setHTML($("my-fills"), fills.length ? fills.slice().reverse().map((f) => `
    <div class="trow"><span class="t">${fmtTime(f.ts)}</span>
    <span class="m">${esc(f.market || mktName(f.m))} <small>${f.maker ? "passive" : "aggressive"}${f.cp ? " · vs " + esc(shortName(f.cp)) : ""}</small></span>
    <span class="${f.side === "buy" ? "pos" : "neg"}">${f.side === "buy" ? "B" : "S"} ${f.qty}</span><span>${fmtPx(f.price, tickOf(f.m))}</span></div>`).join("")
    : '<div class="empty">You have not traded yet</div>');
}

$("tabs").addEventListener("click", (e) => {
  const b = e.target.closest(".tab");
  if (b) showTab(b.dataset.tab);
});
function showTab(name) {
  S.tab = name;
  document.querySelectorAll("#tabs .tab").forEach((x) => x.classList.toggle("on", x.dataset.tab === name));
  document.querySelectorAll(".tabpane").forEach((x) => { x.hidden = x.dataset.pane !== name; });
}

function markOf(m) {
  if (S.pub.status === "settled") return m.value;
  if (m.best_bid != null && m.best_ask != null) return (m.best_bid + m.best_ask) / 2;
  return m.last;
}

// Points P&L per market, marked at the mid (or last trade); settled markets at their settlement value.
function renderPnl() {
  const p = S.pub, me = S.me;
  if (me.role !== "player") {
    setHTML($("pnl-panel"), `<div class="box-h"><h3>${me.role === "moderator" ? "Moderator" : "Sitting out"}</h3></div>
      <p class="pnote" style="padding-top:12px">${me.role === "moderator" ? "You set this question and know the answer, so you are not trading this round." : "You are not trading this round."}</p>`);
    return;
  }
  const lim = p.settings.max_position;
  let total = 0, pending = false;
  const rows = (p.markets || []).map((m) => {
    const pos = me.pos[m.id] || 0, cash = me.cash[m.id] || 0, mark = markOf(m);
    let pts = null;
    if (!pos && !cash) pts = 0;
    else if (m.mult != null && mark != null) pts = m.mult * (cash + pos * mark);
    else pending = true;
    if (pts != null) total += pts;
    const pct = Math.min(50, (Math.abs(pos) / lim) * 50);
    const bar = `<span class="lim" title="Position ${pos} of ±${lim}"><i style="${pos >= 0 ? `left:50%;width:${pct}%;background:var(--bid)` : `left:${50 - pct}%;width:${pct}%;background:var(--ask)`}"></i></span>`;
    const avg = me.avg?.[m.id];
    return `<tr class="${!pos && !cash ? "zero" : ""}" data-m="${m.id}"><td title="${esc(m.name)}">${esc(m.name)}</td><td>${fmtSigned(pos, 0) || "0"}${bar}</td>
      <td>${pos && avg != null ? fmtAvg(avg, m.tick) : "–"}</td>
      <td class="${signCls(pts)}">${pts == null ? "tbd" : fmtSigned(pts, 1) || "0"}</td></tr>`;
  }).join("");
  const settled = p.status === "settled";
  setHTML($("pnl-panel"), `
    <div class="box-h"><h3>${settled ? "Round P&L" : "Marked P&L"}</h3><span class="chip">${settled ? "settled" : "at mid"}</span></div>
    <div class="pnl-big"><b class="${signCls(total)}">${fmtSigned(total, 1) || "0.0"}</b><small>points</small></div>
    <table class="ptable"><thead><tr><th>Market</th><th>Pos</th><th title="Average entry price of the open position">Avg</th><th>Pts</th></tr></thead><tbody>${rows}</tbody></table>
    <p class="pnote">One lot ≈ 10 pts of risk in any market. Limit ±${lim} per market, resting orders included.${pending ? " The answer's multiplier is fixed in phase 2." : ""}</p>`);
}
$("pnl-panel").addEventListener("click", (e) => { const r = e.target.closest("tr[data-m]"); if (r) setActive(r.dataset.m); });

function renderTicketMarkets() {
  const sel = $("t-market");
  const opts = (S.pub.markets || []).filter((m) => m.listed);
  const sig = opts.map((m) => m.id + ":" + m.name).join("|");
  if (sel.dataset.sig !== sig) {
    sel.innerHTML = opts.map((m) => `<option value="${m.id}">${esc(m.name)}</option>`).join("");
    sel.dataset.sig = sig;
  }
  if (sel.value !== S.active && opts.some((m) => m.id === S.active)) sel.value = S.active;
  const m = mkt(sel.value);
  if (m) $("q-bp").placeholder = $("q-ap").placeholder = `tick ${m.tick}`;
}

/* ---------------- chart (single market only) ---------------- */
function renderChart() {
  const p = S.pub, m = mkt(S.active) || mkt("main");
  const c = $("chart");
  if (!p || !m || $("chart-panel").hidden) return;
  $("chart-name").textContent = m.name;
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = c.clientHeight;
  if (!w || !h) return;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
  const ctx = c.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const trades = S.trades.filter((t) => t.m === m.id);
  const settleV = p.status === "settled" ? m.value : null;
  const vol = trades.reduce((a, t) => a + t.qty, 0);
  $("chart-stats").textContent = trades.length ? `${plural(trades.length, "trade")} · volume ${vol}` : "";
  const fg = cssVar("--muted"), line = cssVar("--line"), accent = cssVar("--accent");
  const d = decOf(m.tick) + 1;
  ctx.font = `11px ${cssVar("--font-num")}`;
  if (!trades.length) {
    ctx.fillStyle = fg;
    ctx.textAlign = "center";
    ctx.fillText("The price line appears after the first trade", w / 2, h / 2);
    return;
  }
  const prices = trades.map((t) => t.price);
  for (const v of [settleV, m.best_bid, m.best_ask]) if (v != null) prices.push(v);
  let lo = Math.min(...prices), hi = Math.max(...prices);
  if (hi === lo) { hi += 1; lo -= 1; }
  const pad = (hi - lo) * 0.12;
  lo -= pad; hi += pad;
  const labelW = Math.max(...[lo, hi, settleV ?? lo].map((v) => ctx.measureText((settleV != null ? "settle " : "") + fmtNum(v, d)).width));
  const L = 8, R = Math.max(56, Math.ceil(labelW) + 12), T = 10, B = 10;
  const x = (i) => L + (trades.length === 1 ? (w - L - R) / 2 : (i / (trades.length - 1)) * (w - L - R));
  const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (h - T - B);
  ctx.strokeStyle = line; ctx.fillStyle = fg; ctx.lineWidth = 1; ctx.textAlign = "left"; ctx.textBaseline = "middle";
  for (let k = 0; k <= 4; k++) {
    const v = lo + ((hi - lo) * k) / 4;
    const yy = Math.round(y(v)) + 0.5;
    ctx.beginPath(); ctx.moveTo(L, yy); ctx.lineTo(w - R, yy); ctx.stroke();
    ctx.fillText(fmtNum(v, d), w - R + 6, yy);
  }
  ctx.setLineDash([3, 4]);
  ctx.strokeStyle = cssVar("--line-2");
  for (let i = 1; i < trades.length; i++) {
    if (trades[i].phase !== trades[i - 1].phase) {
      const xx = Math.round((x(i) + x(i - 1)) / 2) + 0.5;
      ctx.beginPath(); ctx.moveTo(xx, T); ctx.lineTo(xx, h - B); ctx.stroke();
    }
  }
  ctx.setLineDash([]);
  // area + line
  const grad = ctx.createLinearGradient(0, T, 0, h - B);
  grad.addColorStop(0, accent + "38"); grad.addColorStop(1, accent + "00");
  ctx.beginPath();
  trades.forEach((t, i) => (i ? ctx.lineTo(x(i), y(t.price)) : ctx.moveTo(x(i), y(t.price))));
  ctx.lineTo(x(trades.length - 1), h - B); ctx.lineTo(x(0), h - B); ctx.closePath();
  ctx.fillStyle = grad; ctx.fill();
  ctx.strokeStyle = accent; ctx.lineWidth = 1.8; ctx.lineJoin = "round";
  ctx.beginPath();
  trades.forEach((t, i) => (i ? ctx.lineTo(x(i), y(t.price)) : ctx.moveTo(x(i), y(t.price))));
  ctx.stroke();
  const lastI = trades.length - 1;
  ctx.fillStyle = accent;
  ctx.beginPath(); ctx.arc(x(lastI), y(trades[lastI].price), 3.5, 0, Math.PI * 2); ctx.fill();
  if (settleV != null) {
    const yy = Math.round(y(settleV)) + 0.5;
    ctx.strokeStyle = cssVar("--warn"); ctx.lineWidth = 1.5; ctx.setLineDash([6, 4]);
    ctx.beginPath(); ctx.moveTo(L, yy); ctx.lineTo(w - R, yy); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = cssVar("--warn");
    ctx.fillText("settle " + fmtNum(settleV, d), w - R + 6, Math.min(h - 8, Math.max(8, yy)));
  }
}

/* ---------------- results ---------------- */
function renderResults() {
  const p = S.pub, me = S.me, m = p.market;
  const v = p.final.value;
  $("r-eyebrow").textContent = `Settlement · ${m.title}`;
  $("r-value").innerHTML = `${fmtNum(v, 4)}${m.unit ? ` <small>${esc(m.unit)}</small>` : ""}`;
  const note = $("r-note");
  note.classList.toggle("text", m.kind !== "random");
  if (m.kind === "random") {
    const isDie = m.source === "dice";
    setHTML(note, p.final.items.map((it) => cardHTML(it, isDie)).join("<span>+</span>") + `<span>= ${fmtNum(v, 0)}</span>`);
  } else if (m.kind === "events") {
    setHTML(note, `<div>Started at ${fmtNum(p.final.base, 1)} · ${plural(p.final.news.length, "news item")} · settles at ${fmtNum(v, 1)}</div>` + newsListHTML(p.final.news, new Set()));
  } else {
    setHTML(note, p.final.note ? esc(p.final.note) : "");
  }
  setHTML($("r-values"), (p.markets || []).filter((x) => x.value != null)
    .map((x) => `<div class="vchip" title="${esc(x.desc || "")}"><span>${esc(x.name)}</span><b>${fmtNum(x.value, 4)}</b></div>`).join(""));

  const mine = p.results.find((r) => r.id === me.id);
  const hasReview = !!me.review;
  const actions = `<div class="res-actions">${me.is_host ? '<button class="btn primary" data-action="lobby">Back to the lobby</button>' : '<span class="muted-sm">Waiting for the host to start the next round…</span>'}
    ${hasReview ? `<button class="btn" data-action="review" aria-expanded="${!$("review").hidden}">${$("review").hidden ? "Open full review" : "Hide full review"}</button>` : ""}
    <button class="btn" data-action="trades" aria-expanded="${!!S.showDesk}">${S.showDesk ? "Hide the final books and trades" : "Show the final books and trades"}</button></div>`;
  if (mine) {
    const by = mine.by_market || {};
    const ids = Object.keys(by);
    const maxAbs = Math.max(1, ...ids.map((id) => Math.abs(by[id].pnl)));
    const bars = ids.map((id) => {
      const x = by[id].pnl, wpct = (Math.abs(x) / maxAbs) * 50;
      return `<div><span title="${esc(mktName(id))}">${esc(mktName(id))}</span><span class="track"><i style="${x >= 0 ? `left:50%;width:${wpct}%;background:var(--bid)` : `left:${50 - wpct}%;width:${wpct}%;background:var(--ask)`}"></i></span><em class="${signCls(x)}">${fmtSigned(x, 1) || "0"}</em></div>`;
    }).join("");
    setHTML($("r-mine"), `
      <div class="mine-top"><div><div class="eyebrow">Your round</div><b class="${signCls(mine.pnl)}">${fmtSigned(mine.pnl, 1) || "0.0"}</b> <span class="rank">pts</span></div>
        <div class="rank">#<b>${mine.rank}</b> of ${p.results.length}</div></div>
      ${ids.length ? `<div class="bym">${bars}</div>` : '<p class="muted-sm" style="margin:0">You did not trade this round.</p>'}
      <div class="mine-meta"><span>${plural(mine.trades, "trade")}</span><span>${plural(mine.volume, "lot")} traded</span></div>
      ${reviewSummaryHTML(me.review, p)}
      ${actions}`);
  } else {
    setHTML($("r-mine"), `<div><div class="eyebrow">Your round</div><p style="margin:8px 0 0">${me.role === "moderator" ? "You moderated this round." : "You sat out this round."}</p></div>${actions}`);
  }

  const total = p.results.reduce((a, r) => a + r.pnl, 0);
  $("r-sum").textContent = p.results.length ? `sum ${Math.abs(total) < 0.05 ? "0.0" : fmtSigned(total, 1)} pts (zero-sum)` : "";
  const byId = new Map(p.players.map((pl) => [pl.id, pl]));
  const R = p.results;
  const pod = (r, k) => {
    if (!r) return `<div class="pod ghost p${k}"><div class="stand">${k}</div></div>`;
    const pl = byId.get(r.id) || { name: r.name, bot: r.bot };
    return `<div class="pod p${k}">${avatar(pl)}<span class="who">${esc(shortName(r.name))}</span><span class="pts ${signCls(r.pnl)}">${fmtSigned(r.pnl, 1) || "0.0"}</span><div class="stand">${k}</div></div>`;
  };
  setHTML($("r-podium"), R.length ? pod(R[1], 2) + pod(R[0], 1) + pod(R[2], 3) : "");
  setHTML($("r-table"), R.map((r) => {
    const pl = byId.get(r.id) || { name: r.name, bot: r.bot };
    return `<tr class="${r.id === me.id ? "me" : ""}"><td>${r.rank}</td>
      <td><span class="pl">${avatar(pl)}${esc(shortName(r.name))}${r.bot ? ` <span class="badge lvl-${esc(pl.level || "normal")}">${esc(pl.level || "normal")} bot</span>` : ""}${r.id === me.id ? ' <span class="badge host">you</span>' : ""}</span></td>
      <td class="${signCls(r.pnl)}">${fmtSigned(r.pnl, 1) || "0.0"}</td><td class="${signCls(pl.total_pnl)}">${fmtSigned(pl.total_pnl, 1) || "0.0"}</td><td>${r.volume}</td></tr>`;
  }).join("") || '<tr><td></td><td colspan="4" style="color:var(--muted)">Nobody traded this round</td></tr>');
  renderBotReview();
  if (S.reviewRound !== p.round) { S.reviewRound = p.round; $("review").hidden = true; S.reviewAll = false; }
  else if (!$("review").hidden) renderReview();
}

/* ---------------- post-round review ----------------
   Recorded on the server during the round and sent only after settlement. Layer 1 is the summary in
   "Your round"; layer 2 opens on demand; sections that don't apply are left out. */
function parityApplies(p) {
  const ids = new Set((p.markets || []).filter((m) => m.listed).map((m) => m.id));
  return ids.has("main") && ids.has("call") && ids.has("put");
}

function reviewSummaryHTML(rv, p) {
  if (!rv) return "";
  if (!rv.fills.length) return "";  // "You did not trade this round" is already said above
  const mid = p.market.kind === "fermi";
  const tiles = [
    [mid ? "Edge vs mid" : "Edge", rv.edge, "Judgement: what your trades were worth when you made them"],
    ["Luck", rv.luck, "What the rest of the round's information did to you"],
  ];
  if (rv.maker_lots) tiles.push(["After hits", rv.markout_per_lot, "Average points per lot, 10 s after your quotes were hit", "/lot"]);
  const arbs = p.arbs || [];
  if (parityApplies(p)) tiles.push(["Parity gaps", arbs.length, "Call − Put strayed from main − strike", "", true]);
  const tilesHTML = tiles.map(([k, v, title, unit = "", plain = false]) =>
    `<div class="rv-tile" title="${esc(title)}"><span>${k}</span><b class="${plain ? "" : signCls(v)}">${plain ? v : (fmtSigned(v, 1) || "0.0") + (unit ? `<small>${unit}</small>` : "")}</b></div>`).join("");
  const lines = [];
  const E = fmtSigned(rv.edge, 1), L = fmtSigned(rv.luck, 1);
  const vs = mid ? " (against the market mid, since an estimate has no fair value until it settles)" : "";
  if (rv.edge >= 0 && rv.luck < 0) lines.push(`Your trades were well priced (${E})${vs}, but the rest of the round went against you (${L}).`);
  else if (rv.edge >= 0) lines.push(`Your trades were well priced (${E})${vs}, and the rest of the round helped too (${L}).`);
  else if (rv.luck >= 0) lines.push(`You traded at worse than fair prices (${E})${vs}; the rest of the round bailed you out (${L}).`);
  else lines.push(`You traded at worse than fair prices (${E})${vs}, and the rest of the round didn't help (${L}).`);
  if (rv.maker_lots >= 3 && rv.markout_per_lot != null && rv.markout_per_lot < -1) lines.push("When your quotes were hit, the price usually moved against you: quote wider, or pull quotes sooner when news is due.");
  else if (arbs.length) lines.push(`${plural(arbs.length, "parity gap")} between Call, Put and the main market went untaken.`);
  return `<div class="rv-summary">${tilesHTML}</div><p class="rv-insight">${lines.map(esc).join(" ")}</p>`;
}

function payoffAt(spec, x) {
  switch (spec?.type) {
    case "main": return x;
    case "call": return Math.max(x - spec.k, 0);
    case "put": return Math.max(spec.k - x, 0);
    case "straddle": return Math.abs(x - spec.k);
    case "binary": return x > spec.k ? 100 : 0;
    case "band": return x > spec.lo && x < spec.hi ? 100 : 0;
    default: return null;
  }
}

function svgChart({ w = 560, h = 220, xs, series, xLabel, xFmt, yFmt, vlines = [], points = [], log = false }) {
  const L = 48, R = 12, T = 12, B = 26;
  const all = series.flatMap((s) => s.ys).concat(points.map((p) => p.y)).filter((v) => v != null && isFinite(v));
  let lo = Math.min(...all), hi = Math.max(...all);
  if (series.some((s) => s.zero)) { lo = Math.min(lo, 0); hi = Math.max(hi, 0); }
  if (hi === lo) { hi += 1; lo -= 1; }
  const pad = (hi - lo) * 0.08; lo -= pad; hi += pad;
  const tx = log ? Math.log : (v) => v;
  const x0 = tx(xs[0]), x1 = tx(xs[xs.length - 1]);
  const X = (v) => L + ((tx(v) - x0) / (x1 - x0 || 1)) * (w - L - R);
  const Y = (v) => T + (1 - (v - lo) / (hi - lo)) * (h - T - B);
  let g = "";
  for (let k = 0; k <= 4; k++) {
    const v = lo + ((hi - lo) * k) / 4;
    g += `<line x1="${L}" x2="${w - R}" y1="${Y(v)}" y2="${Y(v)}" class="g-grid"/><text x="${L - 6}" y="${Y(v) + 4}" text-anchor="end" class="g-tick">${yFmt(v)}</text>`;
  }
  if (series.some((s) => s.zero)) g += `<line x1="${L}" x2="${w - R}" y1="${Y(0)}" y2="${Y(0)}" class="g-axis"/>`;
  for (let k = 0; k <= 4; k++) {
    const v = log ? Math.exp(x0 + ((x1 - x0) * k) / 4) : xs[0] + ((xs[xs.length - 1] - xs[0]) * k) / 4;
    g += `<text x="${X(v)}" y="${h - 8}" text-anchor="middle" class="g-tick">${xFmt(v)}</text>`;
  }
  for (const vl of vlines) g += `<line x1="${X(vl.x)}" x2="${X(vl.x)}" y1="${T}" y2="${h - B}" class="${vl.cls}"/>${vl.label ? `<text x="${X(vl.x) + 4}" y="${T + 10}" class="g-tick">${esc(vl.label)}</text>` : ""}`;
  for (const s of series) {
    let d = "";
    xs.forEach((x, i) => { const y = s.ys[i]; if (y == null) return; d += (d ? "L" : "M") + X(x).toFixed(1) + "," + Y(y).toFixed(1); });
    g += `<path d="${d}" class="${s.cls}"/>`;
  }
  for (const pt of points) g += `<circle cx="${X(pt.x)}" cy="${Y(pt.y)}" r="4" class="${pt.cls}"><title>${esc(pt.title || "")}</title></circle>`;
  return `<svg class="rv-svg" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(xLabel)}">${g}</svg>`;
}

function renderReview() {
  const p = S.pub, me = S.me, rv = me.review, m = p.market;
  if (!rv || p.status !== "settled") return;
  const v = p.final.value;
  const markets = p.markets || [];

  // 1. risk at the end: P&L against where it could have settled
  const axis = markets.filter((c) => c.listed && payoffAt(c.spec, 1) != null && ((me.pos[c.id] || 0) || (me.cash[c.id] || 0)));
  const stats = markets.filter((c) => c.listed && c.spec?.type === "stat" && (me.pos[c.id] || 0));
  let lo, hi, log = false;
  if (m.kind === "random") { lo = m.count; hi = m.count * (m.source === "dice" ? p.settings.sides : 13); }
  else if (m.kind === "events") { lo = 0; hi = 100; }
  else {
    const ref = [v, ...axis.map((c) => c.spec.k ?? c.spec.lo).filter((x) => x > 0), ...axis.map((c) => me.avg?.[c.id]).filter((x) => x > 0)];
    lo = Math.min(...ref) / 3; hi = Math.max(...ref) * 3; log = lo > 0;
  }
  const n = 240;
  const xs = Array.from({ length: n + 1 }, (_, i) => (log ? Math.exp(Math.log(lo) + ((Math.log(hi) - Math.log(lo)) * i) / n) : lo + ((hi - lo) * i) / n));
  const total = (x) => axis.reduce((a, c) => a + (c.mult || 0) * ((me.cash[c.id] || 0) + (me.pos[c.id] || 0) * payoffAt(c.spec, x)), 0);
  let pnlHTML;
  if (!axis.length && !stats.length) pnlHTML = `<p class="muted-sm">You held no position at the end.</p>`;
  else {
    pnlHTML = axis.length ? svgChart({ xs, series: [{ ys: xs.map(total), cls: "g-line", zero: true }], xLabel: "Points against settlement value",
      xFmt: (x) => fmtNum(x, x < 10 ? 1 : 0), yFmt: (y) => fmtSigned(y, 0) || "0", log,
      vlines: [{ x: v, cls: "g-settle", label: `settled ${fmtNum(v, 2)}` }],
      points: [{ x: v, y: total(v), cls: "g-dot", title: `At ${fmtNum(v, 2)}: ${fmtSigned(total(v), 1)} pts` }] }) : "";
    if (axis.length) pnlHTML += `<p class="muted-sm">Includes ${axis.map((c) => esc(c.name)).join(", ")}. At the actual settlement: <b class="${signCls(total(v))}">${fmtSigned(total(v), 1) || "0"} pts</b>.</p>`;
    if (stats.length) pnlHTML += `<p class="muted-sm">${stats.map((c) => `${esc(c.name)}: ${fmtSigned(me.pos[c.id], 0)} lots, ${fmtSigned((c.mult || 0) * me.pos[c.id], 2)} pts per unit it settles higher`).join(" · ")} (not on this axis).</p>`;
  }
  setHTML($("rv-pnl"), pnlHTML);

  // 2. price timeline with your fills
  const tr = S.trades.filter((t) => t.m === "main");
  const mine = rv.fills.filter((f) => f.m === "main");
  if (tr.length < 2) setHTML($("rv-time"), `<p class="muted-sm">Too few trades in the main market to draw.</p>`);
  else {
    const t0 = tr[0].ts, t1 = tr[tr.length - 1].ts;
    const txs = tr.map((t) => t.ts);
    const phases = [];
    for (let i = 1; i < tr.length; i++) if (tr[i].phase !== tr[i - 1].phase) phases.push({ x: (tr[i].ts + tr[i - 1].ts) / 2, cls: "g-phase" });
    const mmss = (ms) => { const s2 = Math.round((ms - t0) / 1000); return `${Math.floor(s2 / 60)}:${String(s2 % 60).padStart(2, "0")}`; };
    setHTML($("rv-time"), svgChart({ xs: txs, series: [{ ys: tr.map((t) => t.price), cls: "g-line" }], xLabel: "Main market trades over time",
      xFmt: mmss, yFmt: (y) => fmtNum(y, 1), vlines: phases,
      points: mine.filter((f) => f.ts >= t0 && f.ts <= t1).map((f) => ({ x: f.ts, y: f.price, cls: f.side === "buy" ? "g-buy" : "g-sell", title: `${f.side === "buy" ? "Bought" : "Sold"} ${f.qty} @ ${f.price}` })) })
      + `<p class="muted-sm"><span class="lg buy"></span>your buys <span class="lg sell"></span>your sells <span class="lg ph"></span>phase change · settled at ${fmtNum(v, 2)}</p>`);
  }

  // 3. trade quality: best and worst few (or all)
  const scored = rv.fills.filter((f) => f.edge != null).slice().sort((a, b) => b.edge - a.edge);
  let rows = scored;
  if (!S.reviewAll && scored.length > 6) rows = [...scored.slice(0, 3), null, ...scored.slice(-3)];
  $("rv-trades-note").textContent = `${plural(rv.fills.length, "fill")} · edge ${fmtSigned(rv.edge, 1) || "0"} pts`;
  setHTML($("rv-trades"), scored.length ? `<div class="table-wrap"><table class="rtable rv-table"><thead><tr><th>Time</th><th>Market</th><th>Trade</th><th>${m.kind === "fermi" ? "Fair / mid" : "Fair then"}</th><th>Edge</th></tr></thead><tbody>${
    rows.map((f) => f ? `<tr><td>${fmtTime(f.ts)}</td><td>${esc(mktName(f.m))}${f.maker ? ' <span class="badge">passive</span>' : ""}</td>
      <td class="${f.side === "buy" ? "pos" : "neg"}">${f.side === "buy" ? "B" : "S"} ${f.qty} @ ${fmtPx(f.price, tickOf(f.m))}</td>
      <td>${fmtNum(f.fair, 2)}${f.fair_kind === "mid" ? ' <small class="muted-sm">mid</small>' : ""}</td>
      <td class="${signCls(f.edge)}">${fmtSigned(f.edge, 1) || "0"}</td></tr>` : `<tr><td></td><td colspan="4" class="muted-sm">…</td></tr>`).join("")
  }</tbody></table></div>${scored.length > 6 ? `<button class="link-btn" data-show-all>${S.reviewAll ? "Show best and worst only" : `Show all ${scored.length}`}</button>` : ""}
    <p class="muted-sm">Edge = multiplier × (fair − price) per lot, from what was public at that moment${m.kind === "fermi" ? "; for an estimate, the market mid stands in for fair" : ""}.</p>`
    : `<p class="muted-sm">No priced trades to show.</p>`);

  // 4. markouts after passive fills
  const makers = rv.fills.filter((f) => f.maker && f.markout_pts != null).sort((a, b) => a.markout_pts - b.markout_pts);
  $("rv-markout-box").hidden = !makers.length;
  const mo = rv.markout_per_lot;
  const moText = Math.abs(mo) < 0.05 ? "barely moved" : `moved <b class="${signCls(mo)}">${fmtNum(Math.abs(mo), 2)} pts per lot ${mo < 0 ? "against you" : "in your favour"}</b>`;
  if (makers.length) setHTML($("rv-markout"), `<p>Ten seconds after your quotes were hit (${plural(rv.maker_lots, "lot")}), the mid ${moText} on average${mo < -0.5 ? ": the traders hitting you tended to know something" : ""}.</p>
    <ul class="rv-list">${makers.slice(0, 3).map((f) => `<li>${fmtTime(f.ts)} · ${esc(mktName(f.m))} · ${f.side === "buy" ? "your bid" : "your offer"} at ${fmtPx(f.price, tickOf(f.m))} hit · <span class="${signCls(f.markout_pts)}">${fmtSigned(f.markout_pts, 1)} pts</span></li>`).join("")}</ul>`);

  // 5. parity gaps
  const arbs = p.arbs || [];
  $("rv-arbs-box").hidden = !parityApplies(p);
  setHTML($("rv-arbs"), arbs.length ? `<ul class="rv-list">${arbs.map((a) => `<li>${fmtTime(a.ts)} · phase ${a.phase} · gap ${fmtNum(a.gap, 2)} · ${esc(a.how)}</li>`).join("")}</ul>
    <p class="muted-sm">Call − Put should equal main − strike (${fmtNum(arbs[0].k, 2)}). Doing all three legs locks in the gap, in price units.</p>`
    : `<p class="muted-sm">No parity gaps wider than the threshold this round.</p>`);
}

$("results").addEventListener("click", (e) => {
  if (e.target.closest("[data-show-all]")) { S.reviewAll = !S.reviewAll; renderReview(); return; }
  const a = e.target.closest("[data-action]");
  if (!a) return;
  if (a.dataset.action === "lobby") send({ t: "lobby" });
  if (a.dataset.action === "trades") {
    S.showDesk = !S.showDesk;
    renderGame(S.pub.status);
    if (S.showDesk) { showTab("tape"); $("desk").scrollIntoView({ behavior: "smooth", block: "start" }); }
  }
  if (a.dataset.action === "review") {
    $("review").hidden = !$("review").hidden;
    a.textContent = $("review").hidden ? "Open full review" : "Hide full review";
    a.setAttribute("aria-expanded", String(!$("review").hidden));
    if (!$("review").hidden) { renderReview(); $("review").scrollIntoView({ behavior: "smooth", block: "start" }); }
  }
});

function renderBotReview() {
  const p = S.pub, rows = p.bot_review || [];
  $("bot-review").hidden = !rows.length;
  if (!rows.length) return;
  const v = p.final.value;
  const all = rows.flatMap((r) => [r.history[0][0], r.history[0][2], r.history.at(-1)[0], r.history.at(-1)[2]]).concat(v);
  const useLog = p.market.kind === "fermi" && all.every((x) => x > 0) && Math.max(...all) / Math.min(...all) > 20;
  const tf = useLog ? Math.log : (x) => x;
  let lo = Math.min(...all.map(tf)), hi = Math.max(...all.map(tf));
  if (hi === lo) { hi += 1; lo -= 1; }
  const pad = (hi - lo) * 0.04;
  lo -= pad; hi += pad;
  const pct = (x) => (((tf(x) - lo) / (hi - lo)) * 100).toFixed(2) + "%";
  const span = (a, b) => `left:${pct(a)};width:calc(${pct(b)} - ${pct(a)})`;
  const sig = (x) => Number(x).toLocaleString("en-US", { maximumSignificantDigits: 3 });
  const html = rows.map((r) => {
    const [s0, , s2] = r.history[0], [e0, , e2] = r.history.at(-1);
    const hit = e0 <= v && v <= e2;
    const why = hit ? "✓ hit" : v < e0 ? "✗ too high" : "✗ too low";
    const lvl = p.players.find((pl) => pl.name === r.name)?.level;
    return `<div class="ci-row"><span>${esc(shortName(r.name))}${lvl ? ` <small class="muted-sm">${esc(lvl)}</small>` : ""}</span>
      <span class="ci-track" title="Start ${sig(s0)}–${sig(s2)}; end ${sig(e0)}–${sig(e2)}"><i class="w" style="${span(s0, s2)}"></i><i class="n" style="${span(e0, e2)}"></i><i class="truth" style="left:${pct(v)}"></i></span>
      <small>${sig(e0)}–${sig(e2)} <b class="${hit ? "hit" : "miss"}">${why}</b></small></div>`;
  }).join("");
  const inv = (t) => (useLog ? Math.exp(t) : t);
  setHTML($("bot-review-rows"), html + `<div class="ci-axis"><span>${sig(inv(lo + pad))}</span><span>truth ${sig(v)}${useLog ? " · log scale" : ""}</span><span>${sig(inv(hi - pad))}</span></div>`);
}

/* ---------------- guided tutorial ----------------
   Only in rooms created with "Practice with a guided tutorial". Each step either waits for the player
   to do something (it advances by itself) or has a Next button. Skip ends it for this room. */
const COACH = [
  { text: "Welcome to the practice room. Three slow bots will trade against you on the sum of 5 cards. Press Start round when you're ready.",
    wait: "Waiting for you to start the round", done: (p) => p.status !== "lobby" },
  { freeze: true, text: "This is the price ladder. Prices run down the middle; buyers' bids sit on the left in green, sellers' asks on the right in red. The rows with a coloured edge are the best bid and the best ask.",
    next: true },
  { freeze: true, text: "Post a bid: click the left half of a row a little below the best bid. It rests in the book until someone sells to you.",
    wait: "Waiting for your bid", done: (p, me) => me.orders.some((o) => o.side === "buy") },
  { freeze: true, text: "Your order shows as a blue tag in the My bids column. Click the tag to cancel it.",
    wait: "Waiting for you to cancel", done: (p, me) => !me.orders.some((o) => o.side === "buy") },
  { freeze: true, text: "Now buy right away: hover over the ladder and press B. That buys at the best ask, the cheapest price someone is selling at.",
    wait: "Waiting for a trade", done: (p, me, base) => me.fills.length > base.fills },
  { freeze: true, text: "Your position and average entry price now show in the ladder header and in Marked P&L on the right; the dashed AVG line marks your average on the ladder.",
    next: true },
  { text: "When the phase timer runs out, one card turns over at the top. Use it to rethink what the sum is worth and move your quotes: orders are not cancelled for you.",
    wait: "Waiting for the next phase", done: (p) => p.phase >= 2 || p.closing || p.status === "settled" },
  { text: "Keep trading through the remaining phases. After the last one, a short closing period turns over the last card and adds no new information, then everything settles.",
    wait: "Waiting for the round to settle", done: (p) => p.status === "settled" },
  { text: "Round over. Your result and a short review are at the top; open the full review to see where your points came from. That's the tutorial: start another round from the lobby whenever you like.",
    finish: true },
];

function coachState() {
  const key = "mm:coach:" + S.pub.code;
  return { key, st: store.get(key) || { step: 0, done: false, base: null } };
}

function renderCoach() {
  const p = S.pub, me = S.me, box = $("coach");
  if (!p || !p.settings.tutorial || me.role !== "player") { box.hidden = true; return; }
  const { key, st } = coachState();
  if (st.done) { box.hidden = true; syncFreeze(false); return; }
  let step = COACH[st.step];
  // advance through any steps whose goal is already met
  while (step && step.done && step.done(p, me, st.base || { fills: me.fills.length })) {
    st.step += 1;
    st.base = { fills: me.fills.length };
    step = COACH[st.step];
  }
  if (!st.base) st.base = { fills: me.fills.length };
  store.set(key, st);
  if (!step) { box.hidden = true; syncFreeze(false); return; }
  box.hidden = false;
  // Practice steps freeze the round (timer, news and bots) once the market has a bid and an offer.
  const main = (p.markets || [])[0];
  const open = main && main.best_bid != null && main.best_ask != null;
  const freezing = !!step.freeze && p.status === "running" && (open || p.paused_left != null);
  $("coach-step").textContent = `Tutorial · step ${st.step + 1} of ${COACH.length}`;
  setHTML($("coach-text"), esc(step.text));
  $("coach-wait").textContent = step.freeze && p.status === "running" && !freezing ? "Waiting for the market to open…"
    : freezing ? (step.wait ? step.wait + " · round paused" : "Round paused while you read") : (step.wait || "");
  syncFreeze(freezing);
  $("coach-next").hidden = !(step.next || step.finish);
  $("coach-next").textContent = step.finish ? "Finish" : "Next";
}

let freezeSent = null;
function syncFreeze(on) {
  const p = S.pub;
  if (!p || !p.settings.tutorial || !S.me?.is_host || p.status !== "running") { freezeSent = null; return; }
  const paused = p.paused_left != null;
  if (on === paused) { freezeSent = null; return; }
  if (freezeSent === on) return;  // already asked; wait for the server's answer
  freezeSent = on;
  send({ t: "pause", on });
}

$("coach-next").addEventListener("click", () => {
  const { key, st } = coachState();
  const step = COACH[st.step];
  if (step?.finish) st.done = true;
  else { st.step += 1; st.base = { fills: S.me.fills.length }; }
  store.set(key, st);
  renderCoach();
});
$("coach-skip").addEventListener("click", () => {
  const { key, st } = coachState();
  st.done = true;
  store.set(key, st);
  syncFreeze(false);
  renderCoach();
});

/* ---------------- trading actions ---------------- */
const num = (id) => $(id).value.trim();

function submitQuote() {
  const bp = num("q-bp"), ap = num("q-ap"), bq = num("q-bq"), aq = num("q-aq");
  const bid = bp !== "" ? { price: Number(bp), qty: Number(bq || 1) } : null;
  const ask = ap !== "" ? { price: Number(ap), qty: Number(aq || 1) } : null;
  if (!bid && !ask) { toast("Enter a bid or an ask price", "error"); return; }
  send({ t: "quote", m: $("t-market").value || "main", bid, ask });
}

function submitOrder(side) {
  const pxId = side === "buy" ? "q-bp" : "q-ap", qtyId = side === "buy" ? "q-bq" : "q-aq";
  const px = num(pxId);
  if (px === "") { toast(`Enter ${side === "buy" ? "a bid" : "an ask"} price`, "error"); $(pxId).focus(); return; }
  send({ t: "order", m: $("t-market").value || "main", side, price: Number(px), qty: Number(num(qtyId) || 1), ioc: $("o-ioc").checked });
}

/* ---------------- wiring ---------------- */
function homeName() {
  const n = $("home-name").value.trim();
  if (!n) { $("home-name").focus(); showHomeError("Enter a name first"); return null; }
  store.set("mm:name", n);
  return n;
}

function sendOrQueue(msg) {
  if (S.ws && S.ws.readyState === WebSocket.OPEN) { S.ws.send(JSON.stringify(msg)); return; }
  S.pending = msg;
  if (S.fatal || !S.ws || S.ws.readyState === WebSocket.CLOSED) { S.fatal = false; connect(); }
}

function doJoin() {
  const name = homeName();
  if (!name) return;
  const code = $("home-code").value.trim().toUpperCase();
  if (code.length !== 4) { showHomeError("Room codes are 4 letters"); return; }
  S.code = code;
  const saved = store.get("mm:room:" + code);
  sendOrQueue({ t: "join", code, name, token: saved?.token });
}

$("btn-create").addEventListener("click", () => {
  const name = homeName();
  if (!name) return;
  sendOrQueue({ t: "create", name });
});
$("btn-tutorial").addEventListener("click", () => {
  const name = homeName();
  if (!name) return;
  sendOrQueue({ t: "create", name, settings: { tutorial: true } });
});
$("btn-join").addEventListener("click", doJoin);
$("home-code").addEventListener("keydown", (e) => { if (e.key === "Enter") doJoin(); });
$("home-name").addEventListener("keydown", (e) => { if (e.key === "Enter") ($("home-code").value ? doJoin() : $("btn-create").click()); });

$("btn-copy").addEventListener("click", async () => {
  const input = $("share-link");
  try { await navigator.clipboard.writeText(input.value); toast("Invite link copied"); }
  catch { input.select(); toast("Link selected: press Ctrl/⌘+C to copy"); }
});
$("btn-start").addEventListener("click", () => {
  if (S.me?.is_host) flushText();
  send({ t: "start" });
});
$("btn-advance").addEventListener("click", () => send({ t: "advance" }));
S.botLevel = ["easy", "normal", "hard", "mixed"].includes(store.get("mm:botLevel")) ? store.get("mm:botLevel") : "normal";
$("btn-add-bot").addEventListener("click", () => send({ t: "add_bot", level: S.botLevel }));
$("bot-level").addEventListener("click", (e) => {
  const b = e.target.closest("[data-level]");
  if (!b) return;
  S.botLevel = b.dataset.level;
  store.set("mm:botLevel", S.botLevel);
  renderBotLevel();
});
function renderBotLevel() {
  document.querySelectorAll("#bot-level [data-level]").forEach((b) => {
    b.classList.toggle("on", b.dataset.level === S.botLevel);
    b.setAttribute("aria-checked", String(b.dataset.level === S.botLevel));
  });
}
renderBotLevel();
$("btn-quote").addEventListener("click", submitQuote);
$("t-market").addEventListener("change", (e) => setActive(e.target.value));
$("btn-cancel-all").addEventListener("click", () => send({ t: "cancel_all" }));
$("btn-buy").addEventListener("click", () => submitOrder("buy"));
$("btn-sell").addEventListener("click", () => submitOrder("sell"));
["q-bq", "q-bp", "q-ap", "q-aq"].forEach((id) => $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") submitQuote(); }));

document.addEventListener("click", (e) => {
  const c = e.target.closest("[data-cancel]");
  if (c) { send({ t: "cancel", id: Number(c.dataset.cancel) }); return; }
  const k = e.target.closest("[data-kick]");
  if (k) send({ t: "kick", player_id: k.dataset.kick });
});

window.addEventListener("popstate", () => location.reload());

/* ---------------- boot ---------------- */
(function boot() {
  const m = location.pathname.match(/^\/r\/([A-Za-z]{4})$/);
  $("home-name").value = store.get("mm:name") || "";
  if (m) {
    S.code = m[1].toUpperCase();
    $("home-code").value = S.code;
    if (!store.get("mm:room:" + S.code)?.token) {
      showView("home");
      setTimeout(() => $(($("home-name").value ? "btn-join" : "home-name")).focus(), 0);
    }
  } else {
    showView("home");
  }
  connect();
  setInterval(() => { if (S.connected) send({ t: "ping" }); }, 25000);
})();
