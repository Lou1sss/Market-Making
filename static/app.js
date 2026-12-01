"use strict";
/* Market making game client. One WebSocket; the server pushes full room state
   (coalesced, ~20 Hz max) plus incremental trades and event toasts. */

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const S = {
  ws: null,
  connected: false,
  code: null,          // room code from URL
  pub: null,
  me: null,
  trades: [],
  clockOffset: 0,
  retry: 0,
  fatal: false,
  pending: null,       // action to send once the socket opens (create/join)
  lastPhaseKey: "",
  renderedTradeCount: 0,
  roster: null,
};

/* ---------------- storage ---------------- */
const store = {
  get(k) { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* ignore */ } },
  del(k) { try { localStorage.removeItem(k); } catch { /* ignore */ } },
};

/* ---------------- formatting ---------------- */
function decimals() {
  const t = S.pub?.tick ?? 1;
  if (t >= 1) return 0;
  return String(t).split(".")[1]?.length ?? 2;
}
function fmtPx(v) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const d = decimals();
  return Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
}
function fmtNum(v, maxD = 2) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return Number(v).toLocaleString("en-US", { maximumFractionDigits: maxD });
}
function fmtSigned(v, maxD = 2) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return (v > 0 ? "+" : "") + fmtNum(v, maxD);
}
const signCls = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
const fmtTime = (ms) => new Date(ms).toLocaleTimeString("zh-CN", { hour12: false });

/* ---------------- toasts ---------------- */
function toast(text, kind = "") {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = text;
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), kind === "error" ? 4000 : 3000);
  while ($("toasts").children.length > 5) $("toasts").firstChild.remove();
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
    if (S.pub) $("conn-banner").hidden = false;
    const delay = Math.min(5000, 400 * 2 ** S.retry++);
    setTimeout(connect, delay);
  };
}

function send(msg) {
  if (S.ws && S.ws.readyState === WebSocket.OPEN) {
    S.ws.send(JSON.stringify(msg));
    return true;
  }
  toast("还没连上服务器，请稍等", "error");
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
      if (m.trades.length) S.trades.push(...m.trades);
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
        // Failed to create/join: go back to the home view.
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
      showHomeError("你已被房主移出房间");
      break;
    }
  }
}

function onEvent(e) {
  if (e.kind === "fill") {
    const verb = e.side === "buy" ? "买入" : "卖出";
    toast(`成交：${verb} ${e.qty} @ ${fmtPx(e.price)}${e.cp ? "（对手 " + e.cp + "）" : ""}${e.maker ? " · 挂单被吃" : ""}`, e.side);
  } else if (e.kind === "phase") {
    let text = `进入第 ${e.phase} 阶段`;
    if (e.reveal?.type === "items") text += "，翻开：" + e.reveal.items.map((i) => i.label).join(" ");
    if (e.reveal?.type === "hint") text += "，新提示：" + e.reveal.hint;
    if (e.cancelled) text += "。所有挂单已撤销";
    toast(text, "reveal");
  } else if (e.kind === "start") {
    toast(`第 ${e.round} 轮开始！`, "reveal");
  } else if (e.kind === "settled") {
    toast(`本轮结束，结算值 ${fmtNum(e.value, 4)}`, "reveal");
  } else if (e.kind === "info") {
    toast(e.text);
  }
}

/* ---------------- views ---------------- */
function showView(name) {
  for (const v of ["home", "lobby", "game"]) $("view-" + v).hidden = v !== name;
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
  if (p.status === "lobby") {
    showView("lobby");
    renderLobby();
  } else {
    showView("game");
    renderGame(prevStatus);
  }
  document.title = `${p.code} · 做市场`;
}

/* ---------------- lobby ---------------- */
const FIELD_DEFS = [
  { group: "标的" },
  { k: "count", label: "数量", type: "int", show: (s) => s.market !== "fermi", help: (s) => s.market === "cards" ? "抽几张牌（最多 20）" : "掷几个骰子" },
  { k: "sides", label: "骰子面数", type: "int", show: (s) => s.market === "dice" },
  { k: "reveal_per_phase", label: "每阶段公开翻开", type: "int", show: (s) => s.market !== "fermi", help: () => "最后至少留 1 个到结算才揭晓" },
  { k: "private_hints", label: "每人私下看到其中一个", type: "bool", show: (s) => s.market !== "fermi" },
  { k: "fermi_mode", label: "题目来源", type: "select", options: () => [["bank", "内置题库（随机抽题）"], ["custom", "自定义（房主出题，不参与交易）"]], show: (s) => s.market === "fermi" },
  { k: "fermi_category", label: "题目类别", type: "select", options: () => [["all", "全部"], ...(S.pub?.categories || []).map((c) => [c, c])], show: (s) => s.market === "fermi" && s.fermi_mode === "bank" },
  { k: "custom_question", label: "题目", type: "textarea", wide: true, secret: true, show: (s) => s.market === "fermi" && s.fermi_mode === "custom" },
  { k: "custom_answer", label: "答案（数字，结算值）", type: "text", secret: true, show: (s) => s.market === "fermi" && s.fermi_mode === "custom" },
  { k: "custom_unit", label: "单位", type: "text", secret: true, show: (s) => s.market === "fermi" && s.fermi_mode === "custom" },
  { k: "custom_hints", label: "提示（每行一条，每阶段公开一条）", type: "textarea", wide: true, secret: true, show: (s) => s.market === "fermi" && s.fermi_mode === "custom" },
  { group: "节奏与规则" },
  { k: "phases", label: "阶段数", type: "int" },
  { k: "phase_seconds", label: "每阶段秒数", type: "int" },
  { k: "tick", label: "最小价格变动", type: "select", options: () => (S.pub?.ticks || [1]).map((t) => [String(t), String(t)]) },
  { k: "max_position", label: "持仓上限（±，含挂单）", type: "int" },
  { k: "max_order_qty", label: "单笔数量上限", type: "int" },
  { k: "max_players", label: "房间人数上限", type: "int" },
  { k: "cancel_on_reveal", label: "翻牌/提示时自动撤掉所有挂单", type: "bool" },
  { k: "show_counterparties", label: "公开成交双方名字", type: "bool" },
];

let settingsBuilt = false;
let settingsTimer = null;

function buildSettingsForm() {
  const wrap = $("settings-fields");
  wrap.innerHTML = FIELD_DEFS.map((f) => {
    if (f.group) return `<div class="group-title">${f.group}</div>`;
    const id = "set-" + f.k;
    if (f.type === "bool") return `<label class="check field" data-k="${f.k}"><input type="checkbox" id="${id}"> ${f.label}</label>`;
    let input;
    if (f.type === "select") input = `<select id="${id}"></select>`;
    else if (f.type === "textarea") input = `<textarea id="${id}" maxlength="1000"></textarea>`;
    else input = `<input id="${id}" ${f.type === "int" ? 'inputmode="numeric"' : ""}>`;
    return `<label class="field${f.wide ? " wide" : ""}" data-k="${f.k}"><span>${f.label}</span>${input}<small id="${id}-help"></small></label>`;
  }).join("");
  wrap.addEventListener("input", onSettingsInput);
  wrap.addEventListener("change", onSettingsInput);
  document.querySelectorAll(".seg button").forEach((b) =>
    b.addEventListener("click", () => {
      if (!S.me?.is_host) return;
      sendSettings({ market: b.dataset.market, tick: b.dataset.market === "fermi" ? 0.1 : 1 });
    }));
  settingsBuilt = true;
}

function collectSettings() {
  const out = {};
  for (const f of FIELD_DEFS) {
    if (!f.k) continue;
    const el = $("set-" + f.k);
    if (f.type === "bool") out[f.k] = el.checked;
    else out[f.k] = el.value;
  }
  return out;
}

function onSettingsInput(e) {
  if (!S.me?.is_host) return;
  clearTimeout(settingsTimer);
  // Selects and checkboxes apply immediately; typed fields after a short pause.
  const immediate = e.type === "change" && (e.target.tagName === "SELECT" || e.target.type === "checkbox");
  settingsTimer = setTimeout(() => sendSettings(collectSettings()), immediate ? 0 : 400);
}

function sendSettings(partial) {
  send({ t: "settings", settings: partial });
}

function renderLobby() {
  const p = S.pub, me = S.me;
  if (!settingsBuilt) buildSettingsForm();
  $("lobby-code").textContent = p.code;
  const link = `${location.origin}/r/${p.code}`;
  if ($("share-link").value !== link) $("share-link").value = link;
  renderPlayers($("lobby-players"), true);
  $("lobby-count").textContent = `${p.players.length} / ${p.settings.max_players}`;

  const s = { ...p.settings, ...(me.secret_settings || {}) };
  const isHost = me.is_host;
  document.querySelectorAll(".seg button").forEach((b) => {
    b.setAttribute("aria-checked", String(b.dataset.market === s.market));
    b.disabled = !isHost;
  });
  for (const f of FIELD_DEFS) {
    if (!f.k) continue;
    const el = $("set-" + f.k);
    const label = el.closest("[data-k]");
    const visible = (!f.show || f.show(s)) && (!f.secret || isHost);
    label.hidden = !visible;
    el.disabled = !isHost;
    if (f.type === "select") {
      const opts = f.options();
      const sig = opts.map((o) => o[0]).join("|");
      if (el.dataset.sig !== sig) {
        el.innerHTML = opts.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
        el.dataset.sig = sig;
      }
    }
    if (document.activeElement !== el) {
      if (f.type === "bool") el.checked = !!s[f.k];
      else el.value = String(s[f.k] ?? "");
    }
    const help = $("set-" + f.k + "-help");
    if (help) help.textContent = f.help ? f.help(s) : "";
  }
  $("settings-note").textContent = isHost ? "你是房主，修改会实时同步给所有人" : "只有房主可以修改";
  $("btn-start").hidden = !isHost;
  const traders = p.players.length - (s.market === "fermi" && s.fermi_mode === "custom" ? 1 : 0);
  $("start-hint").textContent = isHost
    ? (traders < 2 ? "至少需要 2 名交易者才能成交，不过你也可以先自己试试。" : `${traders} 名交易者已就位。`)
    : "等待房主开始本轮…";
}

function renderPlayers(ul, allowKick) {
  const p = S.pub, me = S.me;
  const canKick = allowKick && me.is_host && p.status !== "running";
  ul.innerHTML = p.players.map((pl) => `
    <li>
      <span class="dot ${pl.connected ? "on" : ""}" title="${pl.connected ? "在线" : "离线"}"></span>
      <span class="pname">${esc(pl.name)}</span>
      ${pl.id === p.host_id ? '<span class="badge host">房主</span>' : ""}
      ${pl.role === "moderator" ? '<span class="badge">主持</span>' : ""}
      ${pl.id === me.id ? '<span class="badge me">我</span>' : ""}
      ${pl.rounds ? `<span class="num ${signCls(pl.total_pnl)}" title="累计盈亏（${pl.rounds} 轮）">${fmtSigned(pl.total_pnl)}</span>` : ""}
      ${canKick && pl.id !== me.id ? `<button class="kick" data-kick="${pl.id}" title="移出房间" aria-label="移出 ${esc(pl.name)}">✕</button>` : ""}
    </li>`).join("");
}

/* ---------------- game ---------------- */
function renderGame(prevStatus) {
  const p = S.pub, me = S.me;
  const settled = p.status === "settled";
  const trader = me.role === "player";

  $("g-code").textContent = p.code;
  $("g-round").textContent = `第 ${p.round} 轮`;
  $("g-phase").textContent = settled ? "已结算" : `阶段 ${p.phase} / ${p.settings.phases}`;
  $("host-controls").hidden = !(me.is_host && p.status === "running");
  $("btn-advance").textContent = p.phase >= p.settings.phases ? "立即结算" : "进入下一阶段";

  renderMarket();
  renderLadder();
  renderTape();
  renderChart();
  renderPosition();
  renderMyOrders();
  renderMyFills();
  renderPlayers($("g-players"), false);
  $("g-count").textContent = p.players.length;

  $("ticket").classList.toggle("disabled", settled || !trader);
  $("results").hidden = !settled;
  if (settled) renderResults();

  // Pre-fill quote prices around the market the first time we see a new round.
  const key = `${p.round}`;
  if (S.lastPhaseKey !== key && p.status === "running") {
    S.lastPhaseKey = key;
    $("q-bp").value = "";
    $("q-ap").value = "";
  }
  if (prevStatus !== "settled" && settled) window.scrollTo({ top: 0, behavior: "smooth" });
}

function renderMarket() {
  const p = S.pub, me = S.me, m = p.market;
  if (!m) return;
  const settled = p.status === "settled";
  $("m-kind").textContent = m.kind === "fermi" ? `估算题${m.detail ? " · " + m.detail : ""}` : "随机变量";
  $("m-title").textContent = m.title + (m.unit ? `（单位：${m.unit}）` : "");
  $("m-detail").textContent = m.kind === "fermi" ? "" : m.detail;

  const items = $("m-items");
  const hints = $("m-hints");
  const priv = $("m-private");
  if (m.kind === "random") {
    hints.innerHTML = "";
    const all = settled ? p.final.items : null;
    const revealed = new Map((p.reveal?.revealed || []).map((r) => [r.slot, r]));
    const mySlot = me.hint?.type === "item" ? me.hint.slot : -1;
    const html = [];
    for (let i = 0; i < m.count; i++) {
      const it = all ? all[i] : revealed.get(i);
      const isDie = m.source === "dice";
      const cls = ["pcard", isDie ? "die" : "", it ? "" : "back", i === mySlot ? "mineslot" : "",
        it && !isDie && (it.suit === 1 || it.suit === 2) ? "red" : ""].join(" ");
      html.push(`<div class="${cls}" data-slot="${i}">${it ? esc(it.label) : "?"}<span class="slot">#${i + 1}</span></div>`);
    }
    const sig = html.join("");
    if (items.dataset.sig !== sig) {
      const before = new Set([...items.querySelectorAll(".pcard:not(.back)")].map((e) => e.dataset.slot));
      items.innerHTML = sig;
      items.dataset.sig = sig;
      items.querySelectorAll(".pcard:not(.back)").forEach((e) => { if (before.size && !before.has(e.dataset.slot)) e.classList.add("flip"); });
    }
    const revSum = p.reveal?.revealed_sum ?? 0;
    const nRev = p.reveal?.revealed?.length ?? 0;
    const unknown = m.count - nRev;
    const perItemEv = m.source === "cards" ? 7 : (p.settings.sides + 1) / 2;
    let privHtml = "";
    if (me.hint?.type === "item") {
      privHtml += `<span class="tag">只有你看得到</span> 第 ${me.hint.slot + 1} 个是 <b class="mono">${esc(me.hint.label)}</b>（${me.hint.value} 点）`;
    }
    priv.innerHTML = privHtml + (settled ? "" : `<div class="stats-line" style="width:100%">
      <span>已公开 <b>${nRev}</b> / ${m.count}</span>
      <span>已公开之和 <b>${revSum}</b></span>
      <span>先验期望 <b>${fmtNum(m.prior_ev, 2)}</b></span>
      <span>按公开信息的期望 <b>${fmtNum(revSum + unknown * perItemEv, 2)}</b></span>
    </div>`);
  } else {
    items.innerHTML = "";
    items.dataset.sig = "";
    const shown = settled ? p.final.hints : (p.reveal?.hints || []);
    const total = m.hint_count;
    let html = shown.map((h, i) => `<li>${esc(h)}</li>`).join("");
    if (!settled && shown.length < total) html += `<li class="pending">还有 ${total - shown.length} 条提示，会在后续阶段公开</li>`;
    hints.innerHTML = html;
    priv.innerHTML = me.hint?.type === "answer"
      ? `<span class="tag">主持人</span> 答案是 <b class="mono">${fmtNum(me.hint.value, 4)}</b>，你不参与交易`
      : "";
  }
}

function renderLadder() {
  const p = S.pub, me = S.me;
  const myLevels = new Map();
  for (const o of me.orders) {
    const k = o.side + ":" + o.price;
    myLevels.set(k, (myLevels.get(k) || 0) + o.remaining);
  }
  const asks = p.book.asks.slice(0, 12);
  const bids = p.book.bids.slice(0, 12);
  const maxQ = Math.max(1, ...asks.map((l) => l[1]), ...bids.map((l) => l[1]));
  const row = (side, [px, qty, n], i) => {
    const mine = myLevels.get((side === "ask" ? "sell" : "buy") + ":" + px);
    return `<button class="lrow ${side}${i === 0 ? " best" : ""}" data-side="${side}" data-px="${px}" title="${side === "ask" ? "以 " + fmtPx(px) + " 买入" : "以 " + fmtPx(px) + " 卖出"}">
      <i class="bar" style="width:${(qty / maxQ) * 100}%"></i>
      <span class="mine">${mine || ""}</span><span class="px">${fmtPx(px)}</span><span>${qty}</span><span class="muted">${n}</span>
    </button>`;
  };
  $("ladder-asks").innerHTML = asks.length ? asks.map((l, i) => row("ask", l, i)).reverse().join("") : '<div class="ladder-empty">暂无卖单</div>';
  $("ladder-bids").innerHTML = bids.length ? bids.map((l, i) => row("bid", l, i)).join("") : '<div class="ladder-empty">暂无买单</div>';
  const bb = p.best_bid, ba = p.best_ask;
  const spread = bb != null && ba != null ? ba - bb : null;
  const mid = bb != null && ba != null ? (ba + bb) / 2 : null;
  $("ladder-mid").innerHTML = `<span>价差 <b>${spread != null ? fmtPx(spread) : "—"}</b></span>
    <span>中间价 <b>${mid != null ? fmtNum(mid, 4) : "—"}</b></span>
    <span>最新 <b>${fmtPx(p.last)}</b></span>`;
}

function renderTape() {
  const tape = $("tape");
  if (S.renderedTradeCount > S.trades.length || S.renderedTradeCount === 0) {
    tape.innerHTML = "";
    S.renderedTradeCount = 0;
  }
  const fresh = S.trades.slice(S.renderedTradeCount);
  if (!fresh.length) {
    if (!S.trades.length) tape.innerHTML = '<div class="empty">还没有成交</div>';
    return;
  }
  if (S.renderedTradeCount === 0) tape.innerHTML = "";
  const animate = S.renderedTradeCount > 0;
  const html = fresh.map((t) => {
    const who = t.buyer ? `${esc(t.buyer)} ← ${esc(t.seller)}` : (t.aggr === "buy" ? "主动买" : "主动卖");
    return `<div class="tape-row ${t.aggr}${animate ? " fresh" : ""}"><span class="t">${fmtTime(t.ts)}</span><span class="p">${fmtPx(t.price)}</span><span>${t.qty}</span><span class="who">${who}</span></div>`;
  }).reverse().join("");
  tape.insertAdjacentHTML("afterbegin", html);
  while (tape.children.length > 200) tape.lastChild.remove();
  S.renderedTradeCount = S.trades.length;
}

function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

function renderChart() {
  const p = S.pub;
  const c = $("chart");
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = c.clientHeight;
  if (!w) return;
  if (c.width !== Math.round(w * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
  const ctx = c.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const trades = S.trades;
  const settleV = p.status === "settled" ? p.final?.value : null;
  const vol = trades.reduce((a, t) => a + t.qty, 0);
  $("chart-stats").textContent = trades.length ? `${trades.length} 笔 · 成交量 ${vol}` : "";
  const fg = cssVar("--muted"), line = cssVar("--line"), accent = cssVar("--accent");
  ctx.font = `11px ${cssVar("--font-num")}`;
  if (!trades.length) {
    ctx.fillStyle = fg;
    ctx.textAlign = "center";
    ctx.fillText("成交后这里会显示价格走势", w / 2, h / 2);
    return;
  }
  const prices = trades.map((t) => t.price);
  if (settleV != null) prices.push(settleV);
  if (p.best_bid != null) prices.push(p.best_bid);
  if (p.best_ask != null) prices.push(p.best_ask);
  let lo = Math.min(...prices), hi = Math.max(...prices);
  if (hi === lo) { hi += 1; lo -= 1; }
  const pad = (hi - lo) * 0.12;
  lo -= pad; hi += pad;
  const L = 8, R = 64, T = 10, B = 10;
  const x = (i) => L + (trades.length === 1 ? (w - L - R) / 2 : (i / (trades.length - 1)) * (w - L - R));
  const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (h - T - B);

  // grid + axis labels (4 lines, values the chart actually spans)
  ctx.strokeStyle = line; ctx.fillStyle = fg; ctx.lineWidth = 1; ctx.textAlign = "left"; ctx.textBaseline = "middle";
  for (let k = 0; k <= 3; k++) {
    const v = lo + ((hi - lo) * k) / 3;
    const yy = Math.round(y(v)) + 0.5;
    ctx.beginPath(); ctx.moveTo(L, yy); ctx.lineTo(w - R, yy); ctx.stroke();
    ctx.fillText(fmtNum(v, decimals() + 1), w - R + 6, yy);
  }
  // phase boundaries
  ctx.setLineDash([2, 3]);
  for (let i = 1; i < trades.length; i++) {
    if (trades[i].phase !== trades[i - 1].phase) {
      const xx = Math.round((x(i) + x(i - 1)) / 2) + 0.5;
      ctx.beginPath(); ctx.moveTo(xx, T); ctx.lineTo(xx, h - B); ctx.stroke();
    }
  }
  ctx.setLineDash([]);
  // price line
  ctx.strokeStyle = accent; ctx.lineWidth = 1.6;
  ctx.beginPath();
  trades.forEach((t, i) => (i ? ctx.lineTo(x(i), y(t.price)) : ctx.moveTo(x(i), y(t.price))));
  ctx.stroke();
  // dots, colored by aggressor
  const bid = cssVar("--bid"), ask = cssVar("--ask");
  if (trades.length <= 400) {
    trades.forEach((t, i) => {
      ctx.fillStyle = t.aggr === "buy" ? bid : ask;
      ctx.beginPath(); ctx.arc(x(i), y(t.price), 2.4, 0, Math.PI * 2); ctx.fill();
    });
  }
  // last point emphasis
  const lastI = trades.length - 1;
  ctx.fillStyle = accent;
  ctx.beginPath(); ctx.arc(x(lastI), y(trades[lastI].price), 4, 0, Math.PI * 2); ctx.fill();
  // settlement line
  if (settleV != null) {
    const yy = Math.round(y(settleV)) + 0.5;
    ctx.strokeStyle = cssVar("--warn"); ctx.lineWidth = 1.5; ctx.setLineDash([6, 4]);
    ctx.beginPath(); ctx.moveTo(L, yy); ctx.lineTo(w - R, yy); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = cssVar("--warn");
    ctx.fillText("结算 " + fmtNum(settleV, 4), w - R + 6, Math.min(h - 8, Math.max(8, yy)));
  }
}

function markPrice() {
  const p = S.pub;
  if (p.status === "settled") return p.final?.value;
  if (p.best_bid != null && p.best_ask != null) return (p.best_bid + p.best_ask) / 2;
  return p.last;
}

function renderPosition() {
  const p = S.pub, me = S.me;
  if (me.role !== "player") {
    $("position").innerHTML = '<h2 class="panel-title">主持人</h2><p class="muted">你出的题，你知道答案，所以本轮不参与交易。</p>';
    return;
  }
  const mark = markPrice();
  const val = mark != null ? me.cash + me.position * mark : null;
  const lim = p.settings.max_position;
  const pct = Math.min(50, (Math.abs(me.position) / lim) * 50);
  const barColor = me.position >= 0 ? "var(--bid)" : "var(--ask)";
  const barPos = me.position >= 0 ? `left:50%;width:${pct}%` : `left:${50 - pct}%;width:${pct}%`;
  $("position").innerHTML = `
    <h2 class="panel-title">我的仓位</h2>
    <div class="pos-grid">
      <div class="kv"><span class="k">持仓</span><span class="v ${signCls(me.position)}">${fmtSigned(me.position, 0)}</span></div>
      <div class="kv"><span class="k">现金</span><span class="v">${fmtNum(me.cash, 2)}</span></div>
      <div class="kv"><span class="k">${p.status === "settled" ? "结算盈亏" : "估值盈亏（按中间价）"}</span><span class="v ${signCls(val)}">${val == null ? "—" : fmtSigned(val)}</span></div>
      <div class="kv"><span class="k">成交量</span><span class="v">${me.volume}</span></div>
      <div class="limit-bar" title="持仓 ${me.position} / 上限 ±${lim}"><i class="mid"></i><i style="${barPos};background:${barColor}"></i></div>
    </div>`;
}

function renderMyOrders() {
  const me = S.me;
  if (!me.orders.length) { $("my-orders").innerHTML = '<div class="empty">没有挂单</div>'; return; }
  $("my-orders").innerHTML = me.orders.map((o) => `
    <div class="orow"><span class="s-${o.side}">${o.side === "buy" ? "买" : "卖"}</span><span>${fmtPx(o.price)}</span>
    <span>${o.remaining}${o.remaining !== o.qty ? "/" + o.qty : ""}</span>
    <button class="x" data-cancel="${o.id}" title="撤单" aria-label="撤单">✕</button></div>`).join("");
}

function renderMyFills() {
  const fills = S.me.fills;
  if (!fills.length) { $("my-fills").innerHTML = '<div class="empty">还没有成交</div>'; return; }
  $("my-fills").innerHTML = fills.slice().reverse().map((f) => `
    <div class="frow"><span class="muted">${fmtTime(f.ts)}</span><span class="s-${f.side}">${f.side === "buy" ? "买" : "卖"}</span>
    <span>${f.qty} @ ${fmtPx(f.price)}</span><span class="muted">${f.maker ? "被动" : "主动"}</span>
    ${f.cp ? `<span class="cp">对手：${esc(f.cp)}</span>` : ""}</div>`).join("");
}

function renderResults() {
  const p = S.pub, me = S.me;
  const v = p.final.value;
  $("r-value").textContent = fmtNum(v, 4) + (p.market.unit ? " " + p.market.unit : "");
  $("r-note").textContent = p.final.note || (p.market.kind === "random" ? p.final.items.map((i) => i.label).join(" + ") + " = " + v : "");
  const mine = p.results.find((r) => r.id === me.id);
  $("r-mine").innerHTML = mine
    ? `<p class="eyebrow">你的本轮盈亏 · 第 ${mine.rank} 名</p><p class="v num ${signCls(mine.pnl)}">${fmtSigned(mine.pnl)}</p>`
    : "";
  const totals = new Map(p.players.map((pl) => [pl.id, pl.total_pnl]));
  $("r-table").innerHTML = p.results.map((r) => `
    <tr class="${r.id === me.id ? "me" : ""}"><td>${r.rank}</td><td>${esc(r.name)}</td>
    <td class="num">${fmtSigned(r.position, 0)}</td><td class="num">${r.volume}</td>
    <td class="num ${signCls(r.pnl)}">${fmtSigned(r.pnl)}</td><td class="num ${signCls(totals.get(r.id))}">${fmtSigned(totals.get(r.id))}</td></tr>`).join("")
    || '<tr><td colspan="6" class="muted">本轮没有交易者</td></tr>';
  $("btn-lobby").hidden = !me.is_host;
  $("r-wait").hidden = me.is_host;
}

/* ---------------- timer ---------------- */
setInterval(() => {
  const p = S.pub;
  if (!p || p.status !== "running") { $("g-timer").textContent = p?.status === "settled" ? "00:00" : "--:--"; $("g-timer").classList.remove("low"); return; }
  const left = Math.max(0, Math.round((p.phase_ends_at - (Date.now() + S.clockOffset)) / 1000));
  $("g-timer").textContent = `${String(Math.floor(left / 60)).padStart(2, "0")}:${String(left % 60).padStart(2, "0")}`;
  $("g-timer").classList.toggle("low", left <= 10);
}, 250);

/* ---------------- trading actions ---------------- */
const num = (id) => $(id).value.trim();

function submitQuote() {
  const bp = num("q-bp"), ap = num("q-ap"), bq = num("q-bq"), aq = num("q-aq");
  const bid = bp !== "" ? { price: Number(bp), qty: Number(bq || 1) } : null;
  const ask = ap !== "" ? { price: Number(ap), qty: Number(aq || 1) } : null;
  if (!bid && !ask) { toast("请填写买价或卖价", "error"); return; }
  send({ t: "quote", bid, ask });
}

function submitOrder(side) {
  const px = num("o-px");
  if (px === "") { toast("请填写价格", "error"); $("o-px").focus(); return; }
  send({ t: "order", side, price: Number(px), qty: Number(num("o-qty") || 1), ioc: $("o-ioc").checked });
}

/* ---------------- wiring ---------------- */
function homeName() {
  const n = $("home-name").value.trim();
  if (!n) { $("home-name").focus(); showHomeError("先输入一个昵称"); return null; }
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
  if (code.length !== 4) { showHomeError("房间码是 4 个字母"); return; }
  S.code = code;
  const saved = store.get("mm:room:" + code);
  sendOrQueue({ t: "join", code, name, token: saved?.token });
}

$("btn-create").addEventListener("click", () => {
  const name = homeName();
  if (!name) return;
  sendOrQueue({ t: "create", name });
});
$("btn-join").addEventListener("click", doJoin);
$("home-code").addEventListener("keydown", (e) => { if (e.key === "Enter") doJoin(); });
$("home-name").addEventListener("keydown", (e) => { if (e.key === "Enter") ($("home-code").value ? doJoin() : $("btn-create").click()); });

$("btn-copy").addEventListener("click", async () => {
  const input = $("share-link");
  try { await navigator.clipboard.writeText(input.value); toast("邀请链接已复制"); }
  catch { input.select(); toast("已选中链接，按 Ctrl/⌘+C 复制"); }
});
$("btn-start").addEventListener("click", () => {
  clearTimeout(settingsTimer);
  if (S.me?.is_host) send({ t: "settings", settings: collectSettings() });
  send({ t: "start" });
});
$("btn-advance").addEventListener("click", () => send({ t: "advance" }));
$("btn-lobby").addEventListener("click", () => send({ t: "lobby" }));
$("btn-quote").addEventListener("click", submitQuote);
$("btn-cancel-all").addEventListener("click", () => send({ t: "cancel_all" }));
$("btn-buy").addEventListener("click", () => submitOrder("buy"));
$("btn-sell").addEventListener("click", () => submitOrder("sell"));
["q-bq", "q-bp", "q-ap", "q-aq"].forEach((id) => $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") submitQuote(); }));
$("o-px").addEventListener("keydown", (e) => { if (e.key === "Enter") submitOrder(e.shiftKey ? "sell" : "buy"); });

document.addEventListener("click", (e) => {
  const lrow = e.target.closest(".lrow");
  if (lrow) {
    const side = lrow.dataset.side === "ask" ? "buy" : "sell";
    send({ t: "order", side, price: Number(lrow.dataset.px), qty: Number($("take-qty").value || 1), ioc: true });
    return;
  }
  const c = e.target.closest("[data-cancel]");
  if (c) { send({ t: "cancel", id: Number(c.dataset.cancel) }); return; }
  const k = e.target.closest("[data-kick]");
  if (k) send({ t: "kick", player_id: k.dataset.kick });
});

window.addEventListener("resize", () => { if (S.pub && S.pub.status !== "lobby") renderChart(); });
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
