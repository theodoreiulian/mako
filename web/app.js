// Remora dashboard: monitors the trading bot. Vanilla ES module, no build step.
import { helpBtn, initHelpSystem, registerHelpTerms } from "/static/help.js";
import { dayBars, equityChart, priceTrack, rBars } from "/static/charts.js";
import { ago, cls, esc, eur, inTime, pct, px, qty, R, signedEur, title, until, when } from "/static/format.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const VIEWS = ["overview", "trades", "signals", "reviews"];
const S = { view: "overview", state: null, equity: null, range: "7d", trades: null, signals: null, scanId: null, reviews: null, open: new Set(), detail: {}, source: "all", feed: "all" };

registerHelpTerms({
  equity: { title: "Equity", body: "Everything in your Kraken Futures account, including the unrealized result of open positions. Results below it ignore deposits and withdrawals." },
  risk: { title: "Risk in use", body: "Margin is the cash locked behind open positions; the bot keeps at least the marked minimum in use. Open risk is what the account would lose from here if every stop-loss were hit at once.", tip: "The bot opens nothing that would push either bar past its limit." },
  drawdown: { title: "Drawdown", body: "How far the account is below its highest point, not counting withdrawals. At the limit the bot stops opening trades until you press Resume." },
  r: { title: "R-multiple", body: "Result divided by the amount risked at the stop. +2R made twice the risk; −1R is a full stop-loss." },
  track: { title: "Price track", body: "From the stop-loss (left) to the target (right). The tick is your entry, the dot is the current price. Sunday trades have no target; they close at a fixed time." },
  shadow: { title: "Every signal, followed", body: "The scanner's signals are all tracked to their outcome on real prices, whether or not the bot traded them. With a small account this is the main evidence the weekly review learns from." },
  source: { title: "Weekly, Sunday, adopted", body: "Weekly trades come from the daily scan and always have priority. Sunday trades fade weekend moves on stock perps using leftover margin. Adopted positions were opened outside the bot." },
});

// ---------- data ----------
async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}
const control = async (action) => {
  try {
    await api("/api/control", { method: "POST", headers: { "Content-Type": "application/json", "X-Remora": "1" }, body: JSON.stringify({ action }) });
  } catch (e) { fail(`Could not send the request: ${e.message}`); }
  await refreshState();
};

// Replace a section's HTML only when it changed, so hover and focus survive polling.
const last = new Map();
function put(el, html) {
  if (last.get(el) === html) return false;
  last.set(el, html);
  el.innerHTML = html;
  return true;
}
const empty = (h, p) => `<div class="empty"><h3>${esc(h)}</h3><p>${esc(p)}</p></div>`;
const side = (s) => `<span class="side ${s === "long" || s === "short" ? s : "none"}">${esc(s || "none")}</span>`;
const tag = (t) => `<span class="tag ${esc(t)}">${esc(title(t))}</span>`;
const stat = (k, v, s = "", help = "") => `<div class="stat"><div class="k">${k}${help ? helpBtn(help) : ""}</div><div class="v">${v}</div>${s ? `<div class="s">${s}</div>` : ""}</div>`;
const chips = (name, opts, cur) => `<div class="chips" data-chips="${name}">${opts.map(([v, l]) => `<button type="button" data-v="${v}" aria-pressed="${v === cur}">${l}</button>`).join("")}</div>`;

// ---------- header ----------
const STATUS = {
  running: ["ok", "Trading"], paused: ["warn", "Paused"], halted: ["bad", "Halted"], closing: ["warn", "Closing all"],
  offline: ["bad", "Bot offline"], never_started: ["idle", "Not started"], unreachable: ["bad", "Dashboard offline"],
};
let failure = "";
function fail(msg) { failure = msg; renderHeader(); }

function renderHeader() {
  const s = S.state, key = failure && !s ? "unreachable" : s?.status || "never_started";
  const [tone, label] = STATUS[key];
  put($("#statusPill"), `<i class="dot ${tone}"></i><b>${label}</b>${s?.cycle_age_s != null ? `<span class="muted">checked ${ago(s.cycle_age_s)}</span>` : ""}`);
  const up = s && !["never_started"].includes(s.status);
  const paused = s?.status === "paused" || s?.status === "halted";
  $("#pauseBtn").hidden = $("#closeAllBtn").hidden = !up;
  $("#pauseBtn").textContent = paused ? "Resume" : "Pause";
  $("#pauseBtn").title = paused ? "Let the bot open trades again" : "Stop opening trades; open positions stay managed";
  $("#closeAllBtn").disabled = !s?.positions?.length || s.status === "closing";
  const msg = failure || {
    halted: `The bot stopped opening trades: ${s?.status_reason}. Open positions keep their stops and exits. Press Resume to continue.`,
    paused: `No new trades: ${s?.status_reason}. Open positions are still managed.`,
    offline: `The bot has not checked the account for ${ago(s?.cycle_age_s || 0, true)}. Stops and targets still rest at Kraken; timed exits will be late.`,
    never_started: "The bot has not run on this machine yet. Start it with: python -m remora.bot run",
  }[s?.status] || "";
  $("#alert").hidden = !msg;
  $("#alert").className = `alert ${failure || ["offline", "halted"].includes(s?.status) ? "bad" : "warn"}`;
  $("#alert").textContent = msg;
  document.title = s?.account?.equity_eur ? `${eur(s.account.equity_eur)} · Remora` : "Remora";
}

// ---------- overview ----------
function meter(label, used, limit, base, floor = 0) {
  const f = base ? used / base : 0, over = f > limit * 1.001;
  return `<div class="meter"><div class="m-top"><span>${label}</span><b>${eur(used)}</b><span class="muted">${pct(f)} of ${pct(limit)} max</span></div>
    <div class="m-track" role="img" aria-label="${label}: ${pct(f)}, limit ${pct(limit)}"><i class="${over ? "over" : ""}" style="width:${Math.min(100, (f / limit) * 100)}%"></i>${floor ? `<b class="floor" style="left:${(floor / limit) * 100}%"></b>` : ""}</div>${floor ? `<small class="${f < floor ? "warn-t" : "muted"}">${f < floor ? `Under the ${pct(floor)} minimum: looking for trades` : `Above the ${pct(floor)} minimum`}</small>` : ""}</div>`;
}

function scheduleCard(s) {
  const c = s.schedule, sun = c.sunday, rows = [];
  rows.push([c.weekly_scan, s.scan?.kind === "weekly" ? "Weekly scan running now" : "Weekly scan",
    c.entry_weekdays.includes(new Date(c.weekly_scan * 1000).getUTCDay() === 0 ? 6 : new Date(c.weekly_scan * 1000).getUTCDay() - 1) ? "may open trades" : "opens trades only below the margin minimum"]);
  rows.push([c.sunday_entry > s.now ? c.sunday_entry : sun.exit, c.sunday_entry > s.now ? "Sunday trades open" : "Sunday trades close", sun.skipped_holidays && c.sunday_entry > s.now ? `${sun.skipped_holidays} US holiday weekend${sun.skipped_holidays > 1 ? "s" : ""} skipped` : ""]);
  rows.push([c.review, "Weekly review", "Claude Code"]);
  rows.sort((a, b) => a[0] - b[0]);
  return `<ol class="sched">${rows.map(([t, l, n]) => `<li><span class="in">${until(t - s.now)}</span><span><b>${l}</b>${n ? `<small>${n}</small>` : ""}</span><time>${when(t)}</time></li>`).join("")}</ol>`;
}

function positionRow(p, now) {
  const gain = p.upnl_eur, left = p.deadline_ts ? p.deadline_ts - now : null;
  return `<tr>
    <th scope="row"><div class="sym"><b>${esc(p.display)}</b>${side(p.side)}<span class="muted">${qty(p.leverage)}x</span></div><small>${tag(p.source)}</small></th>
    <td class="num">${eur(p.notional_eur)}<small>${eur(p.margin_eur)} margin</small></td>
    <td class="num"><b class="${cls(gain)}">${signedEur(gain)}</b><small>${p.risk_eur ? R(gain / p.risk_eur) : "–"}</small></td>
    <td class="track-cell">${priceTrack(p)}</td>
    <td class="num">${px(p.entry_px)}<small>now ${px(p.mark_px)}</small></td>
    <td class="num">${p.status === "closing" ? "closing" : p.status === "opening" ? "opening" : left == null ? "–" : until(left)}<small>${p.deadline_ts ? when(p.deadline_ts) : ""}</small></td>
    <td>${p.stop_on_exchange ? `<span class="ok-t">Resting at Kraken</span>` : `<span class="bad-t">Missing, being placed</span>`}</td>
  </tr>`;
}

function renderOverview() {
  const s = S.state, el = $("#view-overview");
  if (!s) return;
  if (!$(".cards", el)) {
    el.innerHTML = `<div class="cards"><article class="card" data-p="equity"></article><article class="card" data-p="week"></article><article class="card" data-p="risk"></article><article class="card" data-p="sched"></article></div>
      <article class="panel" data-p="chart"><header><h2>Equity</h2>${chips("range", [["24h", "24h"], ["7d", "7 days"], ["30d", "30 days"], ["all", "All"]], S.range)}</header><div class="chart-box" id="eqChart"></div></article>
      <article class="panel" data-p="pos"></article><article class="panel" data-p="feed"></article>`;
  }
  const P = (n) => $(`[data-p="${n}"]`, el), a = s.account, w = s.slots;
  put(P("equity"), `<div class="k">Account equity${helpBtn("equity")}</div><div class="big">${eur(a.equity_eur)}</div>
    <dl class="mini"><div><dt>24 hours</dt><dd class="${cls(s.day_eur)}">${signedEur(s.day_eur)}</dd></div><div><dt>Since start</dt><dd class="${cls(s.result_eur)}">${signedEur(s.result_eur)}${s.start_equity_eur && s.result_eur != null ? ` <span class="muted">${pct(s.result_eur / s.start_equity_eur, 1, true)}</span>` : ""}</dd></div><div><dt>Drawdown${helpBtn("drawdown")}</dt><dd>${pct(s.drawdown, 1)} <span class="muted">of ${pct(s.limits.drawdown_halt_pct)} max</span></dd></div></dl>`);
  if (put(P("week"), `<div class="k">Last 7 days</div><div class="big ${cls(s.week_eur)}">${signedEur(s.week_eur)}</div><div id="dayBars"></div>`)) drawDays();
  put(P("risk"), `<div class="k">Risk in use${helpBtn("risk")}</div>${meter("Margin", a.margin_eur || 0, s.limits.max_margin_pct, a.equity_eur, s.margin_floor)}${meter("Open risk", a.open_risk_eur || 0, s.limits.max_open_risk_pct, a.equity_eur)}<p class="note">${s.positions.filter((p) => p.source !== "sunday").length} of ${w.weekly} weekly slots, ${s.positions.filter((p) => p.source === "sunday").length} of ${w.sunday} Sunday slots</p>`);
  put(P("sched"), `<div class="k">Next up</div>${scheduleCard(s)}`);
  put(P("pos"), `<header><h2>Open positions</h2><span class="muted">${s.positions.length || "none"}</span></header>${s.positions.length ? `<div class="scroll"><table class="grid"><thead><tr><th>Contract${helpBtn("source")}</th><th class="num">Size</th><th class="num">Result</th><th>Stop to target${helpBtn("track")}</th><th class="num">Entry</th><th class="num">Closes in</th><th>Stop-loss</th></tr></thead><tbody>${s.positions.map((p) => positionRow(p, s.now)).join("")}</tbody></table></div>` : empty("No open positions", `The next scan is ${until(s.schedule.weekly_scan - s.now)} away. The bot also scans whenever less than 80% of the account is in use.`)}`);
  const ev = s.events.filter((e) => S.feed === "all" || (S.feed === "trades" ? ["open", "close", "adopt", "extend", "stop_set"].includes(e.kind) : e.level !== "info"));
  put(P("feed"), `<header><h2>Activity</h2>${chips("feed", [["all", "All"], ["trades", "Trades"], ["problems", "Problems"]], S.feed)}</header>${ev.length ? `<ol class="feed">${ev.slice(0, 40).map((e) => `<li class="${esc(e.level)}"><time>${when(e.ts)}</time><span>${esc(e.msg)}</span></li>`).join("")}</ol>` : empty("Nothing here", S.feed === "problems" ? "No problems recorded recently." : "The bot's actions will be listed here.")}`);
}
function drawDays() { const el = $("#dayBars"); if (el && S.equity) dayBars(el, S.equity.days.slice(-7)); }
function drawEquity() { const el = $("#eqChart"); if (el && S.equity) equityChart(el, S.equity.points, S.range); }

// ---------- trades ----------
const EXIT = { stop: "Stop-loss", target: "Target", time: "Time limit", sunday_exit: "Monday exit", signal_flip: "Signal reversed", close_all: "Closed on request", external: "Closed outside the bot", liquidation: "Liquidated", unprotected: "Stop refused" };
function breakdown(name, d, labels = {}) {
  const rows = Object.entries(d || {});
  return `<table class="kv"><caption>${name}</caption><thead><tr><th></th><th class="num">Trades</th><th class="num">Won</th><th class="num">Avg R</th>${rows[0]?.[1].net_eur != null ? `<th class="num">Net</th>` : ""}</tr></thead><tbody>${rows.map(([k, v]) => `<tr><th scope="row">${esc(labels[k] || title(k))}</th><td class="num">${v.n}</td><td class="num">${pct(v.win_rate)}</td><td class="num">${R(v.avg_r)}${v.se_r != null ? ` <span class="muted">±${v.se_r.toFixed(2)}</span>` : ""}</td>${v.net_eur != null ? `<td class="num ${cls(v.net_eur)}">${signedEur(v.net_eur)}</td>` : ""}</tr>`).join("")}</tbody></table>`;
}
function tradeDetail(t) {
  const d = S.detail[t.id];
  if (!d) return `<div class="detail muted">Loading…</div>`;
  const pil = Object.entries(d.pillars || {});
  return `<div class="detail"><div>${d.headline ? `<h3>${esc(d.headline)}</h3>` : ""}<p>${esc(d.thesis || d.note || "No scan record: this position was not opened by a scan.")}</p>${d.flags.length ? `<ul class="flags">${d.flags.map((f) => `<li>${esc(f)}</li>`).join("")}</ul>` : ""}</div>
    <div><dl class="mini cols"><div><dt>Planned entry</dt><dd>${px(t.plan_entry_px)}</dd></div><div><dt>Stop</dt><dd>${px(t.stop_px)}</dd></div><div><dt>Target</dt><dd>${px(t.target_px)}</dd></div><div><dt>Worst point</dt><dd>${t.mae_pct != null ? `−${t.mae_pct.toFixed(1)}%` : "–"}</dd></div><div><dt>Best point</dt><dd>${t.mfe_pct != null ? `+${t.mfe_pct.toFixed(1)}%` : "–"}</dd></div><div><dt>Fees</dt><dd>${eur((t.fees_usd || 0) / (t.eurusd || 1))}</dd></div><div><dt>Funding</dt><dd>${signedEur((t.funding_usd || 0) / (t.eurusd || 1))}</dd></div><div><dt>Expected</dt><dd>${R(t.expected_r)}</dd></div></dl>
    ${pil.length ? `<div class="pillars">${pil.map(([k, v]) => `<div><span>${esc(title(k))}</span><i><b style="width:${Math.max(0, Math.min(100, v || 0))}%"></b></i><span class="num">${Math.round(v || 0)}</span></div>`).join("")}</div>` : ""}</div></div>`;
}
function renderTrades() {
  const el = $("#view-trades"), d = S.trades;
  if (!d) return put(el, `<p class="loading">Loading trades…</p>`);
  const p = d.performance, a = p.trades.all, rate = S.state?.account?.eurusd || 1;
  if (!d.trades.length) return put(el, `<article class="panel">${empty("No closed trades yet", "Each closed trade appears here with its exact fees and funding from Kraken's account log.")}</article>`);
  const list = d.trades.filter((t) => S.source === "all" || t.source === S.source);
  const html = `<div class="strip">${stat("Net result", `<span class="${cls(a.net_eur)}">${signedEur(a.net_eur)}</span>`, `${a.n} trades`)}${stat("Won", pct(a.win_rate))}${stat("Average", R(a.avg_r), a.se_r != null ? `± ${a.se_r.toFixed(2)}, predicted ${R(a.pred_r)}` : "", "r")}${stat("Fees paid", eur(p.fees_usd / rate))}${stat("Funding", signedEur(p.funding_usd / rate))}${stat("Max drawdown", pct(p.max_drawdown, 1))}</div>
    <article class="panel"><header><h2>Every trade, oldest first</h2><span class="muted">height is the result in R</span></header><div class="chart-box" id="rChart"></div></article>
    <article class="panel"><header><h2>Where results come from</h2></header><div class="tri">${breakdown("Type", p.trades.by_source)}${breakdown("Side", p.trades.by_side)}${breakdown("Exit", p.trades.by_exit_reason, EXIT)}</div></article>
    <article class="panel"><header><h2>Closed trades</h2>${chips("source", [["all", "All"], ["weekly", "Weekly"], ["sunday", "Sunday"], ["adopted", "Adopted"]], S.source)}</header>${list.length ? `<div class="scroll"><table class="grid"><thead><tr><th>Contract</th><th>Closed</th><th class="num">Held</th><th class="num">Entry</th><th class="num">Exit</th><th>Why it closed</th><th class="num">Result</th><th class="num">R</th><th></th></tr></thead><tbody>${list.map((t) => `<tr class="click" data-trade="${t.id}"><th scope="row"><div class="sym"><b>${esc(t.display)}</b>${side(t.side)}${tag(t.source)}</div></th><td>${when(t.closed_at)}</td><td class="num">${inTime(t.closed_at - t.opened_at)}</td><td class="num">${px(t.entry_px)}</td><td class="num">${px(t.exit_px)}</td><td>${esc(EXIT[t.exit_reason] || title(t.exit_reason))}</td><td class="num"><b class="${cls(t.net_eur)}">${signedEur(t.net_eur)}</b></td><td class="num">${R(t.r)}</td><td><button type="button" class="more" aria-expanded="${S.open.has(t.id)}" aria-label="Details of trade ${t.id}">${S.open.has(t.id) ? "Hide" : "Details"}</button></td></tr>${S.open.has(t.id) ? `<tr class="sub"><td colspan="9">${tradeDetail(t)}</td></tr>` : ""}`).join("")}</tbody></table></div>` : empty("None of this type yet", "Pick another filter to see other trades.")}</article>`;
  if (put(el, html)) rBars($("#rChart"), [...d.trades].reverse());
}

// ---------- signals ----------
const ACTION = { open: ["ok-t", "Opened"], skip: ["muted", "Not opened"], hold: ["", "Kept"], extend: ["ok-t", "Held longer"], close: ["bad-t", "Closed"] };
function renderSignals() {
  const el = $("#view-signals"), d = S.signals;
  if (!d) return put(el, `<p class="loading">Loading signals…</p>`);
  const c = d.scan, sh = d.shadows;
  const picker = d.scans.length ? `<select id="scanPick" aria-label="Scan">${d.scans.map((s) => `<option value="${s.id}" ${c?.id === s.id ? "selected" : ""} ${s.status !== "done" ? "disabled" : ""}>${title(s.kind)} · ${when(s.started_at)}${s.status !== "done" ? ` · ${s.status}` : ""}</option>`).join("")}</select>` : "";
  let html = `<article class="panel"><header><h2>What the scan found and what the bot did</h2>${picker}</header>`;
  if (!c) html += empty("No finished scan yet", `The first scan runs ${S.state ? when(S.state.schedule.weekly_scan) : "at the next slot"}.`);
  else {
    const reg = c.regime?.label || c.regime?.sub_regime;
    if (c.kind === "weekly") html += `<p class="lead">${reg ? `Market regime: <b>${esc(title(reg))}</b>. ` : ""}${c.coverage?.scanned || 0} contracts checked, ${c.counts?.strong_trade || 0} strong, ${c.counts?.tactical_trade || 0} tactical, ${c.counts?.watch || 0} to watch.${c.equity_feed_ok === false ? ` <span class="warn-t">The Nasdaq feed was unavailable, so single stocks were not opened.</span>` : ""}</p>`;
    html += d.decisions.length ? `<div class="scroll"><table class="grid"><thead><tr><th>Contract</th><th>Signal</th><th class="num">Score</th><th class="num">Expected${helpBtn("r")}</th><th>Bot</th><th>Why</th></tr></thead><tbody>${d.decisions.map((x) => `<tr><th scope="row"><div class="sym"><b>${esc(x.display)}</b>${side(x.side)}</div></th><td>${x.tier ? esc(title(x.tier.replace("_trade", ""))) : "–"}</td><td class="num">${x.score != null ? Math.round(x.score) : "–"}</td><td class="num">${R(x.expected_r)}</td><td><b class="${ACTION[x.action]?.[0] || ""}">${ACTION[x.action]?.[1] || esc(x.action)}</b></td><td class="wrap">${esc(x.reason)}</td></tr>`).join("")}</tbody></table></div>` : empty("No tradeable signal in this scan", "Nothing passed the scanner's checks, so there was nothing to open.");
    if (d.watch.length) html += `<details class="more-rows"><summary>${d.watch.length} more contracts the scan looked at closely</summary><div class="scroll"><table class="grid"><tbody>${d.watch.map((x) => `<tr><th scope="row"><div class="sym"><b>${esc(x.display)}</b>${side(x.side)}</div></th><td class="num">${x.score != null ? Math.round(x.score) : x.move != null ? pct(x.move, 1, true) : "–"}</td><td class="wrap">${esc(x.reason)}</td></tr>`).join("")}</tbody></table></div></details>`;
  }
  html += `</article><article class="panel"><header><h2>What every signal went on to do${helpBtn("shadow")}</h2><span class="muted">${sh.all.n || 0} finished</span></header>${sh.all.n ? `<div class="tri">${breakdown("Signal", sh.by_tier)}${breakdown("Side", sh.by_side)}${breakdown("Setup", sh.by_strategy)}</div>` : empty("No signal has run its course yet", "Signals take up to five days to resolve. Results collect here from then on.")}</article>`;
  put(el, html);
}

// ---------- reviews ----------
const REVIEW = { deployed: ["ok", "Changes live"], no_change: ["idle", "No change"], rejected: ["warn", "Rejected by the safety gate"], rolled_back: ["bad", "Rolled back"], failed: ["bad", "Failed"], running: ["warn", "Running"] };
// Small, safe Markdown: everything is escaped first, then headings, lists, tables, bold and code are marked up.
function md(src) {
  const inline = (s) => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  const out = []; let list = null, table = null, para = [];
  const flush = () => { if (para.length) out.push(`<p>${inline(para.join(" "))}</p>`); if (list) out.push(`<${list.t}>${list.i.map((x) => `<li>${inline(x)}</li>`).join("")}</${list.t}>`); if (table) out.push(`<div class="scroll"><table class="kv">${table.map((r, i) => `<tr>${r.map((c) => (i ? `<td>${inline(c)}</td>` : `<th>${inline(c)}</th>`)).join("")}</tr>`).join("")}</table></div>`); para = []; list = table = null; };
  for (const l of String(src || "").split("\n")) {
    let m;
    if (!l.trim()) flush();
    else if ((m = l.match(/^(#{1,4})\s+(.*)/))) { flush(); out.push(`<h${Math.min(6, m[1].length + 2)}>${inline(m[2])}</h${Math.min(6, m[1].length + 2)}>`); }
    else if (/^\s*\|.*\|\s*$/.test(l)) { if (!table) { flush(); table = []; } if (!/^[\s|:-]+$/.test(l)) table.push(l.trim().slice(1, -1).split("|").map((c) => c.trim())); }
    else if ((m = l.match(/^\s*(?:[-*]|(\d+)\.)\s+(.*)/))) { const t = m[1] ? "ol" : "ul"; if (!list || list.t !== t) { flush(); list = { t, i: [] }; } list.i.push(m[2]); }
    else if (list && /^\s+/.test(l)) list.i[list.i.length - 1] += " " + l.trim();
    else para.push(l.trim());
  }
  flush();
  return out.join("");
}
// Plain names and units for the rules table. "%" keys are stored in percent, "f%" keys as fractions.
const RULE = {
  scan_hours_utc: ["Scan hour (UTC)"], entry_weekdays: ["Opens trades on"], tiers: ["Signals traded"], sides: ["Directions"], max_positions: ["Positions at once"],
  min_score: ["Minimum score"], hold_scale: ["Holding time multiplier"], extend_on_reconfirm: ["Hold longer when the scan confirms"], max_extensions: ["Times it can hold longer"],
  exit_on_flip: ["Close when the signal reverses"], max_group_side: ["Same side per sector"], max_correlation: ["Correlation between trades"], entry_offset_min: ["Minutes after 16:00 New York"],
  min_margin_pct: ["Equity always in use, at least", "f%"], target_margin_pct: ["Tops up to", "f%"], max_trade_margin_pct: ["Largest share for one trade", "f%"], rescan_min: ["Retry when short of trades", " min"], stopped_cooldown_h: ["Wait after a stop-loss", " h"],
  max_spread_pct: ["Spread at entry", "%"], max_slippage_pct: ["Slippage at entry", "%"], max_entry_drift_r: ["Price drift since the scan", "R"], margin_min_eur: ["Smallest margin per trade", " €"], margin_max_eur: ["Largest margin per trade", " €"],
  leverage_min: ["Lowest leverage", "x"], leverage_max: ["Highest leverage", "x"], max_margin_pct: ["Equity used as margin", "f%"], max_open_risk_pct: ["Equity at risk, all stops", "f%"],
  max_trade_risk_pct: ["Equity at risk per trade", "f%"], daily_loss_halt_pct: ["Pause after a 24-hour loss of", "f%"], drawdown_halt_pct: ["Halt at a drawdown of", "f%"],
};
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const unit = (k, v) => { const u = RULE[k]?.[1]; return u === "f%" ? `${+(v * 100).toFixed(1)}%` : `${v}${u || ""}`; };
const rule = (k, v) => (k === "entry_weekdays" ? v.map((d) => DAYS[d]).join(", ") || "never" : k === "tiers" ? v.map((t) => title(t.replace("_trade", ""))).join(", ") || "none" : typeof v === "number" ? unit(k, v) : val(v));
const val = (v) => (typeof v === "boolean" ? (v ? "yes" : "no") : Array.isArray(v) ? v.map((x) => title(String(x))).join(", ") || "none" : typeof v === "string" ? title(v) : v);
function renderReviews() {
  const el = $("#view-reviews"), d = S.reviews;
  if (!d) return put(el, `<p class="loading">Loading reviews…</p>`);
  const items = d.reviews.map((r, i) => {
    const [tone, label] = REVIEW[r.status] || ["idle", title(r.status)];
    const code = r.files.filter((f) => !f.startsWith("docs/"));
    return `<details class="review" ${i === 0 ? "open" : ""}><summary><i class="dot ${tone}"></i><span class="r-title">${esc(r.title)}</span><span class="muted">${label}</span><time>${when(r.started_at)}</time></summary><div class="prose">${r.gate.length ? `<div class="gate"><b>Why it did not go live</b><ul>${r.gate.map((g) => `<li>${esc(g)}</li>`).join("")}</ul></div>` : ""}${code.length ? `<p class="files">Changed: ${code.map((f) => `<code>${esc(f)}</code>`).join(" ")}</p>` : ""}${md(r.body)}</div></details>`;
  }).join("");
  const rules = Object.entries(d.strategy).map(([sec, kv]) => `<table class="kv"><caption>${esc(title(sec))}</caption><thead><tr><th></th><th class="num">Now</th><th class="num">Hard limits</th></tr></thead><tbody>${Object.entries(kv).map(([k, v]) => { const b = d.bounds[sec]?.[k]; return `<tr><th scope="row">${esc(RULE[k]?.[0] || title(k))}</th><td class="num">${esc(String(rule(k, v)))}</td><td class="num muted">${b ? `${unit(k, b[0])} to ${unit(k, b[1])}` : ""}</td></tr>`; }).join("")}</tbody></table>`).join("");
  put(el, `<article class="panel"><header><h2>Weekly reviews</h2><span class="muted">next ${when(d.next)}</span></header>${items || empty("No review yet", "Every Saturday Claude Code studies the week, adjusts the trading rules where the evidence supports it, and explains itself here.")}</article>
    <article class="panel"><header><h2>Current trading rules</h2><span class="muted">a review can never exceed the hard limits</span></header><div class="rules">${rules}</div></article>`);
}

// ---------- refresh + events ----------
const RENDER = { overview: renderOverview, trades: renderTrades, signals: renderSignals, reviews: renderReviews };
async function refreshState() {
  try { S.state = await api("/api/state"); failure = ""; } catch { fail("The dashboard cannot reach its server. If you use an SSH tunnel, check that it is still open."); return; }
  renderHeader();
  if (S.view === "overview") renderOverview();
}
async function refreshEquity() { try { S.equity = await api(`/api/equity?range=${S.range}`); drawEquity(); drawDays(); } catch { /* the status bar already reports it */ } }
async function refreshView() {
  try {
    if (S.view === "overview") await refreshEquity();
    if (S.view === "trades") S.trades = await api("/api/trades");
    if (S.view === "signals") S.signals = await api(`/api/signals${S.scanId ? `?scan_id=${S.scanId}` : ""}`);
    if (S.view === "reviews") S.reviews = await api("/api/reviews");
  } catch { return; }
  RENDER[S.view]();
}
function show() {
  const v = location.hash.slice(1);
  S.view = VIEWS.includes(v) ? v : "overview";
  for (const x of VIEWS) $(`#view-${x}`).hidden = x !== S.view;
  for (const a of $$(".view")) a.toggleAttribute("aria-current", a.hash === `#${S.view}`);
  RENDER[S.view]();
  scrollTo(0, 0);
  refreshView();
}
document.addEventListener("click", async (e) => {
  const chip = e.target.closest("[data-chips] button"), row = e.target.closest("[data-trade]");
  if (chip) {
    const g = chip.parentElement;
    for (const b of g.children) b.setAttribute("aria-pressed", String(b === chip));
    S[g.dataset.chips] = chip.dataset.v;
    if (g.dataset.chips === "range") refreshEquity(); else RENDER[S.view]();
  } else if (row) {
    const id = +row.dataset.trade;
    if (S.open.has(id)) S.open.delete(id); else S.open.add(id);
    renderTrades();
    if (S.open.has(id) && !S.detail[id]) { S.detail[id] = await api(`/api/trades/${id}`).catch(() => null); renderTrades(); }
    $(`[data-trade="${id}"] .more`)?.focus({ preventScroll: true });
  }
});
document.addEventListener("change", (e) => { if (e.target.id === "scanPick") { S.scanId = +e.target.value; refreshView(); } });
$("#pauseBtn").addEventListener("click", () => control(["paused", "halted"].includes(S.state?.status) ? "resume" : "pause"));
$("#closeAllBtn").addEventListener("click", () => {
  const p = S.state.positions, net = p.reduce((a, x) => a + x.upnl_eur, 0);
  $("#confirmText").textContent = `This sells ${p.length} position${p.length > 1 ? "s" : ""} at market now (${signedEur(net)} unrealized) and pauses the bot until you press Resume.`;
  $("#confirm").showModal();
});
$("#confirm").addEventListener("close", (e) => { if (e.target.returnValue === "yes") control("close_all"); e.target.returnValue = ""; });
addEventListener("hashchange", show);
let rz; addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(() => { drawEquity(); drawDays(); if (S.view === "trades" && S.trades?.trades.length) rBars($("#rChart"), [...S.trades.trades].reverse()); }, 120); });

initHelpSystem();
refreshState().then(show);
setInterval(() => { if (!document.hidden) refreshState(); }, 5000);
setInterval(() => { if (!document.hidden) refreshView(); }, 60000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshState().then(refreshView); });
