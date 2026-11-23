// Remora UI: the Sunday trades page plus the Crash dips view. Vanilla ES module, no build step.
import { initCrash, onCrashSettingsUpdated, onCrashViewShown } from "/static/crash.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const state = { settings: null, weekend: null, wkTimer: null };

// ---------- formatting ----------
function fmtPx(x) {
  if (x == null || isNaN(x)) return "–";
  const a = Math.abs(x);
  const d = a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 5 : 8;
  return Number(x).toLocaleString("en-US", { minimumFractionDigits: Math.min(d, 2), maximumFractionDigits: d });
}
const fmtPct = (x, d = 1, sign = false) => (x == null || isNaN(x) ? "–" : `${sign && x > 0 ? "+" : ""}${Number(x).toFixed(d)}%`);
const fmtEur = (x, d = 2) => (x == null || isNaN(x) ? "–" : `${x < 0 ? "−" : ""}${Math.abs(x).toFixed(d)} €`);
const cls = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");
const fmtSignedEur = (x) => (x == null || isNaN(x) ? "–" : `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(2)} €`);

// ---------- API ----------
async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

// ---------- settings ----------
// Only what the Sunday sizing uses (weekend.build_plan -> risk.plan and the book's margin budget).
const SETTINGS_FORM = [
  ["Money", [
    ["capital_eur", "Capital (€)", "number"], ["margin_min_eur", "Min margin per trade (€)", "number"], ["margin_max_eur", "Max margin per trade (€)", "number"],
    ["leverage_min", "Min leverage", "number"], ["leverage_max", "Max leverage", "number"],
    ["max_positions", "Max open positions", "number", "Used by the perpetuals crash book"],
    ["risk_profile", "Risk profile", ["conservative", "balanced", "growth"], "growth = ¼ Kelly, ≤3% of capital lost per stop"],
    ["max_portfolio_margin_pct", "Max share of capital as margin", "number"],
  ]],
  ["Spot xStocks (Crash Dips)", [
    ["spot_capital_eur", "Spot capital (€)", "number", "Zero-leverage Kraken xStocks dip budget"],
    ["spot_fee_pct", "Kraken Spot fee", "number", "0.0026 = 0.26% taker / 0.0016 maker"],
    ["crash_scan_scope", "Default crash scope", ["core", "all"], "core = ~85 major liquid stocks/ETFs; all = all 178 Spot xStocks"],
  ]],
  ["Kraken", [
    ["region", "Platform", ["eu", "intl"], "eu = Kraken EU (MiFID) contracts and 10x retail cap"],
    ["taker_fee", "Taker fee", "number"],
  ]],
];

function renderSettings() {
  const s = state.settings || {};
  $("#settingsForm").innerHTML = SETTINGS_FORM.map(([legend, fields]) => `<fieldset><legend>${legend}</legend>${fields.map(([key, label, type, hint]) => {
    const input = Array.isArray(type)
      ? `<select name="${key}">${type.map((o) => `<option ${s[key] === o ? "selected" : ""}>${o}</option>`).join("")}</select>`
      : `<input type="${type}" name="${key}" value="${esc(s[key])}" step="any"/>`;
    return `<label><span>${label}${hint ? `<small>${esc(hint)}</small>` : ""}</span>${input}</label>`;
  }).join("")}</fieldset>`).join("") + `<button class="save" type="submit">Save settings</button>`;
}

function openDrawer(on) {
  $("#drawer").classList.toggle("open", on);
  $("#drawer").setAttribute("aria-hidden", String(!on));
  $("#scrim").hidden = !on;
  if (on) renderSettings();
}

// ---------- Sunday trades (weekend reversal) ----------
const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone;
const fmtWhen = (ts, withDay = true) => new Date(ts * 1000).toLocaleString([], { ...(withDay ? { weekday: "short", day: "numeric", month: "short" } : {}), hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
function fmtIn(sec) {
  if (sec <= 0) return "now";
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m`;
}

const WK_STATUS = {
  weekday: ["Not this week yet", "Starts at Friday's close."],
  waiting: ["Weekend under way", "Nothing to open until Sunday's window."],
  open: ["Window open", "Open the positions below, ideally {best}–{close}."],
  hold: ["Hold until Monday", "Close everything at {exit}."],
  holiday: ["No trade this weekend", "US market holiday next to this weekend."],
};

async function renderWeekend(force = false) {
  const el = $("#weekendView");
  if (!state.weekend || force) {
    if (!state.weekend) el.innerHTML = `<p class="muted" style="padding:16px">Loading…</p>`;
    const res = await api("/api/weekend");
    state.weekend = res;
    if (!res.latest || res.latest.schedule.fri_close !== res.schedule.fri_close || force) {
      state.weekend.latest = await api("/api/weekend/scan", { method: "POST" });
    }
  }
  const L = state.weekend.latest, S = L.schedule;
  const now = Date.now() / 1000;
  const st = S.status;
  const [title, sub] = WK_STATUS[st];
  const subTxt = sub.replace("{best}", fmtTime(S.best_from)).replace("{close}", fmtTime(S.window_close)).replace("{exit}", fmtWhen(S.exit));
  const next = st === "weekday" || st === "waiting" ? ["window opens", S.window_open] : st === "open" ? ["window closes", S.window_close] : st === "hold" ? ["close everything", S.exit] : null;
  const steps = [
    ["Wall Street closes", S.fri_close, "Friday's closing price is the reference.", now >= S.fri_close],
    ["Window opens", S.window_open, "Run a check; trades appear here.", now >= S.window_open],
    ["Best time to open", S.best_from, `Open the positions between ${fmtTime(S.best_from)} and ${fmtTime(S.window_close)}. Later entries did best in the backtest.`, now >= S.best_from, true],
    ["Window closes", S.window_close, `US futures reopen at ${fmtTime(S.futures_open)} and start repricing. Do not open after this.`, now >= S.window_close],
    ["Close everything", S.exit, `One hour after Wall Street opens (${fmtTime(S.market_open)}). Close at market, whatever the P&L.`, now >= S.exit, true],
  ];
  const book = L.rows.filter((r) => r.in_book);
  const others = L.rows.filter((r) => !r.in_book);
  const preview = !L.actionable;
  const sameSide = book.length >= 3 && book.filter((r) => r.signal === book[0].signal).length / book.length >= 0.75;
  el.innerHTML = `
    <section class="wk-hero ${st}">
      <div class="wk-lead">
        <div class="wk-kicker">Weekend reversal · stock and index perps</div>
        <h1>${esc(title)}</h1>
        <p>${esc(subTxt)}</p>
      </div>
      <div class="wk-clock">
        ${next ? `<div class="k">${esc(next[0])} in</div><div class="v" data-countdown="${next[1]}">${fmtIn(next[1] - now)}</div><div class="s">${fmtWhen(next[1])}</div>` : ""}
        <div class="s tz">${esc(TZ)}</div>
      </div>
    </section>

    <section class="wk-steps">
      ${steps.map(([name, ts, note, done, key]) => `<div class="wk-step ${done ? "done" : ""} ${key ? "key" : ""}">
        <div class="when">${fmtWhen(ts)}</div><div class="name">${esc(name)}</div><div class="note">${esc(note)}</div></div>`).join("")}
    </section>

    <section class="wk-book">
      <div class="wk-book-head">
        <div>
          <h2>${preview ? "Preview: what would be opened" : "Positions to open now"}</h2>
          <div class="sub">${book.length ? `${book.length} position${book.length > 1 ? "s" : ""} · margin ${fmtEur(L.book.margin_eur, 0)} · all stops hit ${fmtEur(L.book.max_loss_eur)} · expected ${fmtSignedEur(L.book.ev_eur)}` : "Nothing moved more than 1% since Friday."}
            · checked ${fmtWhen(L.scanned_at)}</div>
          ${book.length ? `<div class="wk-howto">Open at market · set the stop-loss · close all ${fmtWhen(S.exit)}</div>` : ""}
        </div>
        <button class="scan" id="wkCheck">Check weekend moves</button>
      </div>
      <div class="wk-note warn-t" id="wkError" aria-live="polite"></div>
      ${preview && book.length ? `<div class="wk-note">Preview only. Re-check after ${fmtWhen(S.window_open)}.</div>` : ""}
      ${sameSide ? `<div class="wk-note warn-t">${book.filter((r) => r.signal === book[0].signal).length} of ${book.length} are ${book[0].signal}s on stocks that moved together: expect them to win or lose together.</div>` : ""}
      <div class="wk-tickets">
        ${book.map((r) => wkTicket(r, S, preview)).join("")}
      </div>
    </section>

    <section class="wk-rest">
      <h2>All stock and index perps</h2>
      <table class="kv">
        <tr><th>Contract</th><th class="num">Friday close</th><th class="num">Now</th><th class="num">Move</th><th>Status</th></tr>
        ${L.rows.map((r) => `<tr class="${r.in_book ? "" : "dim"}"><td><b>${esc(r.display)}</b> <span class="muted">${esc(r.name || "")}</span></td>
          <td class="num">${r.fri_close ? fmtPx(r.fri_close) : "–"}</td><td class="num">${fmtPx(r.price)}</td>
          <td class="num ${r.move == null ? "" : r.move > 0 ? "up" : "down"}">${r.move == null ? "–" : fmtPct(r.move * 100, 2, true)}</td>
          <td>${r.in_book ? `<span class="side ${r.signal}">${r.signal.toUpperCase()}</span>` : `<span class="muted">${esc(r.reason || "")}</span>`}</td></tr>`).join("")}
      </table>
    </section>

    <section class="wk-two wk-one">
      <div>
        <h2>How it works</h2>
        <ul class="wk-rules">
          <li>Stock perps drift on thin crypto trading over the weekend, then snap back when Wall Street reopens.</li>
          <li>Moved more than 1% since Friday: fade it. Stop at 3× the move, no target, close 1h after Monday's open.</li>
          <li>Backtest: ${L.evidence.trades} trades, <b>+${L.evidence.net_per_trade_pct}%</b> per trade after costs, ${(L.evidence.green_rate * 100).toFixed(0)}% green, worst ${L.evidence.worst_pct}%.</li>
          <li class="warn-t">Mostly from Aug–Nov 2026; earlier months were break-even. Start small.</li>
        </ul>
      </div>
    </section>`;
  $("#wkCheck").addEventListener("click", async (e) => {
    e.target.classList.add("running");
    e.target.textContent = "Checking…";
    await renderWeekend(true).catch((err) => {
      e.target.classList.remove("running");
      e.target.textContent = "Check weekend moves";
      $("#wkError").textContent = `Check failed: ${err.message}`;
    });
  });
  clearInterval(state.wkTimer);
  state.wkTimer = setInterval(() => {
    const t = Date.now() / 1000;
    $$("[data-countdown]").forEach((n) => { n.textContent = fmtIn(Number(n.dataset.countdown) - t); });
    const cur = state.weekend?.latest?.schedule;
    if (cur && ["window_open", "window_close", "exit"].some((k) => cur[k] <= t && cur[k] > t - 30)) renderWeekend(true);
  }, 15000);
}

function wkTicket(r, S, preview) {
  const p = r.plan;
  const sg = r.signal === "short" ? -1 : 1;
  const back = p.notional_eur * Math.abs(r.move) - p.notional_eur * p.cost_pct / 100;
  return `<div class="wk-ticket ${r.signal}">
    <div class="wk-t-head">
      <div><b>${esc(r.display)}</b> <span class="muted">${esc(r.name || "")}</span></div>
      <span class="side ${r.signal}">${r.signal.toUpperCase()}</span>
    </div>
    <div class="wk-mkt">
      <div><div class="k">Since Friday</div><div class="v ${r.move > 0 ? "up" : "down"}">${fmtPct(r.move * 100, 2, true)}</div></div>
      <div><div class="k">Fri close</div><div class="v">${fmtPx(r.fri_close)}</div></div>
      <div><div class="k">Now</div><div class="v">${fmtPx(r.price)}</div></div>
    </div>
    <div class="wk-pos">
      <div class="wk-pos-h">Recommended position</div>
      <div class="terms wk-terms">
        <div><div class="k">Side · size</div><div class="v"><span class="${r.signal === "short" ? "down" : "up"}">${r.signal.toUpperCase()}</span> ${p.qty}</div></div>
        <div><div class="k">Margin</div><div class="v">${fmtEur(p.margin_eur)}</div></div>
        <div><div class="k">Leverage</div><div class="v">${p.leverage}x</div></div>
        <div><div class="k">Stop-loss</div><div class="v down">${fmtPx(p.stop)} <span class="muted wk-sub">${sg > 0 ? "−" : "+"}${p.stop_pct.toFixed(1)}%</span></div></div>
        <div><div class="k">Liquidation</div><div class="v muted">${fmtPx(p.liquidation)}</div></div>
        <div><div class="k">Position value</div><div class="v">${fmtEur(p.notional_eur, 0)}</div></div>
        <div><div class="k">Loss at stop</div><div class="v down">${fmtEur(p.max_loss_eur)}</div></div>
        <div><div class="k">Expected</div><div class="v ${cls(p.ev_eur)}">${fmtSignedEur(p.ev_eur)}</div></div>
        <div><div class="k" title="Profit if price returns to Friday's close">If it reverts</div><div class="v up">${fmtSignedEur(back)}</div></div>
      </div>
    </div>
  </div>`;
}

// ---------- wiring ----------
function bind() {
  $("#settingsBtn").addEventListener("click", () => openDrawer(true));
  $("#closeDrawer").addEventListener("click", () => openDrawer(false));
  $("#scrim").addEventListener("click", () => openDrawer(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") openDrawer(false); });
  $("#settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const patch = {};
    for (const [, fields] of SETTINGS_FORM) for (const [key] of fields) patch[key] = fd.get(key);
    state.settings = await api("/api/settings", { method: "POST", body: JSON.stringify(patch) });
    openDrawer(false);
    onCrashSettingsUpdated(state.settings);
    await renderWeekend(true);  // re-size the positions with the new settings
  });
  $$(".view").forEach((b) => b.addEventListener("click", () => {
    $$(".view").forEach((x) => x.classList.toggle("on", x === b));
    const v = b.dataset.view;
    $("#weekendView").hidden = v !== "weekend";
    $("#crashView").hidden = v !== "crash";
    if (v === "crash") onCrashViewShown();
  }));
}

bind();
state.settings = await api("/api/settings");
await renderWeekend();
initCrash();
