// Remora UI: vanilla ES module, no build step.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const STAGE_LABELS = {
  universe: "Universe", context: "Context & feeds", data: "Ticker data", quant: "Quant & backtests",
  decision: "Decision model", synthesis: "Gemini analysis", deep: "Web deep-dive", rank: "Sizing & ranking",
};

const state = {
  status: null,
  scan: null,
  rows: [],
  filters: { tier: "trade", side: "any", cls: "any", q: "" },
  sort: { key: "rank", asc: true },
  open: new Set(),
  stages: {},
  chartTf: {},
  tab: {},
};

// ---------- formatting ----------
function fmtPx(x) {
  if (x == null || isNaN(x)) return "–";
  const a = Math.abs(x);
  const d = a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 5 : 8;
  return Number(x).toLocaleString("en-US", { minimumFractionDigits: Math.min(d, 2), maximumFractionDigits: d });
}
const fmtPct = (x, d = 1, sign = false) => (x == null || isNaN(x) ? "–" : `${sign && x > 0 ? "+" : ""}${Number(x).toFixed(d)}%`);
const fmtEur = (x, d = 2) => (x == null || isNaN(x) ? "–" : `${x < 0 ? "−" : ""}${Math.abs(x).toFixed(d)} €`);
const fmtUsd = (x) => {
  if (!x) return "–";
  for (const [div, s] of [[1e9, "B"], [1e6, "M"], [1e3, "k"]]) if (Math.abs(x) >= div) return `$${(x / div).toFixed(1)}${s}`;
  return `$${x.toFixed(0)}`;
};
function fmtHold(h) {
  if (h == null) return "–";
  if (h < 1) return `${Math.round(h * 60)}m`;
  if (h < 48) return `${Math.round(h)}h`;
  return `${(h / 24).toFixed(1)}d`;
}
function ago(ts) {
  const h = (Date.now() / 1000 - ts) / 3600;
  if (h < 1) return `${Math.max(1, Math.round(h * 60))}m`;
  if (h < 48) return `${Math.round(h)}h`;
  return `${Math.round(h / 24)}d`;
}
const cls = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");
const fmtSignedEur = (x) => (x == null || isNaN(x) ? "–" : `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(2)} €`);
// Expected profit as a share of the margin committed to the trade.
const expPct = (ev, margin) => (margin ? (ev / margin) * 100 : null);

// ---------- API ----------
async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

async function loadStatus() {
  state.status = await api("/api/status");
  renderBudget();
  setRunning(state.status.running);
  if (state.status.running && state.status.stages) {
    state.stages = state.status.stages;
    renderRail();
  }
}

async function loadLatest() {
  const { scan } = await api("/api/scan/latest");
  state.scan = scan;
  state.rows = scan ? scan.results : [];
  renderAll();
}

// ---------- SSE ----------
function connect() {
  const es = new EventSource("/api/events");
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type === "stage") {
      state.stages[ev.stage] = { ...(state.stages[ev.stage] || {}), ...ev };
      $("#rail").hidden = false;
      setRunning(true);
      renderRail();
    } else if (ev.type === "progress") {
      const st = (state.stages[ev.stage] = { ...(state.stages[ev.stage] || {}), done: ev.done, total: ev.total, status: "running" });
      renderRail();
      if (ev.msg) railLog(ev.msg);
      void st;
    } else if (ev.type === "log") {
      railLog(ev.msg, ev.level);
    } else if (ev.type === "done") {
      railLog(`Scan finished in ${ev.elapsed}s`);
      setRunning(false);
      loadLatest();
      loadStatus();
      setTimeout(() => { if (!state.status?.running) $("#rail").hidden = true; }, 4000);
    } else if (ev.type === "error") {
      railLog(ev.msg, "warn");
      setRunning(false);
    }
  };
}

function railLog(msg, level) {
  const el = $("#railLog");
  el.innerHTML = `<span class="${level === "warn" ? "warn" : ""}">${esc(msg)}</span>`;
}

function setRunning(on) {
  const b = $("#scanBtn");
  b.classList.toggle("running", on);
  $(".scan-label", b).textContent = on ? "Scanning… (cancel)" : "Scan market";
}

function renderRail() {
  const order = state.status?.stage_order || Object.keys(STAGE_LABELS);
  $("#stages").innerHTML = order.map((k) => {
    const s = state.stages[k] || { status: "pending", done: 0, total: 0 };
    const pct = s.status === "done" ? 100 : s.total ? Math.min(100, (s.done / s.total) * 100) : 0;
    const right = s.status === "skipped" ? "skipped" : s.total ? `${s.done}/${s.total}` : "";
    return `<li class="stage ${s.status}"><div class="t"><span>${STAGE_LABELS[k] || k}</span><span>${right}</span></div><div class="track"><i style="width:${pct}%"></i></div></li>`;
  }).join("");
}

// ---------- header bits ----------
function renderBudget() {
  const s = state.status;
  if (!s) return;
  const eurusd = state.scan?.summary?.eurusd || 1.08;
  const spent = (s.usage?.cost_usd || 0) / eurusd;
  const cap = s.settings.monthly_budget_eur;
  const pct = Math.min(100, (spent / cap) * 100);
  const ai = s.keys.gemini ? "" : " · no Gemini key";
  $("#budget").innerHTML = `<span>AI ${spent.toFixed(2)} / ${cap.toFixed(0)} € this month${ai}</span><span class="meter"><i style="width:${pct}%"></i></span>`;
}

// ---------- context + portfolio ----------
function renderContext() {
  const sm = state.scan?.summary;
  const el = $("#context");
  if (!sm) { el.innerHTML = ""; return; }
  const m = sm.market || {};
  const btc = m.btc || {};
  const fg = m.fear_greed || {};
  const c = sm.counts || {};
  const cov = sm.coverage || {};
  const nextMacro = (m.macro_events || []).find((e) => e.hours_from_now > -1);
  const when = new Date(sm.finished_at * 1000);
  const headline = c.trade
    ? `${c.trade} trade${c.trade > 1 ? "s" : ""} worth taking, ${c.watch || 0} on watch`
    : `No clean edge right now. ${c.watch || 0} on watch`;
  el.innerHTML = `
    <div class="ctx-lead">
      <h1>${headline}</h1>
      <p>Scanned ${cov.analysed}/${cov.kraken_perpetuals} Kraken perpetuals at ${when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
      (${sm.duration_s}s). Market regime: <b>${esc(m.regime || "unknown")}</b>.
      ${sm.ai?.gemini ? `AI: ${esc(sm.ai.gemini_model)}${sm.ai.decision ? " + " + esc(sm.ai.decision) : ""}, ${sm.ai.cost_eur.toFixed(2)} € this scan.` : "AI off: quant + scraped data only."}</p>
    </div>
    <div class="ctx-figs">
      ${btc.price ? `<div class="fig"><div class="k">BTC</div><div class="v">${fmtPx(btc.price)}</div><div class="s"><span class="${cls(btc.chg_24h)}">${fmtPct(btc.chg_24h, 2, true)}</span> 24h · <span class="${cls(btc.ret_7d)}">${fmtPct(btc.ret_7d, 1, true)}</span> 7d</div></div>` : ""}
      ${fg.value != null ? `<div class="fig"><div class="k">Fear &amp; Greed</div><div class="v ${fg.value < 30 ? "down" : fg.value > 70 ? "up" : ""}">${fg.value}</div><div class="s">${esc(fg.label)} · 30d avg ${Math.round(fg.avg_30d)}</div></div>` : ""}
      ${m.global?.btc_dominance ? `<div class="fig"><div class="k">BTC dominance</div><div class="v">${m.global.btc_dominance.toFixed(1)}%</div><div class="s">mcap <span class="${cls(m.global.total_mcap_change_24h)}">${fmtPct(m.global.total_mcap_change_24h, 2, true)}</span> 24h</div></div>` : ""}
      ${nextMacro ? `<div class="fig"><div class="k">Next macro</div><div class="v" style="font-size:15px">${esc(nextMacro.title)}</div><div class="s">${nextMacro.country} · ${nextMacro.hours_from_now < 0 ? "now" : "in " + fmtHold(nextMacro.hours_from_now)}</div></div>` : ""}
    </div>`;
}

function renderPortfolio() {
  const sm = state.scan?.summary;
  const el = $("#portfolio");
  const pf = sm?.portfolio;
  if (!pf) { el.innerHTML = ""; return; }
  const cap = sm.settings.capital_eur;
  if (!pf.positions.length) {
    el.innerHTML = `<div class="pf"><div><h2>Suggested book</h2><div class="sub">Capital ${cap} €</div></div><div class="muted">Nothing passes the bar this scan. Sitting out is a position too: expected value is negative after fees on everything else.</div></div>`;
    return;
  }
  const segs = pf.positions.map((p) => {
    const w = (p.margin_eur / cap) * 100;
    return `<div class="seg ${p.side}" style="width:${w}%" data-jump="${p.symbol}" title="${p.display} ${p.side} · ${p.margin_eur.toFixed(0)} € margin at ${p.leverage}x">${esc(p.display)} <small>${p.margin_eur.toFixed(0)}€ · ${p.leverage}x</small></div>`;
  }).join("");
  const free = cap - pf.margin_used_eur;
  el.innerHTML = `<div class="pf">
      <div><h2>Suggested book</h2><div class="sub">Best uncorrelated trades that fit ${cap} € of capital</div></div>
      <div>
        <div class="alloc">${segs}<div class="free">${free.toFixed(0)} € free</div></div>
        <div class="pf-meta">
          <span>Margin used <b>${fmtEur(pf.margin_used_eur, 0)}</b></span>
          <span>Combined loss if every stop hits <b class="down">${fmtEur(pf.total_max_loss_eur)}</b></span>
          <span>Expected profit <b class="${cls(pf.total_ev_eur)}">${fmtSignedEur(pf.total_ev_eur)}</b> (${fmtPct(expPct(pf.total_ev_eur, pf.margin_used_eur), 1, true)} on margin)</span>
          ${pf.skipped?.length ? `<span class="muted" title="${esc(pf.skipped.map((s) => s.symbol + ": " + s.reason).join("\n"))}">${pf.skipped.length} skipped (correlation / margin)</span>` : ""}
        </div>
      </div>
    </div>`;
  $$(".seg", el).forEach((s) => s.addEventListener("click", () => jumpTo(s.dataset.jump)));
}

function jumpTo(symbol) {
  state.filters = { tier: "all", side: "any", cls: "any", q: "" };
  $("#search").value = "";
  $$(".chips").forEach((g) => $$("button", g).forEach((b) => b.classList.toggle("on", b.dataset.v === state.filters[g.dataset.filter])));
  state.open.add(symbol);
  renderTable();
  const row = document.querySelector(`tr[data-sym="${symbol}"]`);
  row?.scrollIntoView({ behavior: "smooth", block: "start" });
}

// ---------- table ----------
const MACRO = new Set(["commodity", "forex", "index"]);
function sortVal(r, key) {
  const f = r.final || {}, p = f.plan || {};
  switch (key) {
    case "rank": return f.rank;
    case "display": return r.display;
    case "side": return f.side;
    case "score": return f.score;
    case "move": return p.target_pct;
    case "roi": return p.roi_at_target_pct;
    case "pwin": return p.p_win;
    case "margin": return p.margin_eur;
    case "lev": return p.leverage;
    case "loss": return p.max_loss_eur;
    case "hold": return p.exp_hold_h;
    case "ev": return f.ev_eur;
  }
  return 0;
}

function filtered() {
  const { tier, side, cls: c, q } = state.filters;
  const qq = q.trim().toLowerCase();
  let rows = state.rows.filter((r) => {
    const f = r.final || {};
    if (qq) return r.display.toLowerCase().includes(qq) || (r.name || "").toLowerCase().includes(qq) || r.symbol.toLowerCase().includes(qq);
    if (tier === "trade" && f.tier !== "trade") return false;
    if (tier === "watch" && f.tier !== "watch") return false;
    const s = f.side !== "none" ? f.side : f.best_side;
    if (side !== "any" && s !== side) return false;
    const ac = r.inst.asset_class;
    if (c === "crypto" && !(ac === "crypto" || ac === "stablecoin")) return false;
    if (c === "stock" && !(ac === "stock" || ac === "pre_ipo")) return false;
    if (c === "macro" && !MACRO.has(ac)) return false;
    return true;
  });
  const { key, asc } = state.sort;
  rows.sort((a, b) => {
    const va = sortVal(a, key), vb = sortVal(b, key);
    const d = typeof va === "string" ? String(va).localeCompare(String(vb)) : (va ?? -1e12) - (vb ?? -1e12);
    return asc ? d : -d;
  });
  return rows;
}

function rowHtml(r) {
  const f = r.final || {}, p = f.plan || {};
  const side = f.side && f.side !== "none" ? f.side : "none";
  const shown = side !== "none" ? side : f.best_side;
  const sgn = shown === "short" ? -1 : 1;
  const dim = f.tier === "no_edge";
  const flagged = (f.flags || []).length ? `<span class="flag-dot" title="${esc((f.flags || []).join("\n"))}"></span>` : "";
  const restricted = r.inst.region_ok ? "" : `<span class="restricted" title="Not offered on your Kraken platform">region</span>`;
  const tierLabel = { trade: "trade", watch: "watch", no_edge: "no edge" }[f.tier] || "";
  const sideLbl = side === "none" ? (shown ? `<span class="side none">${shown.toUpperCase()}?</span>` : `<span class="side none">—</span>`) : `<span class="side ${side}">${side.toUpperCase()}</span>`;
  return `<tr class="row ${dim ? "dim" : ""} ${state.open.has(r.symbol) ? "open" : ""}" data-sym="${r.symbol}" tabindex="0" aria-expanded="${state.open.has(r.symbol)}">
    <td class="rank num">${f.rank ?? ""}</td>
    <td><div class="tk"><b>${esc(r.display)}${restricted}${flagged}</b><span>${esc(r.name)} · ${esc(r.inst.category)}</span></div></td>
    <td><span class="call">${sideLbl}<span class="tier ${f.tier}">${tierLabel}</span></span></td>
    <td class="num"><span class="score"><span class="b"><i style="width:${f.score || 0}%"></i></span>${f.score ?? 0}</span></td>
    <td class="num ${p.target_pct ? (sgn > 0 ? "up" : "down") : ""}">${p.target_pct != null ? (sgn > 0 ? "+" : "−") + p.target_pct.toFixed(1) + "%" : "–"}</td>
    <td class="num">${p.roi_at_target_pct != null ? "+" + p.roi_at_target_pct.toFixed(0) + "%" : "–"}</td>
    <td class="num">${p.p_win != null ? (p.p_win * 100).toFixed(0) + "%" : "–"}</td>
    <td class="num">${fmtEur(p.margin_eur, 0)}</td>
    <td class="num">${p.leverage ? p.leverage + "x" : "–"}</td>
    <td class="num down">${p.max_loss_eur != null ? fmtEur(p.max_loss_eur) : "–"}</td>
    <td class="num">${fmtPx(p.stop)}</td>
    <td class="num">${fmtPx(p.target)}</td>
    <td class="num">${fmtHold(p.exp_hold_h)}</td>
    <td class="num ${cls(f.ev_eur)}">${f.ev_eur > -1e8 ? `${fmtSignedEur(f.ev_eur)}<span class="exp-pct">${fmtPct(expPct(f.ev_eur, p.margin_eur), 1, true)}</span>` : "–"}</td>
  </tr>
  <tr class="detail" data-for="${r.symbol}"><td colspan="14"><div class="expander ${state.open.has(r.symbol) ? "open" : ""}"><div>${state.open.has(r.symbol) ? panelHtml(r) : ""}</div></div></td></tr>`;
}

function renderTable() {
  const rows = filtered();
  $("#rows").innerHTML = rows.map(rowHtml).join("");
  $("#count").textContent = state.rows.length ? `${rows.length} of ${state.rows.length} perpetuals` : "";
  const empty = $("#empty");
  if (!state.rows.length) {
    empty.hidden = false;
    empty.innerHTML = `<h2>No scan yet</h2><p>Hit <b>Scan market</b>. Remora pulls every perpetual Kraken lists, gathers price action, cross-exchange positioning, news, Telegram, Bluesky and 4chan chatter for each, backtests the setups, asks the AI to weigh it all, then sizes a trade for your capital. A full scan takes 2–4 minutes.</p>`;
  } else if (!rows.length) {
    empty.hidden = false;
    empty.innerHTML = state.filters.tier === "trade"
      ? `<h2>Nothing clears the bar</h2><p>No ticker has a positive expected value large enough after fees, spread and funding. Switch to <b>Watch</b> or <b>All</b> to see the full ranking.</p>`
      : `<h2>No match</h2><p>Loosen the filters.</p>`;
  } else empty.hidden = true;
  $$("th[data-sort]").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.sort === state.sort.key);
    th.classList.toggle("asc", th.dataset.sort === state.sort.key && state.sort.asc);
  });
  rows.forEach((r) => { if (state.open.has(r.symbol)) hydratePanel(r); });
}

function toggleRow(sym) {
  const r = state.rows.find((x) => x.symbol === sym);
  if (!r) return;
  const tr = document.querySelector(`tr.row[data-sym="${sym}"]`);
  const exp = document.querySelector(`tr.detail[data-for="${sym}"] .expander`);
  if (state.open.has(sym)) {
    state.open.delete(sym);
    tr.classList.remove("open");
    tr.setAttribute("aria-expanded", "false");
    exp.classList.remove("open");
  } else {
    state.open.add(sym);
    tr.classList.add("open");
    tr.setAttribute("aria-expanded", "true");
    exp.firstElementChild.innerHTML = panelHtml(r);
    hydratePanel(r);
    requestAnimationFrame(() => exp.classList.add("open"));
  }
}

// ---------- detail panel ----------
function panelHtml(r) {
  const f = r.final || {}, p = f.plan || {};
  const llm = r.llm || {};
  const deep = r.deep;
  const side = f.side !== "none" ? f.side : f.best_side;
  const headline = llm.headline || (f.tier === "no_edge" ? `No edge on ${r.display} after costs` : `${(side || "").toUpperCase()} ${r.display}: ${p.setup_label || ""}`);
  const thesis = llm.thesis || quantThesis(r);
  const just = llm.justification || quantJustification(r);
  const bull = llm.bull_points || [], bear = llm.bear_points || [];
  return `<div class="panel">
    <div class="verdict">
      <h3>${esc(headline)}</h3>
      <p class="thesis">${esc(thesis)}</p>
      <p class="why"><b>Why this call and size.</b> ${esc(just)}</p>
      ${(f.flags || []).length ? `<div class="flags">${f.flags.map((x) => `<span>${esc(x)}</span>`).join("")}</div>` : ""}
      ${deep ? `<div class="deep"><h4>Live web check ${deep.changes_view ? "· changed the view" : "· confirms"} (${deep.p_adjust >= 0 ? "+" : ""}${(deep.p_adjust * 100).toFixed(0)} pts)</h4><p>${esc(deep.summary)}</p>${(deep.fresh_findings || []).length ? `<ul>${deep.fresh_findings.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}${(deep.sources || []).length ? `<div class="src">Sources: ${deep.sources.slice(0, 5).map((s) => `<a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.title || "link")}</a>`).join(" · ")}</div>` : ""}</div>` : ""}
      ${bull.length || bear.length ? `<div class="cases"><div class="bull"><h4>For</h4><ul>${bull.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div><div class="bear"><h4>Against</h4><ul>${bear.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div></div>` : ""}
      ${llm.news_read ? `<div class="sec"><h4>News read · ${esc(llm.news_bias || "")}</h4><p class="mini" style="margin:0 0 12px">${esc(llm.news_read)}</p></div>` : ""}
      ${(llm.catalysts || []).length ? `<div class="sec"><h4>Catalysts</h4><p class="mini" style="margin:0 0 12px">${llm.catalysts.map(esc).join(" · ")}</p></div>` : ""}
      ${llm.event_risk && llm.event_risk !== "none" ? `<div class="sec"><h4>Event risk · ${esc(llm.event_risk)}</h4><p class="mini" style="margin:0 0 12px">${esc(llm.event_risk_note || "")}</p></div>` : ""}
      ${llm.invalidation ? `<div class="sec"><h4>Invalidation</h4><p class="mini" style="margin:0">${esc(llm.invalidation)}</p></div>` : ""}
    </div>
    ${ticketHtml(r, p, side)}
    <div class="tabs" data-sym="${r.symbol}">
      <div class="tabbar">${["Technicals", "Positioning", "News", "Social", "Backtest", "Both sides", "Data"].map((t) => `<button data-tab="${t}" class="${(state.tab[r.symbol] || "Technicals") === t ? "on" : ""}">${t}</button>`).join("")}</div>
      <div class="tabpane"></div>
    </div>
  </div>`;
}

function ticketHtml(r, p, side) {
  if (!p || !p.entry) return `<div class="ticket"><p class="muted">No trade plan: ${esc((r.errors || []).join("; ") || "insufficient data")}</p></div>`;
  const sg = side === "short" ? -1 : 1;
  const penalised = r.final?.plan === p && r.final.penalty < 1 && p.ev_eur > 0;
  const ev = penalised ? r.final.ev_eur : p.ev_eur;
  const parts = [`empirical <b>${(p.p_emp_win * 100).toFixed(0)}%</b> (n=${p.bt_n}, ${p.setup_label} ${p.tf})`];
  if (p.p_llm != null) parts.push(`Gemini <b>${(p.p_llm * 100).toFixed(0)}%</b>`);
  if (p.p_decision != null) parts.push(`decision model <b>${(p.p_decision * 100).toFixed(0)}%</b>`);
  return `<div class="ticket">
    <div class="ladder">
      <span class="lbl">Target</span><span class="pct up">${sg > 0 ? "+" : "−"}${p.target_pct.toFixed(2)}%</span><span class="px tgt-px" style="color:var(--up)">${fmtPx(p.target)}</span>
      <span class="lbl">Entry</span><span class="pct">${side.toUpperCase()} at market</span><span class="px">${fmtPx(p.entry)}</span>
      <span class="lbl">Stop</span><span class="pct down">${sg > 0 ? "−" : "+"}${p.stop_pct.toFixed(2)}%</span><span class="px" style="color:var(--down)">${fmtPx(p.stop)}</span>
      <span class="lbl">Liquidation</span><span class="pct">${p.liq_pct.toFixed(1)}% away (isolated)</span><span class="px" style="color:var(--faint)">${fmtPx(p.liquidation)}</span>
    </div>
    <div class="terms">
      <div><div class="k">Margin</div><div class="v">${fmtEur(p.margin_eur)}</div></div>
      <div><div class="k">Leverage</div><div class="v">${p.leverage}x</div></div>
      <div><div class="k">Size</div><div class="v">${p.qty} <span class="muted" style="font-size:12px">${esc(r.display)}</span></div></div>
      <div><div class="k">Loss at stop</div><div class="v down">${fmtEur(p.max_loss_eur)}</div></div>
      <div><div class="k">Worst case (gap to liq.)</div><div class="v down">${fmtEur(p.worst_case_loss_eur)}</div></div>
      <div><div class="k">Profit at target</div><div class="v up">${fmtEur(p.profit_at_target_eur)}</div></div>
      <div><div class="k">Hold</div><div class="v">${fmtHold(p.exp_hold_h)} <span class="muted" style="font-size:12px">max ${fmtHold(p.max_hold_h)}</span></div></div>
      <div><div class="k">Expected profit${penalised ? ` <span title="Raw ${fmtSignedEur(p.ev_eur)}, cut ×${r.final.penalty} for the flags on the left">after penalty</span>` : ""}</div><div class="v ${cls(ev)}">${fmtSignedEur(ev)} <span class="muted" style="font-size:12px">${fmtPct(expPct(ev, p.margin_eur), 1, true)} · ${p.expected_r >= 0 ? "+" : ""}${p.expected_r.toFixed(2)}R</span></div></div>
      <div><div class="k">Costs</div><div class="v" style="font-size:13px">${p.cost_pct.toFixed(2)}% <span class="muted">incl. funding ${p.funding_cost_pct >= 0 ? "" : "credit "}${Math.abs(p.funding_cost_pct).toFixed(3)}%</span></div></div>
    </div>
    <div class="probs">
      P(target first) <b style="color:var(--text)">${(p.p_win * 100).toFixed(0)}%</b> · stop first ${(p.p_loss * 100).toFixed(0)}% · time-out ${(p.p_timeout * 100).toFixed(0)}% · reward/risk ${p.rr}:1
      <div class="probbar"><div class="w" style="width:${p.p_win * 100}%"></div><div class="l" style="width:${p.p_loss * 100}%"></div><div class="t" style="width:${p.p_timeout * 100}%"></div></div>
      <div class="probsrc">Blend of ${parts.join(", ")}${p.quant_tilt && p.p_llm == null ? `, positioning/news tilt ${(p.quant_tilt * 100).toFixed(1)} pts` : ""}.</div>
    </div>
    <div class="chart">
      <div class="chart-head"><span class="muted mini">${esc(r.symbol)}</span><div class="chips" data-chart="${r.symbol}">${["4h", "1h"].filter((tf) => r.chart?.[tf]).map((tf) => `<button data-tf="${tf}" class="${(state.chartTf[r.symbol] || defaultTf(r)) === tf ? "on" : ""}">${tf}</button>`).join("")}</div></div>
      <svg data-svg="${r.symbol}"></svg>
    </div>
  </div>`;
}

function quantThesis(r) {
  const t = r.tech || {}, pos = r.pos || {};
  const bits = [];
  if (t.ok) bits.push(`Multi-timeframe trend ${t.trend_score >= 0 ? "+" : ""}${t.trend_score}, momentum ${t.momentum_score >= 0 ? "+" : ""}${t.momentum_score}.`);
  if ((r.active_setups || []).length) bits.push(`Active setups: ${r.active_setups.map((a) => `${a.tf} ${a.label} ${a.side}`).join(", ")}.`);
  if ((pos.notes || []).length) bits.push(pos.notes.slice(0, 2).join(". ") + ".");
  if (r.news?.length) bits.push(`${r.news.length} headlines in 72h (keyword sentiment ${(r.news_score_lex ?? 0).toFixed(2)}).`);
  return bits.join(" ") || "Not enough data for a thesis.";
}
function quantJustification(r) {
  const p = r.final?.plan;
  if (!p) return "No plan.";
  return `Quant-only estimate (no AI this scan). The ${p.side} plan wins ${(p.p_win * 100).toFixed(0)}% of the time with a ${p.rr}:1 payoff, worth ${p.expected_r >= 0 ? "+" : ""}${p.expected_r.toFixed(2)}R (${fmtSignedEur(p.ev_eur)} expected profit) after ${p.cost_pct.toFixed(2)}% costs. Fractional Kelly sizes the loss at the stop to ${fmtEur(p.max_loss_eur)} (${p.risk_pct_of_capital}% of capital); leverage ${p.leverage}x keeps liquidation ${p.liq_pct.toFixed(1)}% away, well past the ${p.stop_pct.toFixed(2)}% stop.`;
}

function hydratePanel(r) {
  const root = document.querySelector(`tr.detail[data-for="${r.symbol}"]`);
  if (!root) return;
  drawChart(r);
  $$(`[data-chart="${r.symbol}"] button`, root).forEach((b) => b.addEventListener("click", (e) => {
    e.stopPropagation();
    state.chartTf[r.symbol] = b.dataset.tf;
    $$(`[data-chart="${r.symbol}"] button`, root).forEach((x) => x.classList.toggle("on", x === b));
    drawChart(r);
  }));
  const tabs = $(".tabs", root);
  const show = (name) => {
    state.tab[r.symbol] = name;
    $$(".tabbar button", tabs).forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
    $(".tabpane", tabs).innerHTML = tabHtml(r, name);
  };
  $$(".tabbar button", tabs).forEach((b) => b.addEventListener("click", () => show(b.dataset.tab)));
  show(state.tab[r.symbol] || "Technicals");
}

function tabHtml(r, name) {
  const t = r.tech || {}, pos = r.pos || {};
  if (name === "Technicals") {
    if (!t.ok) return `<p class="muted">Not enough price history.</p>`;
    const tfs = Object.keys(t.timeframes);
    const rows = [
      ["Trend score", (s) => `<span class="${cls(s.trend_score)}">${s.trend_score}</span>`],
      ["Momentum", (s) => `<span class="${cls(s.momentum_score)}">${s.momentum_score}</span>`],
      ["RSI 14", (s) => s.rsi], ["ADX", (s) => s.adx], ["MACD hist / ATR", (s) => s.macd_hist_atr],
      ["ATR %", (s) => s.atr_pct], ["BB width percentile", (s) => s.bb_width_pctile], ["Relative volume", (s) => s.rel_volume],
      ["Distance to EMA20 (ATR)", (s) => s.dist_ema20_atr], ["Range position (20 bars)", (s) => s.donchian_pos],
      ["Supertrend", (s) => (s.supertrend > 0 ? '<span class="up">up</span>' : '<span class="down">down</span>')],
      ["EMA 20 / 50 / 200", (s) => `${fmtPx(s.ema20)} / ${fmtPx(s.ema50)} / ${fmtPx(s.ema200)}`],
    ];
    const lv = t.levels || {};
    return `<div class="cols2"><table class="kv"><tr><th></th>${tfs.map((x) => `<th class="num">${x}</th>`).join("")}</tr>
      ${rows.map(([k, fn]) => `<tr><td class="muted">${k}</td>${tfs.map((x) => `<td class="num">${fn(t.timeframes[x]) ?? "–"}</td>`).join("")}</tr>`).join("")}</table>
      <div><table class="kv">
        <tr><td class="muted">Overall trend / momentum</td><td class="num">${t.trend_score} / ${t.momentum_score}</td></tr>
        <tr><td class="muted">Timeframe agreement</td><td class="num">${(t.tf_agreement * 100).toFixed(0)}%</td></tr>
        <tr><td class="muted">Returns 1d / 7d / 30d / 90d</td><td class="num">${["1d", "7d", "30d", "90d"].map((k) => `<span class="${cls(t.returns?.[k])}">${fmtPct(t.returns?.[k], 1, true)}</span>`).join(" / ")}</td></tr>
        <tr><td class="muted">Realized vol (30d, annualised)</td><td class="num">${fmtPct(t.realized_vol_30d, 0)}</td></tr>
        <tr><td class="muted">Support</td><td class="num">${(lv.support || []).map(fmtPx).join(" · ") || "–"}</td></tr>
        <tr><td class="muted">Resistance</td><td class="num">${(lv.resistance || []).map(fmtPx).join(" · ") || "–"}</td></tr>
        <tr><td class="muted">30d range</td><td class="num">${fmtPx(lv.low_30d)} – ${fmtPx(lv.high_30d)}</td></tr>
      </table>
      ${(t.signals || []).length ? `<ul class="notes">${t.signals.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>` : ""}
      ${(r.active_setups || []).length ? `<p class="mini" style="margin-top:12px">Active setups: ${r.active_setups.map((a) => `<b>${esc(a.tf)} ${esc(a.label)} ${a.side}</b> (n=${a.n}, win ${(a.win_rate * 100).toFixed(0)}%, ${a.expectancy_r >= 0 ? "+" : ""}${a.expectancy_r.toFixed(2)}R)`).join("; ")}</p>` : ""}
      </div></div>`;
  }
  if (name === "Positioning") {
    const d = r.decision;
    return `<div class="cols2"><table class="kv">
      <tr><td class="muted">Kraken funding</td><td class="num">${pos.kraken_funding_8h_pct ?? "–"}% / 8h (APR ${pos.kraken_funding_apr_pct ?? "–"}%)</td></tr>
      <tr><td class="muted">Kraken predicted next</td><td class="num">${pos.kraken_predicted_8h_pct ?? "–"}% / 8h</td></tr>
      <tr><td class="muted">Other venues (${(pos.venues || []).join(", ") || "none"})</td><td class="num">${pos.cross_funding_8h_pct ?? "–"}% / 8h</td></tr>
      <tr><td class="muted">Open interest Kraken / all venues</td><td class="num">${fmtUsd(pos.oi_usd_kraken)} / ${fmtUsd(pos.oi_usd_total)}</td></tr>
      <tr><td class="muted">OI change 4h / 24h (Binance)</td><td class="num">${fmtPct(pos.oi_change_4h_pct, 1, true)} / ${fmtPct(pos.oi_change_24h_pct, 1, true)}</td></tr>
      <tr><td class="muted">Long/short accounts (retail)</td><td class="num">${pos.ls_ratio_accounts ?? "–"} ${pos.long_accounts_pct ? `(${pos.long_accounts_pct}% long)` : ""}</td></tr>
      <tr><td class="muted">Top traders L/S (positions)</td><td class="num">${pos.ls_ratio_top_positions ?? "–"}</td></tr>
      <tr><td class="muted">Taker buy/sell (6h)</td><td class="num">${pos.taker_buy_sell_6h ?? "–"}</td></tr>
      <tr><td class="muted">Mark vs index premium</td><td class="num">${fmtPct(pos.premium_pct, 3, true)}</td></tr>
      <tr><td class="muted">Kraken 24h volume · spread</td><td class="num">${fmtUsd(r.ticker.volume_usd)} · ${(r.ticker.spread_frac * 100).toFixed(3)}%</td></tr>
      <tr><td class="muted">Positioning score</td><td class="num ${cls(pos.score)}">${pos.score ?? "–"}</td></tr>
    </table><div>${(pos.notes || []).length ? `<ul class="notes">${pos.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>` : `<p class="muted">No positioning extremes.</p>`}
    ${d ? `<p class="mini" style="margin-top:14px">Decision model: news impact <b>${d.news_score ?? "–"}</b>, social tone <b>${d.social_score ?? "–"}</b>, hype ${pct(d.hype)}, serious negative event ${pct(d.major_negative)}, major positive catalyst ${pct(d.major_positive)}.</p>` : ""}
    ${fundHtml(r)}</div></div>`;
  }
  if (name === "News") {
    if (!(r.news || []).length) return `<p class="muted">No headlines in the last 72 hours. Searched Google News/Bing, ${esc("12 crypto outlets, 7 Telegram channels")} and Binance/Upbit announcements.</p>`;
    return `<ul class="news">${r.news.map((n) => {
      const v = n.ai_impact != null ? n.ai_impact : n.lex;
      const c = v > 0.15 ? "pos" : v < -0.15 ? "neg" : "neu";
      const lbl = n.ai_impact != null ? `AI ${v > 0 ? "+" : ""}${v.toFixed(1)}` : v > 0.15 ? "bullish" : v < -0.15 ? "bearish" : "neutral";
      return `<li><span class="age">${ago(n.ts)} ago</span><span><a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a><span class="tags">${(n.tags || []).join(" · ")}</span><br><span class="src">${esc(n.source)}${n.ai_relevance != null ? ` · relevance ${(n.ai_relevance * 100).toFixed(0)}%` : ""}</span></span><span class="sent ${c}">${lbl}</span></li>`;
    }).join("")}</ul>`;
  }
  if (name === "Social") {
    const s = r.social || {}, bs = s.bluesky || {}, biz = s.biz || {};
    return `<div class="cols2"><div><h4 class="mini muted">Bluesky · ${bs.posts_24h ?? 0} posts 24h · ${bs.posts_48h ?? 0} in 48h · engagement ${bs.engagement_48h ?? 0}</h4>
      ${(bs.samples || []).length ? `<ul class="posts">${bs.samples.map((p) => `<li>${esc(p.text)}<br><small>${ago(p.ts)} ago · ♥ ${p.likes} · ⟳ ${p.reposts} ${p.url ? `· <a href="${esc(p.url)}" target="_blank" rel="noopener">open</a>` : ""}</small></li>`).join("")}</ul>` : `<p class="muted">No matching posts.</p>`}</div>
      <div><h4 class="mini muted">4chan /biz/ · ${biz.threads ?? 0} live threads · ${biz.replies ?? 0} replies</h4>
      ${(biz.subjects || []).length ? `<ul class="posts">${biz.subjects.map((t) => `<li><a href="${esc(t.url)}" target="_blank" rel="noopener">${esc(t.subject || "(no subject)")}</a> <small>${t.replies} replies</small></li>`).join("")}</ul>` : `<p class="muted">Not discussed.</p>`}
      ${r.fundamentals?.trending ? `<p class="mini">Trending: ${esc(r.fundamentals.trending.sources.join(", "))}</p>` : ""}</div></div>`;
  }
  if (name === "Backtest") {
    const bt = r.backtest || {};
    const tfs = Object.keys(bt);
    if (!tfs.length) return `<p class="muted">Not enough history to backtest.</p>`;
    return `<p class="mini">Each setup was replayed on this contract's own history: entry at the bar close, stop 1.5 ATR, target 3 ATR (2 ATR for mean reversion), exit at the time limit. Costs (fees + spread) included. Same-bar stop/target counts as a loss.</p>
      <table class="kv"><tr><th>Timeframe · setup</th><th class="num">Trades</th><th class="num">Win</th><th class="num">Stop</th><th class="num">Time-out</th><th class="num">Expectancy</th><th class="num">Bars to win</th><th>Now</th></tr>
      ${tfs.flatMap((tf) => Object.entries(bt[tf]).map(([k, v]) => `<tr><td>${tf} · ${esc(k.replace(":", " "))}</td><td class="num">${v.n}</td><td class="num">${(v.win_rate * 100).toFixed(0)}%</td><td class="num">${(v.loss_rate * 100).toFixed(0)}%</td><td class="num">${(v.timeout_rate * 100).toFixed(0)}%</td><td class="num ${cls(v.expectancy_r)}">${v.expectancy_r >= 0 ? "+" : ""}${v.expectancy_r.toFixed(2)}R</td><td class="num">${v.median_bars_win ?? "–"}</td><td>${v.active ? '<span class="tier trade">active</span>' : ""}</td></tr>`)).join("")}</table>`;
  }
  if (name === "Both sides") {
    const ps = r.plans || {};
    return `<table class="kv"><tr><th></th>${["long", "short"].map((s) => `<th class="num">${s.toUpperCase()}</th>`).join("")}</tr>
      ${[["Setup", (p) => `${p.setup_label} (${p.tf})`], ["Entry", (p) => fmtPx(p.entry)], ["Stop", (p) => `${fmtPx(p.stop)} (${p.stop_pct}%)`], ["Target", (p) => `${fmtPx(p.target)} (${p.target_pct}%)`],
         ["P(win) empirical / final", (p) => `${(p.p_emp_win * 100).toFixed(0)}% / ${(p.p_win * 100).toFixed(0)}%`], ["Gemini / decision", (p) => `${p.p_llm != null ? (p.p_llm * 100).toFixed(0) + "%" : "–"} / ${p.p_decision != null ? (p.p_decision * 100).toFixed(0) + "%" : "–"}`],
         ["Expected R", (p) => `<span class="${cls(p.expected_r)}">${p.expected_r.toFixed(2)}R</span>`], ["Expected profit", (p) => `${fmtSignedEur(p.ev_eur)} (${fmtPct(expPct(p.ev_eur, p.margin_eur), 1, true)})`], ["Margin × leverage", (p) => `${fmtEur(p.margin_eur)} × ${p.leverage}x`],
         ["Loss at stop", (p) => fmtEur(p.max_loss_eur)], ["Funding over hold", (p) => fmtPct(p.funding_cost_pct, 3, true)]]
        .map(([k, fn]) => `<tr><td class="muted">${k}</td>${["long", "short"].map((s) => `<td class="num">${ps[s] ? fn(ps[s]) : "–"}</td>`).join("")}</tr>`).join("")}</table>`;
  }
  if (name === "Data") {
    const i = r.inst;
    return `<div class="cols2"><table class="kv">
      <tr><td class="muted">Contract</td><td class="num">${esc(r.symbol)}</td></tr>
      <tr><td class="muted">Asset class / category</td><td class="num">${esc(i.asset_class)} / ${esc(i.category)}</td></tr>
      <tr><td class="muted">Max leverage (your platform)</td><td class="num">${i.max_leverage}x</td></tr>
      <tr><td class="muted">Maintenance margin</td><td class="num">${(i.maint_margin * 100).toFixed(1)}%</td></tr>
      <tr><td class="muted">Min order / tick</td><td class="num">${i.min_qty} / ${i.tick_size}</td></tr>
      <tr><td class="muted">Tradeable in your region</td><td class="num">${i.region_ok ? "yes" : "no"}</td></tr>
      <tr><td class="muted">Listed since</td><td class="num">${esc((i.opening_date || "").slice(0, 10))}</td></tr>
    </table><div>${(r.errors || []).length ? `<h4 class="mini muted">Data gaps</h4><ul class="notes">${r.errors.map((e) => `<li>${esc(e)}</li>`).join("")}</ul>` : `<p class="muted">All sources returned data for this ticker.</p>`}
    ${r.llm ? `<p class="mini">Gemini conviction ${r.llm.conviction}/5, preferred ${esc(r.llm.preferred_side)}.</p>` : ""}</div></div>`;
  }
  return "";
}
const pct = (x) => (x == null ? "–" : `${(x * 100).toFixed(0)}%`);
function fundHtml(r) {
  const f = r.fundamentals || {}, cg = r.cg;
  const out = [];
  if (cg) out.push(`CoinGecko #${cg.rank ?? "–"} · mcap ${fmtUsd(cg.market_cap)} · FDV ${fmtUsd(cg.fdv)} · ${cg.ath_change_pct != null ? cg.ath_change_pct.toFixed(0) + "% from ATH" : ""}${cg.circulating_ratio ? ` · ${(cg.circulating_ratio * 100).toFixed(0)}% of supply circulating` : ""}`);
  if (f.defillama) out.push(`TVL ${fmtUsd(f.defillama.tvl)} (${esc(f.defillama.protocol)}) · 1d ${fmtPct(f.defillama.tvl_change_1d, 1, true)} · 7d ${fmtPct(f.defillama.tvl_change_7d, 1, true)}`);
  if (f.earnings) out.push(`Earnings ${f.earnings.date} (${f.earnings.days_away}d, ${esc(f.earnings.time || "")})`);
  return out.length ? `<p class="mini" style="margin-top:14px">${out.join("<br>")}</p>` : "";
}

// ---------- chart ----------
function defaultTf(r) {
  const want = r.final?.plan?.tf;
  if (want && r.chart?.[want]) return want;
  return r.chart?.["4h"] ? "4h" : "1h";
}

function niceStep(raw) {
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const f = raw / p;
  return (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * p;
}

function drawChart(r) {
  const svg = document.querySelector(`svg[data-svg="${r.symbol}"]`);
  if (!svg) return;
  const W = Math.max(320, Math.round(svg.clientWidth || 600)), H = Math.round(svg.clientHeight || 240);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const tf = state.chartTf[r.symbol] || defaultTf(r);
  const data = r.chart?.[tf] || [];
  if (!data.length) { svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" fill="currentColor" text-anchor="middle" opacity=".5" font-size="12">No chart data</text>`; return; }
  const p = r.final?.plan || {};
  const padR = 100, padT = 10, padB = 22, plotW = W - padR;
  let lo = Math.min(...data.map((d) => d[3])), hi = Math.max(...data.map((d) => d[2]));
  for (const v of [p.stop, p.target, p.entry]) if (v) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
  const liqIn = p.liquidation && p.liquidation > lo - (hi - lo) * 0.25 && p.liquidation < hi + (hi - lo) * 0.25;
  if (liqIn) { lo = Math.min(lo, p.liquidation); hi = Math.max(hi, p.liquidation); }
  const span = hi - lo || hi * 0.01;
  lo -= span * 0.05; hi += span * 0.05;
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * (H - padT - padB);
  const n = data.length, cw = plotW / n;
  const css = getComputedStyle(document.documentElement);
  const v = (k) => css.getPropertyValue(k).trim();
  const up = v("--up"), down = v("--down"), faint = v("--faint"), blue = v("--blue"), grid = v("--line-soft"), ink = v("--bg");
  let g = "";
  // Price grid + axis.
  const step = niceStep((hi - lo) / 5);
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) {
    g += `<line x1="0" x2="${plotW}" y1="${y(t)}" y2="${y(t)}" stroke="${grid}" stroke-width="1"/><text x="${plotW + 8}" y="${y(t) + 4}" fill="${faint}" font-size="11">${fmtPx(t)}</text>`;
  }
  // Time axis.
  const every = Math.max(1, Math.round(n / 6));
  for (let i = every; i < n; i += every) {
    const d = new Date(data[i][0] * 1000);
    const label = tf === "1h" ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : d.toLocaleDateString([], { day: "numeric", month: "short" });
    g += `<text x="${i * cw + cw / 2}" y="${H - 6}" fill="${faint}" font-size="11" text-anchor="middle">${label}</text>`;
  }
  // Candles.
  data.forEach((d, i) => {
    const [, o, h, l, c] = d;
    const x = i * cw + cw / 2;
    const col = c >= o ? up : down;
    g += `<line x1="${x}" x2="${x}" y1="${y(h)}" y2="${y(l)}" stroke="${col}" stroke-width="1"/>`;
    const top = y(Math.max(o, c)), bh = Math.max(1, Math.abs(y(o) - y(c)));
    g += `<rect x="${x - cw * 0.34}" y="${top}" width="${Math.max(1, cw * 0.68)}" height="${bh}" fill="${col}"/>`;
  });
  // Trade levels with price tags on the axis (entry drawn like a draft order).
  const levels = [[p.target, up, "TP", "4 3", ink], [p.entry, blue, "Entry", "5 4", "#fff"], [p.stop, down, "SL", "4 3", ink]];
  if (liqIn) levels.push([p.liquidation, faint, "Liq", "1 3", ink]);
  const tags = levels.filter((l) => l[0]).map((l) => ({ l, ty: y(l[0]) })).sort((a, b) => a.ty - b.ty);
  for (let i = 1; i < tags.length; i++) if (tags[i].ty - tags[i - 1].ty < 18) tags[i].ty = tags[i - 1].ty + 18;
  for (const { l: [val, col, label, dash, txt], ty } of tags) {
    g += `<line x1="0" x2="${plotW}" y1="${y(val)}" y2="${y(val)}" stroke="${col}" stroke-width="1" stroke-dasharray="${dash}"/>`;
    g += `<rect x="${plotW + 2}" y="${ty - 9}" width="${padR - 4}" height="18" rx="2" fill="${col}"/><text x="${plotW + 7}" y="${ty + 4}" fill="${txt}" font-size="11" font-weight="500"><tspan opacity=".75">${label}</tspan> ${fmtPx(val)}</text>`;
  }
  if (!liqIn && p.liquidation) g += `<text x="${plotW - 6}" y="${p.side === "long" ? H - padB - 6 : padT + 12}" fill="${faint}" font-size="11" text-anchor="end">Liq ${fmtPx(p.liquidation)} ${p.side === "long" ? "↓" : "↑"}</text>`;
  svg.innerHTML = g;
}

let resizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => state.rows.filter((r) => state.open.has(r.symbol)).forEach(drawChart), 150);
});

// ---------- settings ----------
const SETTINGS_FORM = [
  ["Money", [
    ["capital_eur", "Capital (€)", "number"], ["margin_min_eur", "Min margin per trade (€)", "number"], ["margin_max_eur", "Max margin per trade (€)", "number"],
    ["leverage_min", "Min leverage", "number"], ["leverage_max", "Max leverage", "number"],
    ["risk_profile", "Risk profile", ["conservative", "balanced", "growth"], "growth = ½ Kelly, ≤10% of capital lost per stop"],
    ["max_positions", "Max open positions", "number"], ["max_portfolio_margin_pct", "Max share of capital as margin", "number"],
  ]],
  ["Kraken", [
    ["region", "Platform", ["eu", "intl"], "eu = Kraken EU (MiFID) contracts and 10x retail cap"],
    ["taker_fee", "Taker fee", "number"], ["min_volume_usd", "Min 24h volume ($)", "number"],
  ]],
  ["AI", [
    ["llm_enabled", "Use AI", "checkbox"], ["gemini_model", "Gemini model (per ticker)", "text"], ["gemini_thinking", "Thinking level", ["minimal", "low", "medium", "high"]],
    ["deep_model", "Gemini model (web deep-dive)", "text"], ["deep_dive_count", "Deep-dive top N", "number"],
    ["decision_provider", "Decision model", ["auto", "jev", "gemini", "off"], "auto = Jev if TYPESAFE_API_KEY is set, else Gemini Decision 1"],
    ["jev_model", "Jev model", "text"], ["monthly_budget_eur", "Monthly AI budget (€)", "number"], ["llm_concurrency", "Parallel AI calls", "number"],
  ]],
];

function renderSettings() {
  const s = state.status?.settings || {};
  const k = state.status?.keys || {};
  $("#settingsForm").innerHTML = SETTINGS_FORM.map(([legend, fields]) => `<fieldset><legend>${legend}</legend>${fields.map(([key, label, type, hint]) => {
    let input;
    if (Array.isArray(type)) input = `<select name="${key}">${type.map((o) => `<option ${s[key] === o ? "selected" : ""}>${o}</option>`).join("")}</select>`;
    else if (type === "checkbox") input = `<input type="checkbox" name="${key}" ${s[key] ? "checked" : ""}/>`;
    else input = `<input type="${type}" name="${key}" value="${esc(s[key])}" step="any"/>`;
    return `<label><span>${label}${hint ? `<small>${esc(hint)}</small>` : ""}</span>${input}</label>`;
  }).join("")}</fieldset>`).join("") + `
    <div class="keys">Keys are read from <code>.env</code> or your shell. Gemini: <b class="${k.gemini ? "up" : "down"}">${k.gemini ? "found" : "missing"}</b> (<code>GEMINI_API_KEY</code>) · Jev: <b class="${k.typesafe ? "up" : "down"}">${k.typesafe ? "found" : "missing"}</b> (<code>TYPESAFE_API_KEY</code>)</div>
    <button class="save" type="submit">Save settings</button>`;
}

function openDrawer(on) {
  $("#drawer").classList.toggle("open", on);
  $("#drawer").setAttribute("aria-hidden", String(!on));
  $("#scrim").hidden = !on;
  if (on) renderSettings();
}

// ---------- track record ----------
async function renderTrack() {
  const el = $("#trackView");
  el.innerHTML = `<p class="muted">Loading…</p>`;
  const { stats: s, recs } = await api("/api/track");
  const cal = (s.calibration || []).map((b) => `<tr><td>${b.range}</td><td class="num">${b.n}</td><td class="num">${(b.predicted * 100).toFixed(0)}%</td><td class="num">${(b.actual * 100).toFixed(0)}%</td></tr>`).join("");
  el.innerHTML = `<div class="track-head"><div><h1>Track record</h1><p>Every trade and watch recommendation is journaled and replayed against real 15-minute candles: target first, stop first, or closed at the time limit. This is how you check whether the probabilities deserve your money.</p></div>
    <button class="ghost" id="trackRefresh">Re-check open calls</button></div>
    <div class="ctx-figs">
      <div class="fig"><div class="k">Calls</div><div class="v">${s.total}</div><div class="s">${s.open} still open</div></div>
      <div class="fig"><div class="k">Win rate</div><div class="v">${s.win_rate != null ? (s.win_rate * 100).toFixed(0) + "%" : "–"}</div><div class="s">predicted ${s.predicted_win_rate != null ? (s.predicted_win_rate * 100).toFixed(0) + "%" : "–"}</div></div>
      <div class="fig"><div class="k">Avg result</div><div class="v ${cls(s.avg_r)}">${s.avg_r != null ? (s.avg_r >= 0 ? "+" : "") + s.avg_r.toFixed(2) + "R" : "–"}</div><div class="s">predicted ${s.predicted_avg_r != null ? s.predicted_avg_r.toFixed(2) + "R" : "–"}</div></div>
      <div class="fig"><div class="k">Total</div><div class="v ${cls(s.total_r)}">${s.total_r != null ? (s.total_r >= 0 ? "+" : "") + s.total_r + "R" : "–"}</div><div class="s">${s.closed} closed</div></div>
    </div>
    ${cal ? `<div><h4 class="mini muted">Calibration: predicted vs actual win rate</h4><table class="kv" style="max-width:520px"><tr><th>Predicted P(win)</th><th class="num">Calls</th><th class="num">Predicted</th><th class="num">Actual</th></tr>${cal}</table></div>` : ""}
    <div><table class="kv"><tr><th>When</th><th>Ticker</th><th>Side</th><th class="num">Entry</th><th class="num">Stop</th><th class="num">Target</th><th class="num">P(win)</th><th class="num">Exp. R</th><th>Status</th><th class="num">Result</th></tr>
    ${recs.map((r) => `<tr><td class="muted">${new Date(r.ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}</td><td><b>${esc(r.symbol.replace("PF_", "").replace(/USD$/, ""))}</b></td><td><span class="side ${r.side}">${r.side.toUpperCase()}</span></td><td class="num">${fmtPx(r.entry)}</td><td class="num">${fmtPx(r.stop)}</td><td class="num">${fmtPx(r.target)}</td><td class="num">${(r.p_win * 100).toFixed(0)}%</td><td class="num">${r.expected_r.toFixed(2)}</td><td>${esc(r.status)}</td><td class="num ${cls(r.outcome_r)}">${r.outcome_r != null ? (r.outcome_r >= 0 ? "+" : "") + r.outcome_r.toFixed(2) + "R" : ""}</td></tr>`).join("") || `<tr><td colspan="10" class="muted">No calls yet. Run a scan.</td></tr>`}
    </table></div>`;
  $("#trackRefresh").addEventListener("click", async (e) => {
    e.target.textContent = "Checking…";
    await api("/api/track/refresh", { method: "POST" });
    renderTrack();
  });
}

function renderFoot() {
  const sm = state.scan?.summary;
  if (!sm) { $("#foot").innerHTML = ""; return; }
  const cov = sm.coverage;
  const src = Object.entries(sm.sources || {});
  $("#foot").innerHTML = `
    <div>Coverage: <b>${cov.analysed}</b> of <b>${cov.kraken_perpetuals}</b> perpetuals listed on Kraken analysed${cov.region_restricted.length ? `, ${cov.region_restricted.length} not offered on your platform (${cov.region_restricted.map((s) => s.replace("PF_", "").replace(/USD$/, "")).join(", ")})` : ""}.</div>
    <details><summary>Data sources this scan (${src.filter(([, v]) => v.ok).length}/${src.length} ok)</summary><ul>${src.map(([k, v]) => `<li class="${v.ok ? "" : "down"}">${esc(k)}: ${v.ok ? "ok" : "unavailable"} ${v.detail ? "· " + esc(v.detail) : ""}</li>`).join("")}</ul></details>
    ${cov.partial_or_failed.length ? `<details><summary>${cov.partial_or_failed.length} tickers with data gaps</summary><ul>${cov.partial_or_failed.map((x) => `<li>${esc(x.symbol)}: ${esc(x.errors.join("; "))}</li>`).join("")}</ul></details>` : ""}
    <div>Estimates, not promises. Probabilities come from backtests on recent history, blended with AI judgement; leverage magnifies both outcomes. Stops can slip in fast markets, and the worst case is the full margin.</div>`;
}

function renderAll() {
  renderContext();
  renderPortfolio();
  renderTable();
  renderFoot();
  renderBudget();
}

// ---------- wiring ----------
function bind() {
  $("#scanBtn").addEventListener("click", async () => {
    if (state.status?.running || $("#scanBtn").classList.contains("running")) {
      await api("/api/scan/cancel", { method: "POST" }).catch(() => {});
      setRunning(false);
      return;
    }
    state.stages = {};
    $("#rail").hidden = false;
    renderRail();
    railLog("Starting…");
    try {
      await api("/api/scan", { method: "POST" });
      setRunning(true);
      state.status && (state.status.running = true);
    } catch (e) { railLog(e.message, "warn"); }
  });
  $("#rows").addEventListener("click", (e) => {
    const tr = e.target.closest("tr.row");
    if (tr && !e.target.closest("a")) toggleRow(tr.dataset.sym);
  });
  $("#rows").addEventListener("keydown", (e) => {
    const tr = e.target.closest("tr.row");
    if (tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); toggleRow(tr.dataset.sym); }
  });
  $$(".chips[data-filter]").forEach((g) => g.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    state.filters[g.dataset.filter] = b.dataset.v;
    $$("button", g).forEach((x) => x.classList.toggle("on", x === b));
    renderTable();
  }));
  $("#search").addEventListener("input", (e) => { state.filters.q = e.target.value; renderTable(); });
  $$("th[data-sort]").forEach((th) => th.addEventListener("click", () => {
    const k = th.dataset.sort;
    state.sort = { key: k, asc: state.sort.key === k ? !state.sort.asc : ["rank", "display", "loss", "hold"].includes(k) };
    renderTable();
  }));
  $("#settingsBtn").addEventListener("click", () => openDrawer(true));
  $("#closeDrawer").addEventListener("click", () => openDrawer(false));
  $("#scrim").addEventListener("click", () => openDrawer(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") openDrawer(false); });
  $("#settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const patch = {};
    for (const [, fields] of SETTINGS_FORM) for (const [key, , type] of fields) patch[key] = type === "checkbox" ? fd.has(key) : fd.get(key);
    const saved = await api("/api/settings", { method: "POST", body: JSON.stringify(patch) });
    state.status.settings = saved;
    renderBudget();
    openDrawer(false);
    railLog("Settings saved. They apply to the next scan.");
  });
  $$(".view").forEach((b) => b.addEventListener("click", () => {
    $$(".view").forEach((x) => x.classList.toggle("on", x === b));
    const track = b.dataset.view === "track";
    $("#scannerView").hidden = track;
    $("#trackView").hidden = !track;
    if (track) renderTrack();
  }));
}

bind();
connect();
await loadStatus();
await loadLatest();
