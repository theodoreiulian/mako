// Remora Interactive Trade & Risk Workbench Modal + 1-Click Execution Helpers.
import { icon } from "/static/icons.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function fmtPx(x) {
  if (x == null || isNaN(x)) return "–";
  const a = Math.abs(x);
  const d = a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 5 : 8;
  return "$" + Number(x).toLocaleString("en-US", { minimumFractionDigits: Math.min(d, 2), maximumFractionDigits: d });
}
const fmtEur = (x, d = 2) =>
  x == null || isNaN(x) ? "–" : `${x < 0 ? "−" : ""}${Math.abs(x).toFixed(d)} €`;
const fmtSignedEur = (x, d = 2) =>
  x == null || isNaN(x) ? "–" : `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(d)} €`;
const fmtSignedUsd = (x, d = 2) =>
  x == null || isNaN(x) ? "–" : `${x > 0 ? "+" : x < 0 ? "−" : ""}$${Math.abs(x).toFixed(d)}`;
const fmtPct = (x, d = 2, sign = false) =>
  x == null || isNaN(x) ? "–" : `${sign && x > 0 ? "+" : ""}${Number(x).toFixed(d)}%`;
const fmtQty = (x) => {
  if (x == null || isNaN(x)) return "–";
  const a = Math.abs(x);
  const d = a >= 1000 ? 1 : a >= 10 ? 2 : a >= 1 ? 4 : 6;
  return Number(x).toLocaleString("en-US", { maximumFractionDigits: d });
};
function snapTick(val, tick) {
  if (!val || isNaN(val)) return 0;
  if (!tick || tick <= 0) return Number(val.toFixed(6));
  const dec = Math.max(0, Math.min(8, Math.ceil(-Math.log10(tick)) + 1));
  return Number((Math.round(val / tick) * tick).toFixed(dec));
}
function niceStep(raw) {
  const p = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 1e-8))));
  const f = raw / p;
  return (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * p;
}

async function apiJson(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const js = await r.json().catch(() => ({}));
  if (!r.ok) {
    const err = new Error(js.detail || r.statusText || "Request failed");
    err.permissionError = Boolean(js.permission_error);
    throw err;
  }
  return js;
}

// ---------- Toast Feedback ----------
export function showToast(msg, kind = "info", detail = "") {
  const stack = $("#remoraToasts");
  if (!stack) return;
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.innerHTML = `<div class="toast-msg">${esc(msg)}</div>${detail ? `<div class="toast-sub">${esc(detail)}</div>` : ""}`;
  stack.appendChild(el);
  setTimeout(() => {
    el.classList.add("fade");
    setTimeout(() => el.remove(), 300);
  }, kind === "err" ? 7000 : 4200);
  return el;
}

export async function quickExecute(endpoint, body, { label = "Executing order", onSuccess = null } = {}) {
  showToast(`${label}…`, "info");
  try {
    const res = await apiJson(endpoint, { method: "POST", body: JSON.stringify(body || {}) });
    const modeLbl = res.dry_run ? "Dry-Run simulated" : "Placed on Kraken";
    showToast(`${label} · ${modeLbl}`, "ok");
    if (onSuccess) await onSuccess(res);
    return res;
  } catch (err) {
    const sub = err.permissionError
      ? "Kraken key is read-only: enable 'Create & Modify Orders' (Spot) or 'General API = Full Access' (Futures) — keep Withdrawals OFF — or turn on Dry-Run mode in Settings."
      : "";
    showToast(`${label} failed: ${err.message}`, "err", sub);
    throw err;
  }
}

// ---------- Interactive Pan / Zoom / Drag Canvas Chart ----------
class InteractivePriceChart {
  constructor(canvas, hudEl, { tickSize = 0.01, onLevelDrag = null } = {}) {
    this.canvas = canvas;
    this.hudEl = hudEl;
    this.tickSize = tickSize;
    this.onLevelDrag = onLevelDrag;
    this.candles = [];
    this.levels = []; // { key, price, color, label, dashed, draggable }
    this.refs = [];   // { price, label, color } (e.g., S1/R1)
    this.startIdx = 0;
    this.endIdx = 0;
    this.hoverIdx = -1;
    this.hoverX = -1;
    this.hoverY = -1;
    this.draggingChart = false;
    this.dragStartX = 0;
    this.dragStartIdx = 0;
    this.dragViewCount = 0;
    this.draggingLevelKey = null;
    this.hoverLevelKey = null;
    this.pad = { l: 10, r: 92, t: 14, b: 26 };
    this._raf = 0;
    this._lastBounds = null;
    this._bindEvents();
  }

  setData(candles, { resetView = true } = {}) {
    this.candles = candles || [];
    if (resetView || this.endIdx === 0 || this.endIdx > this.candles.length) {
      const n = this.candles.length;
      this.endIdx = n;
      this.startIdx = Math.max(0, n - Math.min(120, n));
    }
    this.draw();
  }

  setLevels(levels = [], refs = []) {
    this.levels = levels.filter((l) => l && l.price > 0);
    this.refs = refs.filter((r) => r && r.price > 0);
    this.draw();
  }

  zoom(factor, anchorFrac = 0.7) {
    const n = this.candles.length;
    if (n < 15) return;
    const cur = this.endIdx - this.startIdx;
    const next = Math.max(18, Math.min(n, Math.round(cur * factor)));
    const anchor = this.startIdx + cur * anchorFrac;
    let s = Math.round(anchor - next * anchorFrac);
    s = Math.max(0, Math.min(n - next, s));
    this.startIdx = s;
    this.endIdx = s + next;
    this.draw();
  }

  resetZoom() {
    const n = this.candles.length;
    this.endIdx = n;
    this.startIdx = Math.max(0, n - Math.min(120, n));
    this.draw();
  }

  _bindEvents() {
    const c = this.canvas;
    const getPos = (e) => {
      const rect = c.getBoundingClientRect();
      return { x: e.clientX - rect.left, y: e.clientY - rect.top, w: rect.width, h: rect.height };
    };

    c.addEventListener("wheel", (e) => {
      if (!this.candles.length) return;
      e.preventDefault();
      const { x, w } = getPos(e);
      const plotW = Math.max(40, w - this.pad.l - this.pad.r);
      const frac = Math.max(0, Math.min(1, (x - this.pad.l) / plotW));
      this.zoom(e.deltaY > 0 ? 1.15 : 0.87, frac);
    }, { passive: false });

    c.addEventListener("mousedown", (e) => {
      const { x, y } = getPos(e);
      const hit = this._hitLevel(x, y);
      if (hit) {
        this.draggingLevelKey = hit.key;
        c.style.cursor = "ns-resize";
        return;
      }
      this.draggingChart = true;
      this.dragStartX = x;
      this.dragStartIdx = this.startIdx;
      this.dragViewCount = this.endIdx - this.startIdx;
      c.style.cursor = "grabbing";
    });

    window.addEventListener("mousemove", this._onWinMove = (e) => {
      if (!this.canvas.isConnected) return;
      const { x, y, w } = getPos(e);
      if (this.draggingLevelKey && this._lastBounds) {
        const px = this._yToPrice(y);
        if (px > 0) {
          const snapped = snapTick(px, this.tickSize);
          const lv = this.levels.find((l) => l.key === this.draggingLevelKey);
          if (lv) lv.price = snapped;
          this.onLevelDrag?.(this.draggingLevelKey, snapped);
          this.draw();
        }
        return;
      }
      if (this.draggingChart) {
        const plotW = Math.max(40, w - this.pad.l - this.pad.r);
        const barPx = plotW / Math.max(1, this.dragViewCount);
        const shift = Math.round((this.dragStartX - x) / Math.max(2, barPx));
        let s = Math.max(0, Math.min(this.candles.length - this.dragViewCount, this.dragStartIdx + shift));
        this.startIdx = s;
        this.endIdx = s + this.dragViewCount;
        this.draw();
        return;
      }
      const rect = c.getBoundingClientRect();
      if (e.clientX >= rect.left && e.clientX <= rect.right && e.clientY >= rect.top && e.clientY <= rect.bottom) {
        this.hoverX = x;
        this.hoverY = y;
        const hit = this._hitLevel(x, y);
        this.hoverLevelKey = hit ? hit.key : null;
        c.style.cursor = hit ? "ns-resize" : "grab";
        this.draw();
      }
    });

    window.addEventListener("mouseup", this._onWinUp = () => {
      if (this.draggingLevelKey || this.draggingChart) {
        this.draggingLevelKey = null;
        this.draggingChart = false;
        if (this.canvas.isConnected) this.canvas.style.cursor = this.hoverLevelKey ? "ns-resize" : "grab";
      }
    });

    c.addEventListener("mouseleave", () => {
      if (!this.draggingLevelKey && !this.draggingChart) {
        this.hoverX = -1;
        this.hoverY = -1;
        this.hoverIdx = -1;
        this.draw();
      }
    });
  }

  destroy() {
    window.removeEventListener("mousemove", this._onWinMove);
    window.removeEventListener("mouseup", this._onWinUp);
  }

  _hitLevel(x, y) {
    if (!this._lastBounds) return null;
    for (const lv of this.levels) {
      if (!lv.draggable) continue;
      const ly = this._priceToY(lv.price);
      if (Math.abs(y - ly) <= 8) return lv;
    }
    return null;
  }

  _priceToY(v) {
    const { lo, hi, t, plotH } = this._lastBounds;
    return t + (1 - (v - lo) / Math.max(1e-9, hi - lo)) * plotH;
  }

  _yToPrice(y) {
    const { lo, hi, t, plotH } = this._lastBounds;
    return lo + (1 - (y - t) / Math.max(1, plotH)) * (hi - lo);
  }

  draw() {
    cancelAnimationFrame(this._raf);
    this._raf = requestAnimationFrame(() => this._render());
  }

  _render() {
    const c = this.canvas;
    if (!c || !c.isConnected) return;
    const dpr = Math.min(2.5, window.devicePixelRatio || 1);
    const W = Math.max(320, c.clientWidth || 680);
    const H = Math.max(220, c.clientHeight || 340);
    if (c.width !== Math.round(W * dpr) || c.height !== Math.round(H * dpr)) {
      c.width = Math.round(W * dpr);
      c.height = Math.round(H * dpr);
    }
    const ctx = c.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const css = getComputedStyle(document.documentElement);
    const gv = (k) => css.getPropertyValue(k).trim();
    const bg = gv("--bg") || "#1b1c1f";
    const up = gv("--up") || "#4ade80";
    const down = gv("--down") || "#f87171";
    const faint = gv("--faint") || "#71717a";
    const mute = gv("--mute") || "#a1a1aa";
    const lineSoft = gv("--line-soft") || "#27272a";
    const textCol = gv("--text") || "#f4f4f5";

    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, W, H);

    const view = this.candles.slice(this.startIdx, this.endIdx);
    if (!view.length) {
      ctx.fillStyle = faint;
      ctx.font = "12px IBM Plex Sans, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("No candle history available for this symbol/timeframe", W / 2, H / 2);
      return;
    }

    const { l, r, t, b } = this.pad;
    const plotW = W - l - r;
    const plotH = H - t - b;

    let lo = Math.min(...view.map((d) => d[3]));
    let hi = Math.max(...view.map((d) => d[2]));
    for (const lv of this.levels) {
      if (lv.price > 0) {
        lo = Math.min(lo, lv.price);
        hi = Math.max(hi, lv.price);
      }
    }
    const span = hi - lo || hi * 0.02;
    lo -= span * 0.06;
    hi += span * 0.06;
    this._lastBounds = { lo, hi, l, r, t, b, plotW, plotH };

    const yOf = (v) => this._priceToY(v);
    const cw = plotW / view.length;

    // Gridlines + Y-axis labels
    const step = niceStep((hi - lo) / 6);
    ctx.font = "10.5px IBM Plex Mono, monospace";
    ctx.textAlign = "left";
    for (let px = Math.ceil(lo / step) * step; px <= hi; px += step) {
      const yy = Math.round(yOf(px)) + 0.5;
      ctx.strokeStyle = lineSoft;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(l, yy);
      ctx.lineTo(l + plotW, yy);
      ctx.stroke();
      ctx.fillStyle = faint;
      ctx.fillText(fmtPx(px).replace("$", ""), l + plotW + 6, yy + 3.5);
    }

    // X-axis date labels
    const every = Math.max(1, Math.round(view.length / 6));
    ctx.textAlign = "center";
    for (let i = every; i < view.length; i += every) {
      const dt = new Date(view[i][0] * 1000);
      const lbl = dt.toLocaleDateString([], { month: "short", day: "numeric" });
      ctx.fillStyle = faint;
      ctx.fillText(lbl, l + i * cw + cw / 2, H - 7);
    }

    // Volume bars (subtle bottom 16% of plot)
    const maxV = Math.max(1, ...view.map((d) => d[5] || 0));
    view.forEach((d, i) => {
      const vh = ((d[5] || 0) / maxV) * (plotH * 0.16);
      const x = l + i * cw + cw * 0.18;
      ctx.fillStyle = d[4] >= d[1] ? "rgba(74, 222, 128, 0.14)" : "rgba(248, 113, 113, 0.14)";
      ctx.fillRect(x, t + plotH - vh, Math.max(1, cw * 0.64), vh);
    });

    // Candlesticks
    view.forEach((d, i) => {
      const [, o, hh, ll, cl] = d;
      const x = l + i * cw + cw / 2;
      const col = cl >= o ? up : down;
      ctx.strokeStyle = col;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, yOf(hh));
      ctx.lineTo(x, yOf(ll));
      ctx.stroke();
      const top = yOf(Math.max(o, cl));
      const bh = Math.max(1.2, Math.abs(yOf(o) - yOf(cl)));
      ctx.fillStyle = col;
      ctx.fillRect(x - cw * 0.34, top, Math.max(1.2, cw * 0.68), bh);
    });

    // SMAs (20, 50, 200)
    for (const [idx, col] of [[6, "#6ea8fe"], [7, "#f0b429"], [8, "#c084fc"]]) {
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.15;
      ctx.beginPath();
      let started = false;
      view.forEach((d, i) => {
        const val = d[idx];
        if (val != null && val >= lo && val <= hi) {
          const xx = l + i * cw + cw / 2;
          const yy = yOf(val);
          if (!started) { ctx.moveTo(xx, yy); started = true; }
          else ctx.lineTo(xx, yy);
        }
      });
      if (started) ctx.stroke();
    }

    // Dotted S/R reference levels
    ctx.save();
    ctx.font = "10px IBM Plex Sans, sans-serif";
    ctx.textAlign = "left";
    for (const ref of this.refs) {
      if (ref.price < lo || ref.price > hi) continue;
      const yy = Math.round(yOf(ref.price)) + 0.5;
      ctx.strokeStyle = ref.color || "rgba(161,161,170,0.35)";
      ctx.setLineDash([2, 4]);
      ctx.beginPath();
      ctx.moveTo(l, yy);
      ctx.lineTo(l + plotW, yy);
      ctx.stroke();
      ctx.fillStyle = mute;
      ctx.fillText(ref.label, l + 4, yy - 3);
    }
    ctx.restore();

    // Horizontal Trading Lines & Draggable Right-Axis Tags
    const tags = this.levels
      .map((lv) => ({ lv, ty: yOf(lv.price) }))
      .sort((a, b) => a.ty - b.ty);
    for (let i = 1; i < tags.length; i++) {
      if (tags[i].ty - tags[i - 1].ty < 17) tags[i].ty = tags[i - 1].ty + 17;
    }

    for (const { lv, ty } of tags) {
      const yy = Math.round(yOf(lv.price)) + 0.5;
      const active = this.hoverLevelKey === lv.key || this.draggingLevelKey === lv.key;
      ctx.save();
      ctx.strokeStyle = lv.color;
      ctx.lineWidth = active ? 2 : 1.3;
      if (lv.dashed) ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(l, yy);
      ctx.lineTo(l + plotW, yy);
      ctx.stroke();
      ctx.restore();

      // Right-axis tag pill
      const tagH = 16;
      const tagY = Math.max(t, Math.min(t + plotH - tagH, ty - tagH / 2));
      ctx.fillStyle = lv.color;
      ctx.beginPath();
      ctx.roundRect(l + plotW + 2, tagY, r - 4, tagH, 3);
      ctx.fill();
      ctx.fillStyle = "#111";
      ctx.font = "600 10px IBM Plex Mono, monospace";
      ctx.textAlign = "left";
      const txt = `${lv.label} ${fmtPx(lv.price).replace("$", "")}`;
      ctx.fillText(txt.slice(0, lv.draggable ? 13 : 15), l + plotW + 5, tagY + 11.5);
      if (lv.draggable) {
        const gx = l + plotW + r - 7;
        ctx.beginPath();
        ctx.moveTo(gx, tagY + 3.5);
        ctx.lineTo(gx - 2.5, tagY + 6.5);
        ctx.lineTo(gx + 2.5, tagY + 6.5);
        ctx.closePath();
        ctx.moveTo(gx, tagY + 12.5);
        ctx.lineTo(gx - 2.5, tagY + 9.5);
        ctx.lineTo(gx + 2.5, tagY + 9.5);
        ctx.closePath();
        ctx.fill();
      }
    }

    // Crosshair + OHLCV HUD
    if (this.hoverX >= l && this.hoverX <= l + plotW && this.hoverY >= t && this.hoverY <= t + plotH) {
      const idx = Math.max(0, Math.min(view.length - 1, Math.floor((this.hoverX - l) / cw)));
      const bar = view[idx];
      const cx = l + idx * cw + cw / 2;
      ctx.save();
      ctx.strokeStyle = "rgba(255,255,255,0.2)";
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(cx, t);
      ctx.lineTo(cx, t + plotH);
      ctx.moveTo(l, this.hoverY);
      ctx.lineTo(l + plotW, this.hoverY);
      ctx.stroke();
      ctx.restore();

      const hPx = this._yToPrice(this.hoverY);
      ctx.fillStyle = "#3f3f46";
      ctx.fillRect(l + plotW + 2, this.hoverY - 8, r - 4, 16);
      ctx.fillStyle = textCol;
      ctx.font = "10px IBM Plex Mono, monospace";
      ctx.textAlign = "left";
      ctx.fillText(fmtPx(hPx).replace("$", ""), l + plotW + 5, this.hoverY + 3.5);

      if (this.hudEl && bar) {
        const dtStr = new Date(bar[0] * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
        this.hudEl.innerHTML = `<span>${dtStr}</span> · O <b>${fmtPx(bar[1])}</b> H <b>${fmtPx(bar[2])}</b> L <b>${fmtPx(bar[3])}</b> C <b class="${bar[4] >= bar[1] ? "up" : "down"}">${fmtPx(bar[4])}</b> · Vol ${fmtQty(bar[5])}`;
      }
    }
  }
}

// ---------- Impact Calculator (Client-Side 60fps Mirror) ----------
function calcSideImpact({ price, refEntry, markPrice, qty, side, isInverse, marginUsedUsd, accountEqUsd, eurusd, feeRate, kind }) {
  if (!price || price <= 0 || !qty || qty <= 0) return null;
  const sgn = side === "short" ? -1 : 1;
  const entry = refEntry > 0 ? refEntry : markPrice;
  let rawEntry = 0, rawMark = 0, exitNotional = 0;
  if (isInverse) {
    rawEntry = entry > 0 ? qty * (1 / entry - 1 / price) * price * sgn : 0;
    rawMark = markPrice > 0 ? qty * (1 / markPrice - 1 / price) * price * sgn : 0;
    exitNotional = qty;
  } else {
    rawEntry = (price - entry) * qty * sgn;
    rawMark = markPrice > 0 ? (price - markPrice) * qty * sgn : 0;
    exitNotional = price * qty;
  }
  const feeUsd = exitNotional * Math.max(0, feeRate || 0);
  const netEntryUsd = rawEntry - feeUsd;
  const netMarkUsd = rawMark - feeUsd;
  const denom = marginUsedUsd > 0 ? marginUsedUsd : isInverse ? qty : Math.max(1e-9, entry * qty);
  const acctDenom = accountEqUsd > 0 ? accountEqUsd : denom;
  return {
    price,
    distMarkPct: markPrice > 0 ? ((price / markPrice - 1) * 100 * sgn) : 0,
    distEntryPct: entry > 0 ? ((price / entry - 1) * 100 * sgn) : 0,
    pnlEntryUsd: netEntryUsd,
    pnlEntryEur: netEntryUsd / eurusd,
    pnlMarkUsd: netMarkUsd,
    pnlMarkEur: netMarkUsd / eurusd,
    roePct: (netEntryUsd / denom) * 100,
    acctPct: (netEntryUsd / acctDenom) * 100,
    isLockedProfit: kind === "sl" && netEntryUsd > 0,
  };
}

// ---------- Main Modal Controller ----------
let activeChart = null;
let activeEscHandler = null;

export function closeTradeModal() {
  if (activeChart) {
    activeChart.destroy();
    activeChart = null;
  }
  if (activeEscHandler) {
    document.removeEventListener("keydown", activeEscHandler);
    activeEscHandler = null;
  }
  const host = $("#tradeModalHost");
  if (host) host.innerHTML = "";
}

export async function openTradeModal(spec) {
  closeTradeModal();
  const host = $("#tradeModalHost");
  if (!host) return;

  const venue = (spec.venue || "derivatives").toLowerCase();
  const symbol = String(spec.symbol || "").toUpperCase();
  const defaults = spec.defaults || {};

  host.innerHTML = `
    <div class="tm-scrim" id="tmScrim">
      <div class="tm-modal" role="dialog" aria-modal="true">
        <div class="tm-head">
          <div><b>${esc(symbol)}</b> <span class="muted">Loading interactive chart, live order book &amp; risk model…</span></div>
          <button type="button" class="ghost" id="tmCloseBtn">${icon("close")}Close</button>
        </div>
        <div class="wb-loading" style="margin:16px">Loading ${esc(venue)} context &amp; historical candles…</div>
      </div>
    </div>`;

  const bindClose = () => {
    $("#tmCloseBtn")?.addEventListener("click", closeTradeModal);
    $("#tmScrim")?.addEventListener("click", (e) => {
      if (e.target.id === "tmScrim") closeTradeModal();
    });
    activeEscHandler = (e) => { if (e.key === "Escape") closeTradeModal(); };
    document.addEventListener("keydown", activeEscHandler);
  };
  bindClose();

  let ctx;
  try {
    const defTf = venue === "derivatives" ? "4h" : "1d";
    ctx = await apiJson(`/api/trade/context/${encodeURIComponent(venue)}/${encodeURIComponent(symbol)}?tf=${defTf}&bars=360`);
  } catch (err) {
    $(".tm-modal", host).innerHTML = `<div class="tm-head"><b>${esc(symbol)}</b><button type="button" class="ghost" id="tmCloseBtn">${icon("close")}</button></div><div class="wb-err" style="margin:16px">${esc(err.message)}</div>`;
    bindClose();
    return;
  }

  const pos = ctx.position;
  const an = ctx.analysis || {};
  const tk = ctx.ticker || {};
  const sp = ctx.spec || {};
  const acct = ctx.account || {};
  const eurusd = acct.eurusd || 1.08;
  const livePx = Number(tk.mark || tk.price || 0);
  const tick = Number(sp.tick_size || (livePx >= 10 ? 0.01 : 0.0001));

  const mstate = {
    mode: spec.mode || (pos ? "protect" : venue === "derivatives" ? "open_perp" : "open_spot"),
    side: (spec.side || pos?.side || (an.recommended_side && an.recommended_side !== "none" ? an.recommended_side : an.best_side) || "long").toLowerCase(),
    tf: ctx.tf,
    dryRun: Boolean(ctx.dry_run),
    // Protect / Open SL & TP fields
    useTp: true,
    useSl: true,
    tpPrice: null,
    slPrice: null,
    portionPct: defaults.portion_pct ?? 100,
    triggerSignal: "mark",
    replaceExisting: true,
    slSplitPct: 100,
    tpSplitPct: 100,
    // Open / Close fields
    orderType: "mkt",
    limitPrice: livePx ? snapTick(livePx, tick) : 0,
    marginEur: defaults.margin_eur || defaults.swap_from?.margin_used_eur || an.recommended_plan?.margin_eur || 50,
    leverage: defaults.leverage || pos?.leverage || an.recommended_plan?.leverage || 3,
    spotEur: defaults.spot_eur || defaults.swap_from?.value_eur || an.spot_plan?.alloc_eur || 150,
    spotMode: defaults.tranches ? "tranches" : "single",
    tranches: defaults.tranches ? JSON.parse(JSON.stringify(defaults.tranches)) : null,
    flipOnClose: Boolean(defaults.flip),
    submitting: false,
    execMsg: null,
    execErr: null,
    permErr: false,
  };

  // Seed intelligent suggested SL & TP defaults
  const sgn = mstate.side === "short" ? -1 : 1;
  const sidePlan = (an.plans || {})[mstate.side] || an.recommended_plan;
  const h = pos?.health || {};
  const suggestedSl = defaults.stop_loss ?? pos?.stop_loss_price ?? h.recommended_stop ?? sidePlan?.stop ?? an.spot_plan?.invalidation ?? (livePx ? snapTick(livePx * (1 - sgn * 0.05), tick) : null);
  const suggestedTp = defaults.take_profit ?? pos?.take_profit_price ?? h.recommended_target ?? sidePlan?.target ?? an.spot_plan?.target ?? (livePx ? snapTick(livePx * (1 + sgn * 0.12), tick) : null);

  mstate.slPrice = suggestedSl ? snapTick(Number(suggestedSl), tick) : null;
  mstate.tpPrice = suggestedTp ? snapTick(Number(suggestedTp), tick) : null;
  if (defaults.stop_loss === null) mstate.useSl = false;
  if (defaults.take_profit === null) mstate.useTp = false;
  if (venue === "spot" && mstate.mode === "protect" && mstate.useSl && mstate.useTp) {
    mstate.slSplitPct = 50;
    mstate.tpSplitPct = 50;
  }
  if (!mstate.tranches && venue === "spot" && an.spot_plan?.tranches) {
    mstate.tranches = JSON.parse(JSON.stringify(an.spot_plan.tranches));
  }

  function currentQty() {
    if (mstate.mode === "protect" || mstate.mode === "close_reduce") {
      return Number(pos?.size || pos?.available_qty || pos?.qty || 0) * (mstate.portionPct / 100);
    }
    if (venue === "derivatives") {
      const ref = mstate.orderType === "lmt" && mstate.limitPrice > 0 ? mstate.limitPrice : livePx;
      if (ref <= 0) return 0;
      const notionalUsd = mstate.marginEur * mstate.leverage * eurusd;
      return sp.is_inverse ? Math.max(1, Math.round(notionalUsd)) : Number((notionalUsd / ref).toFixed(4));
    }
    const ref = mstate.orderType !== "mkt" && mstate.limitPrice > 0 ? mstate.limitPrice : livePx;
    return ref > 0 ? Number(((mstate.spotEur * eurusd) / ref).toFixed(6)) : 0;
  }

  function currentMarginUsd() {
    if (mstate.mode === "protect" || mstate.mode === "close_reduce") {
      if (venue === "derivatives" && pos) {
        return Number(pos.margin_used_usd || (pos.notional_usd / Math.max(1, pos.leverage || 1))) * (mstate.portionPct / 100);
      }
      return Number(pos?.value_usd || 0) * (mstate.portionPct / 100);
    }
    if (venue === "derivatives") return mstate.marginEur * eurusd;
    return mstate.spotEur * eurusd;
  }

  function currentEntryRef() {
    if (mstate.mode === "protect" || mstate.mode === "close_reduce") {
      return Number(pos?.entry_price || pos?.avg_entry_usd || livePx);
    }
    return mstate.orderType === "lmt" || mstate.orderType === "limit" ? (mstate.limitPrice || livePx) : livePx;
  }

  function currentEstLiq() {
    if (venue !== "derivatives") return null;
    if (pos && mstate.mode === "protect") return pos.est_liquidation;
    const ent = currentEntryRef();
    const mm = Number(sp.maint_margin || 0.05);
    const lev = Math.max(1, Number(mstate.leverage || 1));
    const dist = Math.max(0.005, 1 / lev - mm);
    const s = mstate.side === "short" ? -1 : 1;
    return ent > 0 ? snapTick(ent * (1 - s * dist), tick) : null;
  }

  function buildChartLevels() {
    const lvls = [];
    const ent = currentEntryRef();
    if (ent > 0) lvls.push({ key: "entry", price: ent, color: "#6ea8fe", label: pos ? "Ent" : "Mkt", dashed: true, draggable: false });
    if (mstate.mode === "close_reduce" && mstate.orderType !== "mkt" && mstate.limitPrice > 0) {
      lvls.push({ key: "limit", price: mstate.limitPrice, color: "#60a5fa", label: "Close", dashed: false, draggable: true });
    } else if ((mstate.mode === "open_spot" || (mstate.mode === "swap" && venue === "spot")) && mstate.spotMode === "tranches" && mstate.tranches?.length) {
      mstate.tranches.forEach((tr, idx) => {
        lvls.push({ key: `tr_${idx}`, price: Number(tr.price), color: "#38bdf8", label: `T${idx + 1}`, dashed: true, draggable: true });
      });
    } else if ((mstate.mode === "open_perp" || mstate.mode === "open_spot" || mstate.mode === "swap") && mstate.orderType !== "mkt" && mstate.limitPrice > 0) {
      lvls.push({ key: "limit", price: mstate.limitPrice, color: "#60a5fa", label: "Ent", dashed: false, draggable: true });
    }
    if (mstate.mode !== "close_reduce") {
      if (mstate.useTp && mstate.tpPrice > 0) lvls.push({ key: "tp", price: mstate.tpPrice, color: "#4ade80", label: "TP", dashed: false, draggable: true });
      if (mstate.useSl && mstate.slPrice > 0) lvls.push({ key: "sl", price: mstate.slPrice, color: "#f87171", label: "SL", dashed: false, draggable: true });
    }
    const liq = currentEstLiq();
    if (liq && liq > 0) lvls.push({ key: "liq", price: liq, color: "#f59e0b", label: "Liq", dashed: true, draggable: false });
    return lvls;
  }

  function buildRefLines() {
    const refs = [];
    const sups = (an.crash_metrics?.support || an.tech?.support || []).slice(0, 2);
    const ress = (an.crash_metrics?.resistance || an.tech?.resistance || []).slice(0, 2);
    sups.forEach((p, i) => refs.push({ price: p, label: `S${i + 1}`, color: "rgba(74,222,128,0.28)" }));
    ress.forEach((p, i) => refs.push({ price: p, label: `R${i + 1}`, color: "rgba(248,113,113,0.28)" }));
    return refs;
  }

  function syncChartLevels() {
    if (activeChart) activeChart.setLevels(buildChartLevels(), buildRefLines());
  }

  function renderImpactDom() {
    const qty = currentQty();
    const mgnUsd = currentMarginUsd();
    const acctUsd = Number(acct.equity_eur || 200) * eurusd;
    const entry = currentEntryRef();
    const tpImp = mstate.useTp ? calcSideImpact({
      price: mstate.tpPrice, refEntry: entry, markPrice: livePx, qty, side: mstate.side,
      isInverse: sp.is_inverse, marginUsedUsd: mgnUsd, accountEqUsd: acctUsd, eurusd, feeRate: acct.fee_rate || 0.0005, kind: "tp",
    }) : null;
    const slImp = mstate.useSl ? calcSideImpact({
      price: mstate.slPrice, refEntry: entry, markPrice: livePx, qty, side: mstate.side,
      isInverse: sp.is_inverse, marginUsedUsd: mgnUsd, accountEqUsd: acctUsd, eurusd, feeRate: acct.fee_rate || 0.0005, kind: "sl",
    }) : null;

    const tpBox = $("#tmTpImpact");
    if (tpBox) {
      tpBox.innerHTML = tpImp
        ? `<div class="tm-imp-row">
            <div><span class="k">Capital Gain</span><b class="up tm-big">${fmtSignedEur(tpImp.pnlEntryEur)}</b> <small class="muted">${fmtSignedUsd(tpImp.pnlEntryUsd)}</small></div>
            <div><span class="k">% Gain</span><b class="up tm-big">${fmtPct(tpImp.roePct, 1, true)}</b> <small class="muted">${venue === "derivatives" ? "ROE" : "return"}</small></div>
          </div>
          <div class="mini muted">Move ${fmtPct(tpImp.distMarkPct, 2, true)} from live · Portfolio impact <b>${fmtPct(tpImp.acctPct, 2, true)}</b></div>`
        : `<div class="muted mini">Enable Take-Profit or drag the green TP line on the chart to preview capital &amp; % gains.</div>`;
    }

    const slBox = $("#tmSlImpact");
    const slCard = $("#tmSlCard");
    if (slBox) {
      if (slImp) {
        const locked = slImp.isLockedProfit;
        if (slCard) slCard.classList.toggle("locked", locked);
        const liq = currentEstLiq();
        const s = mstate.side === "short" ? -1 : 1;
        const pastLiq = Boolean(liq && s * (mstate.slPrice - liq) <= 0);
        slBox.innerHTML = `<div class="tm-imp-row">
            <div><span class="k">${locked ? "Locked-In Gain" : "Capital Loss"}</span><b class="${locked ? "up" : "down"} tm-big">${fmtSignedEur(slImp.pnlEntryEur)}</b> <small class="muted">${fmtSignedUsd(slImp.pnlEntryUsd)}</small></div>
            <div><span class="k">% Impact</span><b class="${locked ? "up" : "down"} tm-big">${fmtPct(slImp.roePct, 1, true)}</b> <small class="muted">${venue === "derivatives" ? "margin" : "position"}</small></div>
          </div>
          <div class="mini ${pastLiq ? "down" : "muted"}">Move ${fmtPct(slImp.distMarkPct, 2, true)} from live · Portfolio impact <b>${fmtPct(slImp.acctPct, 2, true)}</b>${pastLiq ? ` · ${icon("warn")} Past est. liq (${fmtPx(liq)})!` : ""}</div>`;
      } else {
        slBox.innerHTML = `<div class="muted mini">Enable Stop-Loss or drag the red SL line on the chart to preview exact downside risk.</div>`;
      }
    }

    const rrEl = $("#tmRrSummary");
    if (rrEl) {
      let rrTxt = "–";
      if (tpImp && slImp && tpImp.pnlMarkUsd > 0 && slImp.pnlMarkUsd < 0) {
        rrTxt = `1 : ${(tpImp.pnlMarkUsd / Math.abs(slImp.pnlMarkUsd)).toFixed(2)}`;
      }
      rrEl.innerHTML = `<span>Size: <b>${fmtQty(qty)}</b></span><span>R:R: <b>${rrTxt}</b></span>${venue === "derivatives" ? `<span>Est. Liq: <b>${fmtPx(currentEstLiq())}</b></span>` : ""}`;
    }

    const closeBox = $("#tmCloseImpact");
    if (closeBox && pos) {
      const exitPx = mstate.orderType === "mkt" ? livePx : (mstate.limitPrice || livePx);
      const clImp = calcSideImpact({
        price: exitPx, refEntry: Number(pos.entry_price || pos.avg_entry_usd || livePx), markPrice: livePx,
        qty, side: mstate.side, isInverse: sp.is_inverse, marginUsedUsd: mgnUsd, accountEqUsd: acctUsd,
        eurusd, feeRate: acct.fee_rate || 0.0005, kind: "tp",
      });
      const freedEur = venue === "derivatives" ? (mgnUsd / eurusd) : ((exitPx * qty) / eurusd);
      closeBox.innerHTML = clImp
        ? `<div class="tm-imp-row">
            <div><span class="k">Est. Realized P&amp;L</span><b class="${clImp.pnlEntryEur >= 0 ? "up" : "down"} tm-big">${fmtSignedEur(clImp.pnlEntryEur)}</b></div>
            <div><span class="k">Return %</span><b class="${clImp.roePct >= 0 ? "up" : "down"} tm-big">${fmtPct(clImp.roePct, 1, true)}</b></div>
            <div><span class="k">${venue === "derivatives" ? "Margin Freed" : "Cash Proceeds"}</span><b class="tm-big">${fmtEur(freedEur, 2)}</b></div>
          </div>`
        : "";
    }
  }

  function renderModal() {
    const modeTabs = pos
      ? [["protect", "SL & TP Protection"], ["close_reduce", "Close / Reduce"], ["orders", `Open Orders (${(ctx.open_orders || []).length})`], ["intel", "Contract Intel"]]
      : [[mstate.mode, mstate.mode === "swap" ? "Swap Execution" : venue === "derivatives" ? "Open Perpetual" : "Buy Spot"], ["intel", "Contract Intel"]];

    const sups = (an.crash_metrics?.support || an.tech?.support || []).slice(0, 2);
    const ress = (an.crash_metrics?.resistance || an.tech?.resistance || []).slice(0, 2);
    const sgnCur = mstate.side === "short" ? -1 : 1;
    const entryRef = currentEntryRef();
    const tpPctFromLive = livePx > 0 && mstate.tpPrice ? ((mstate.tpPrice / livePx - 1) * 100 * sgnCur).toFixed(2) : "";
    const slPctFromLive = livePx > 0 && mstate.slPrice ? ((mstate.slPrice / livePx - 1) * 100 * sgnCur).toFixed(2) : "";

    let formHtml = "";
    if (mstate.mode === "orders") {
      const ords = ctx.open_orders || [];
      formHtml = `<div class="wb-card">
        <h4>Active Open Orders on Kraken (${esc(sp.display)})</h4>
        ${ords.length ? `<table class="kv"><tr><th>Side</th><th>Type</th><th class="num">Price / Stop</th><th class="num">Qty</th><th class="num">Action</th></tr>
          ${ords.map((o) => `<tr><td>${esc(o.side)}</td><td>${esc(o.order_type)}</td><td class="num">${fmtPx(o.stop_price || o.price || o.limit_price)}</td><td class="num">${fmtQty(o.unfilled_size || o.vol)}</td><td class="num"><button type="button" class="mini-btn" data-tm-cancel="${esc(o.order_id)}">Cancel</button></td></tr>`).join("")}
        </table>` : `<p class="muted mini">No active open orders on this symbol.</p>`}
      </div>`;
    } else if (mstate.mode === "intel") {
      const nar = an.narrative || {};
      const rf = (an.catalysts?.red_flags || []);
      formHtml = `<div class="wb-card">
        <h4>Remora Crash Dips Intel · Score ${an.score ?? "–"}/100 (${esc(an.archetype || sp.asset_class)})</h4>
        <p class="mini" style="margin:0 0 8px">${esc(nar.thesis || "No Crash Dips scan record cached for this contract yet.")}</p>
        ${rf.length ? `<div class="flags">${rf.map((r) => `<span>${icon("warn")} ${esc(r.label)}</span>`).join("")}</div>` : ""}
        <div class="tm-sr-chips">
          ${sups.map((p, i) => `<button type="button" class="mini-btn" data-snap-sl="${p}">Use S${i + 1} (${fmtPx(p)}) as SL</button>`).join("")}
          ${ress.map((p, i) => `<button type="button" class="mini-btn" data-snap-tp="${p}">Use R${i + 1} (${fmtPx(p)}) as TP</button>`).join("")}
        </div>
      </div>`;
    } else if (mstate.mode === "close_reduce") {
      const oppSide = mstate.side === "long" ? "short" : "long";
      formHtml = `
        <div class="wb-card">
          <h4>Close / Take Partial Profit (${esc(sp.display)} ${mstate.side.toUpperCase()})</h4>
          <div class="tm-row">
            <label>Portion to Close: <b>${mstate.portionPct}%</b></label>
            <div class="chips" id="tmPortionChips">${[25, 35, 50, 75, 100].map((v) => `<button type="button" data-por="${v}" class="${mstate.portionPct === v ? "on" : ""}">${v}%</button>`).join("")}</div>
          </div>
          <div class="tm-row" style="margin-top:8px">
            <div class="chips" id="tmCloseTypeChips">
              <button type="button" data-ot="mkt" class="${mstate.orderType === "mkt" ? "on" : ""}">Market Close</button>
              <button type="button" data-ot="lmt" class="${mstate.orderType === "lmt" ? "on" : ""}">Limit Close</button>
            </div>
            ${mstate.orderType !== "mkt" ? `<label class="cap-in"><span>Limit $</span><input type="number" id="tmLimitIn" value="${mstate.limitPrice}" step="any" /></label>` : ""}
          </div>
          ${venue === "derivatives" && mstate.portionPct === 100 ? `<label class="mini" style="display:flex;align-items:center;gap:6px;margin-top:8px;cursor:pointer"><input type="checkbox" id="tmFlipChk" ${mstate.flipOnClose ? "checked" : ""}/> Also flip into <b>${oppSide.toUpperCase()}</b> on close</label>` : ""}
          <div id="tmCloseImpact" class="tm-impact-box" style="margin-top:10px"></div>
        </div>
        <button type="button" class="scan" id="tmSubmitBtn" style="width:100%;padding:11px;margin-top:8px">${mstate.dryRun ? "[DRY-RUN] " : ""}Close ${mstate.portionPct}% ${esc(sp.display)}</button>
      `;
    } else {
      // protect | open_perp | open_spot | swap
      const isOpenNew = mstate.mode === "open_perp" || mstate.mode === "open_spot" || mstate.mode === "swap";
      const swapFrom = defaults.swap_from;
      const openControls = isOpenNew ? `
        <div class="wb-card" style="margin-bottom:10px">
          ${mstate.mode === "swap" && swapFrom ? `<div class="wk-k-match conflict" style="margin-bottom:8px">Step 1: Close <b>${esc(swapFrom.display)}</b> → Step 2: Open <b>${esc(sp.display)}</b></div>` : ""}
          ${venue === "derivatives" ? `
            <div class="tm-row">
              <div class="chips" id="tmSideChips">
                <button type="button" data-side="long" class="${mstate.side === "long" ? "on" : ""}">LONG</button>
                <button type="button" data-side="short" class="${mstate.side === "short" ? "on" : ""}">SHORT</button>
              </div>
              <div class="chips" id="tmOpenTypeChips">
                <button type="button" data-ot="mkt" class="${mstate.orderType === "mkt" ? "on" : ""}">Market</button>
                <button type="button" data-ot="lmt" class="${mstate.orderType === "lmt" ? "on" : ""}">Limit</button>
              </div>
              ${mstate.orderType === "lmt" ? `<label class="cap-in"><span>Entry $</span><input type="number" id="tmLimitIn" value="${mstate.limitPrice}" step="any" /></label>` : ""}
            </div>
            <div class="tm-row" style="margin-top:8px">
              <label class="cap-in"><span>Margin €</span><input type="number" id="tmMarginIn" value="${mstate.marginEur}" min="5" step="5" /></label>
              <label class="cap-in"><span>Leverage (${mstate.leverage}x)</span><input type="range" id="tmLevIn" min="1" max="${sp.max_leverage || 10}" step="0.5" value="${mstate.leverage}" style="width:90px" /></label>
              <span class="mini muted">Avail ${fmtEur(acct.available_margin_eur, 0)}</span>
            </div>
          ` : `
            <div class="tm-row">
              <div class="chips" id="tmSpotModeChips">
                <button type="button" data-sm="single" class="${mstate.spotMode === "single" ? "on" : ""}">Single Buy</button>
                ${mstate.tranches?.length ? `<button type="button" data-sm="tranches" class="${mstate.spotMode === "tranches" ? "on" : ""}">3-Tranche DCA</button>` : ""}
              </div>
              <label class="cap-in"><span>Budget €</span><input type="number" id="tmSpotEurIn" value="${mstate.spotEur}" min="10" step="25" /></label>
            </div>
            ${mstate.spotMode === "single" ? `
              <div class="tm-row" style="margin-top:8px">
                <div class="chips" id="tmOpenTypeChips">
                  <button type="button" data-ot="mkt" class="${mstate.orderType === "mkt" ? "on" : ""}">Market</button>
                  <button type="button" data-ot="limit" class="${mstate.orderType !== "mkt" ? "on" : ""}">Limit</button>
                </div>
                ${mstate.orderType !== "mkt" ? `<label class="cap-in"><span>Limit $</span><input type="number" id="tmLimitIn" value="${mstate.limitPrice}" step="any" /></label>` : ""}
              </div>` : ""}
          `}
        </div>
      ` : "";

      const slPresets = [
        suggestedSl ? ["Suggested SL", suggestedSl] : null,
        sups[0] && mstate.side === "long" ? ["S1 Support", sups[0]] : null,
        ress[0] && mstate.side === "short" ? ["R1 Resist", ress[0]] : null,
        pos && sgnCur * (livePx - entryRef) > 0 ? ["Breakeven", entryRef] : null,
        livePx ? ["-3%", snapTick(livePx * (1 - sgnCur * 0.03), tick)] : null,
        livePx ? ["-6%", snapTick(livePx * (1 - sgnCur * 0.06), tick)] : null,
      ].filter(Boolean);

      const tpPresets = [
        suggestedTp ? ["Suggested TP", suggestedTp] : null,
        ress[0] && mstate.side === "long" ? ["R1 Resist", ress[0]] : null,
        sups[0] && mstate.side === "short" ? ["S1 Support", sups[0]] : null,
        mstate.slPrice && livePx ? ["2:1 R:R", snapTick(livePx + sgnCur * 2 * Math.abs(livePx - mstate.slPrice), tick)] : null,
        mstate.slPrice && livePx ? ["3:1 R:R", snapTick(livePx + sgnCur * 3 * Math.abs(livePx - mstate.slPrice), tick)] : null,
        livePx ? ["+15%", snapTick(livePx * (1 + sgnCur * 0.15), tick)] : null,
      ].filter(Boolean);

      formHtml = `
        ${openControls}
        <div class="tm-impact-grid">
          <div class="wb-card tm-card-tp">
            <div class="tk-head">
              <label style="display:flex;align-items:center;gap:6px;cursor:pointer"><input type="checkbox" id="tmUseTp" ${mstate.useTp ? "checked" : ""}/> <b>Take-Profit</b></label>
              ${venue === "spot" && mstate.mode === "protect" && mstate.useTp && mstate.useSl ? `<span class="mini muted">Split ${mstate.tpSplitPct}%</span>` : ""}
            </div>
            <div class="tm-inputs">
              <label class="cap-in"><span>Price $</span><input type="number" id="tmTpPrice" value="${mstate.tpPrice ?? ""}" step="any" ${!mstate.useTp ? "disabled" : ""} /></label>
              <label class="cap-in"><span>% Move</span><input type="number" id="tmTpPct" value="${tpPctFromLive}" step="0.1" ${!mstate.useTp ? "disabled" : ""} /></label>
            </div>
            <div class="tm-presets">${tpPresets.map(([lbl, px]) => `<button type="button" class="mini-btn" data-tp-px="${px}">${esc(lbl)} (${fmtPx(px)})</button>`).join("")}</div>
            <div id="tmTpImpact" class="tm-imp-box"></div>
          </div>

          <div class="wb-card tm-card-sl" id="tmSlCard">
            <div class="tk-head">
              <label style="display:flex;align-items:center;gap:6px;cursor:pointer"><input type="checkbox" id="tmUseSl" ${mstate.useSl ? "checked" : ""}/> <b>Stop-Loss</b></label>
              ${venue === "spot" && mstate.mode === "protect" && mstate.useTp && mstate.useSl ? `<span class="mini muted">Split ${mstate.slSplitPct}%</span>` : ""}
            </div>
            <div class="tm-inputs">
              <label class="cap-in"><span>Price $</span><input type="number" id="tmSlPrice" value="${mstate.slPrice ?? ""}" step="any" ${!mstate.useSl ? "disabled" : ""} /></label>
              <label class="cap-in"><span>% Move</span><input type="number" id="tmSlPct" value="${slPctFromLive}" step="0.1" ${!mstate.useSl ? "disabled" : ""} /></label>
            </div>
            <div class="tm-presets">${slPresets.map(([lbl, px]) => `<button type="button" class="mini-btn" data-sl-px="${px}">${esc(lbl)} (${fmtPx(px)})</button>`).join("")}</div>
            <div id="tmSlImpact" class="tm-imp-box"></div>
          </div>
        </div>

        <div class="wb-card" style="margin-top:10px">
          <div class="tm-row" id="tmRrSummary"></div>
          <div class="tm-row" style="margin-top:8px">
            ${mstate.mode === "protect" ? `
              <label class="mini">Size %: <select id="tmPortionSel">${[25, 50, 75, 100].map((v) => `<option value="${v}" ${mstate.portionPct === v ? "selected" : ""}>${v}%</option>`).join("")}</select></label>
              <label class="mini" style="display:inline-flex;align-items:center;gap:4px"><input type="checkbox" id="tmReplaceChk" ${mstate.replaceExisting ? "checked" : ""}/> Replace existing SL/TP</label>
            ` : ""}
            ${venue === "derivatives" ? `
              <label class="mini">Trigger: <select id="tmTrigSel">${["mark", "last", "index"].map((t) => `<option ${mstate.triggerSignal === t ? "selected" : ""}>${t}</option>`).join("")}</select></label>
            ` : ""}
          </div>
        </div>

        ${mstate.execErr ? `<div class="wb-err" style="margin-top:8px">${esc(mstate.execErr)}${mstate.permErr ? `<div class="mini" style="margin-top:4px">Key is currently read-only: enable <b>Create &amp; Modify Orders</b> (Spot) or <b>General API = Full Access</b> (Futures), or toggle <b>Dry-Run</b> in the header to simulate.</div>` : ""}</div>` : ""}
        ${mstate.execMsg ? `<div class="why" style="margin-top:8px;border-left:2px solid var(--up)"><b class="up">${icon("check")} ${esc(mstate.execMsg)}</b></div>` : ""}

        <button type="button" class="scan" id="tmSubmitBtn" style="width:100%;padding:11px;margin-top:10px">
          ${mstate.submitting ? "Submitting…" : mstate.dryRun ? `[DRY-RUN] Simulate Order on ${esc(sp.display)}` : mstate.mode === "protect" ? `Place Protection on Kraken (${esc(sp.display)})` : mstate.mode === "swap" ? `Execute Swap to ${esc(sp.display)}` : `Place ${mstate.side.toUpperCase()} Order on Kraken`}
        </button>
      `;
    }

    const posHeaderTxt = pos
      ? `${pos.side ? `<span class="side ${pos.side}">${pos.side.toUpperCase()}</span> ${pos.leverage}x` : "Spot"} · Size <b>${fmtQty(pos.size || pos.qty)}</b> · Entry ${fmtPx(pos.entry_price || pos.avg_entry_usd)}`
      : `Crash Dips Score <b>${an.score ?? "–"}/100</b>`;

    $(".tm-modal", host).innerHTML = `
      <div class="tm-head">
        <div class="tm-title">
          <b class="wb-sym">${esc(sp.display)}</b>
          <span class="muted">${esc(sp.name)} · Live ${fmtPx(livePx)} <span class="${(tk.chg_24h_pct || 0) >= 0 ? "up" : "down"}">${fmtPct(tk.chg_24h_pct, 2, true)}</span></span>
          <span class="arch-pill">${posHeaderTxt}</span>
        </div>
        <div style="display:flex;align-items:center;gap:8px">
          <button type="button" class="mini-btn ${mstate.dryRun ? "on" : ""}" id="tmDryToggle" title="Toggle Live Kraken execution vs Dry-Run simulation">${mstate.dryRun ? "DRY-RUN ON" : "LIVE KRAKEN"}</button>
          <button type="button" class="ghost" id="tmCloseBtn">${icon("close")}Close</button>
        </div>
      </div>

      <div class="tm-tabs">
        ${modeTabs.map(([k, lbl]) => `<button type="button" data-tmtab="${esc(k)}" class="${mstate.mode === k ? "on" : ""}">${esc(lbl)}</button>`).join("")}
      </div>

      <div class="tm-body">
        <div class="tm-chart-col">
          <div class="tm-chart-toolbar">
            <div class="chips" id="tmTfChips">
              ${(ctx.available_tfs || ["1h", "4h", "1d"]).map((tf) => `<button type="button" data-tf="${tf}" class="${mstate.tf === tf ? "on" : ""}">${tf.toUpperCase()}</button>`).join("")}
            </div>
            <div style="display:flex;gap:4px;align-items:center">
              <button type="button" class="mini-btn" id="tmZoomIn" title="Zoom in">+</button>
              <button type="button" class="mini-btn" id="tmZoomOut" title="Zoom out">−</button>
              <button type="button" class="mini-btn" id="tmZoomReset">Reset</button>
            </div>
            <span class="muted mini">Drag chart to pan · Scroll to zoom · Drag TP/SL tags ${icon("moveV")}</span>
          </div>
          <div class="tm-hud" id="tmChartHud"><span class="muted mini">Hover candles for OHLCV</span></div>
          <div class="tm-canvas-wrap"><canvas id="tmCanvas" class="tm-canvas"></canvas></div>
        </div>
        <div class="tm-form-col">${formHtml}</div>
      </div>
    `;

    bindClose();
    if (activeChart) activeChart.destroy();
    activeChart = new InteractivePriceChart($("#tmCanvas"), $("#tmChartHud"), {
      tickSize: tick,
      onLevelDrag: (key, newPx) => {
        if (key === "tp") {
          mstate.tpPrice = newPx;
          if ($("#tmTpPrice")) $("#tmTpPrice").value = String(newPx);
          if ($("#tmTpPct") && livePx > 0) $("#tmTpPct").value = ((newPx / livePx - 1) * 100 * sgnCur).toFixed(2);
        } else if (key === "sl") {
          mstate.slPrice = newPx;
          if ($("#tmSlPrice")) $("#tmSlPrice").value = String(newPx);
          if ($("#tmSlPct") && livePx > 0) $("#tmSlPct").value = ((newPx / livePx - 1) * 100 * sgnCur).toFixed(2);
        } else if (key === "limit") {
          mstate.limitPrice = newPx;
          if ($("#tmLimitIn")) $("#tmLimitIn").value = String(newPx);
        } else if (key.startsWith("tr_") && mstate.tranches) {
          const idx = Number(key.slice(3));
          if (mstate.tranches[idx]) mstate.tranches[idx].price = newPx;
        }
        renderImpactDom();
      },
    });
    activeChart.setData(ctx.candles, { resetView: true });
    activeChart.setLevels(buildChartLevels(), buildRefLines());
    renderImpactDom();
    bindModalInteractions();
  }

  function bindModalInteractions() {
    $("#tmDryToggle")?.addEventListener("click", () => {
      mstate.dryRun = !mstate.dryRun;
      renderModal();
    });
    $$("[data-tmtab]").forEach((b) =>
      b.addEventListener("click", () => {
        mstate.mode = b.dataset.tmtab;
        mstate.execErr = null;
        mstate.execMsg = null;
        renderModal();
      })
    );
    $$("#tmTfChips button").forEach((b) =>
      b.addEventListener("click", async () => {
        const tf = b.dataset.tf;
        mstate.tf = tf;
        $$("#tmTfChips button").forEach((x) => x.classList.toggle("on", x === b));
        const res = await apiJson(`/api/trade/candles/${encodeURIComponent(venue)}/${encodeURIComponent(sp.symbol)}?tf=${tf}&bars=360`).catch(() => null);
        if (res?.candles) {
          ctx.candles = res.candles;
          activeChart?.setData(ctx.candles, { resetView: true });
          syncChartLevels();
        }
      })
    );
    $("#tmZoomIn")?.addEventListener("click", () => activeChart?.zoom(0.72));
    $("#tmZoomOut")?.addEventListener("click", () => activeChart?.zoom(1.38));
    $("#tmZoomReset")?.addEventListener("click", () => activeChart?.resetZoom());

    $("#tmUseTp")?.addEventListener("change", (e) => {
      mstate.useTp = e.target.checked;
      renderModal();
    });
    $("#tmUseSl")?.addEventListener("change", (e) => {
      mstate.useSl = e.target.checked;
      renderModal();
    });

    $("#tmTpPrice")?.addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (v > 0) {
        mstate.tpPrice = v;
        if ($("#tmTpPct") && livePx > 0) $("#tmTpPct").value = ((v / livePx - 1) * 100 * sgn).toFixed(2);
        syncChartLevels();
        renderImpactDom();
      }
    });
    $("#tmTpPct")?.addEventListener("input", (e) => {
      const pct = parseFloat(e.target.value);
      if (!isNaN(pct) && livePx > 0) {
        mstate.tpPrice = snapTick(livePx * (1 + sgn * pct / 100), tick);
        if ($("#tmTpPrice")) $("#tmTpPrice").value = String(mstate.tpPrice);
        syncChartLevels();
        renderImpactDom();
      }
    });
    $("#tmSlPrice")?.addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (v > 0) {
        mstate.slPrice = v;
        if ($("#tmSlPct") && livePx > 0) $("#tmSlPct").value = ((v / livePx - 1) * 100 * sgn).toFixed(2);
        syncChartLevels();
        renderImpactDom();
      }
    });
    $("#tmSlPct")?.addEventListener("input", (e) => {
      const pct = parseFloat(e.target.value);
      if (!isNaN(pct) && livePx > 0) {
        mstate.slPrice = snapTick(livePx * (1 + sgn * pct / 100), tick);
        if ($("#tmSlPrice")) $("#tmSlPrice").value = String(mstate.slPrice);
        syncChartLevels();
        renderImpactDom();
      }
    });

    $$("[data-tp-px], [data-snap-tp]").forEach((b) =>
      b.addEventListener("click", () => {
        const px = parseFloat(b.dataset.tpPx || b.dataset.snapTp);
        mstate.useTp = true;
        mstate.tpPrice = snapTick(px, tick);
        if (mstate.mode === "intel") mstate.mode = pos ? "protect" : venue === "derivatives" ? "open_perp" : "open_spot";
        renderModal();
      })
    );
    $$("[data-sl-px], [data-snap-sl]").forEach((b) =>
      b.addEventListener("click", () => {
        const px = parseFloat(b.dataset.slPx || b.dataset.snapSl);
        mstate.useSl = true;
        mstate.slPrice = snapTick(px, tick);
        if (mstate.mode === "intel") mstate.mode = pos ? "protect" : venue === "derivatives" ? "open_perp" : "open_spot";
        renderModal();
      })
    );

    $("#tmPortionSel")?.addEventListener("change", (e) => {
      mstate.portionPct = parseFloat(e.target.value) || 100;
      renderImpactDom();
    });
    $("#tmTrigSel")?.addEventListener("change", (e) => { mstate.triggerSignal = e.target.value; });
    $("#tmReplaceChk")?.addEventListener("change", (e) => { mstate.replaceExisting = e.target.checked; });

    $$("#tmPortionChips button").forEach((b) =>
      b.addEventListener("click", () => {
        mstate.portionPct = Number(b.dataset.por);
        renderModal();
      })
    );
    $$("#tmCloseTypeChips button, #tmOpenTypeChips button").forEach((b) =>
      b.addEventListener("click", () => {
        mstate.orderType = b.dataset.ot;
        renderModal();
      })
    );
    $$("#tmSideChips button").forEach((b) =>
      b.addEventListener("click", () => {
        mstate.side = b.dataset.side;
        const p = (an.plans || {})[mstate.side];
        if (p) {
          mstate.slPrice = snapTick(p.stop, tick);
          mstate.tpPrice = snapTick(p.target, tick);
        }
        renderModal();
      })
    );
    $$("#tmSpotModeChips button").forEach((b) =>
      b.addEventListener("click", () => {
        mstate.spotMode = b.dataset.sm;
        renderModal();
      })
    );
    $("#tmLimitIn")?.addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (v > 0) {
        mstate.limitPrice = v;
        syncChartLevels();
        renderImpactDom();
      }
    });
    $("#tmMarginIn")?.addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (v > 0) { mstate.marginEur = v; renderImpactDom(); }
    });
    $("#tmLevIn")?.addEventListener("input", (e) => {
      mstate.leverage = parseFloat(e.target.value);
      syncChartLevels();
      renderImpactDom();
    });
    $("#tmSpotEurIn")?.addEventListener("input", (e) => {
      const v = parseFloat(e.target.value);
      if (v > 0) { mstate.spotEur = v; renderImpactDom(); }
    });
    $("#tmFlipChk")?.addEventListener("change", (e) => { mstate.flipOnClose = e.target.checked; });

    $$("[data-tm-cancel]").forEach((b) =>
      b.addEventListener("click", async () => {
        await quickExecute("/api/trade/cancel", { venue, order_id: b.dataset.tmCancel, symbol: sp.symbol, dry_run: mstate.dryRun }, {
          label: `Cancel order ${b.dataset.tmCancel}`,
          onSuccess: async (res) => {
            if (res.portfolio && spec.onExecuted) spec.onExecuted(res.portfolio);
            closeTradeModal();
          },
        });
      })
    );

    $("#tmSubmitBtn")?.addEventListener("click", submitTradeModal);
  }

  async function submitTradeModal() {
    if (mstate.submitting) return;
    mstate.submitting = true;
    mstate.execErr = null;
    mstate.execMsg = null;
    mstate.permErr = false;
    renderModal();

    try {
      let endpoint = "";
      let payload = {};
      if (mstate.mode === "protect") {
        if (venue === "derivatives") {
          endpoint = "/api/trade/deriv/protect";
          payload = {
            symbol: sp.symbol,
            side: mstate.side,
            size: pos.size,
            mark_price: livePx,
            stop_loss: mstate.useSl ? mstate.slPrice : null,
            take_profit: mstate.useTp ? mstate.tpPrice : null,
            portion_pct: mstate.portionPct,
            trigger_signal: mstate.triggerSignal,
            replace_existing: mstate.replaceExisting,
            existing_orders: ctx.open_orders,
            dry_run: mstate.dryRun,
          };
        } else {
          endpoint = "/api/trade/spot/protect";
          payload = {
            pair: sp.pair,
            asset_class: sp.asset_class,
            qty: pos.available_qty || pos.qty,
            live_price: livePx,
            stop_loss: mstate.useSl ? mstate.slPrice : null,
            take_profit: mstate.useTp ? mstate.tpPrice : null,
            sl_pct_split: mstate.useSl && mstate.useTp ? mstate.slSplitPct : 100,
            tp_pct_split: mstate.useSl && mstate.useTp ? mstate.tpSplitPct : 100,
            replace_existing: mstate.replaceExisting,
            existing_orders: ctx.open_orders,
            dry_run: mstate.dryRun,
          };
        }
      } else if (mstate.mode === "close_reduce") {
        if (venue === "derivatives") {
          endpoint = "/api/trade/deriv/close";
          payload = {
            symbol: sp.symbol,
            side: mstate.side,
            size: pos.size,
            portion_pct: mstate.portionPct,
            order_type: mstate.orderType,
            limit_price: mstate.orderType === "lmt" ? mstate.limitPrice : null,
            flip: mstate.flipOnClose,
            dry_run: mstate.dryRun,
          };
        } else {
          endpoint = "/api/trade/spot/order";
          payload = {
            pair: sp.pair,
            asset_class: sp.asset_class,
            side: "sell",
            order_type: mstate.orderType === "lmt" ? "limit" : "market",
            volume: currentQty(),
            price: mstate.orderType === "lmt" ? mstate.limitPrice : null,
            dry_run: mstate.dryRun,
          };
        }
      } else if (mstate.mode === "open_perp") {
        endpoint = "/api/trade/deriv/open";
        payload = {
          symbol: sp.symbol,
          side: mstate.side,
          size: currentQty(),
          order_type: mstate.orderType,
          limit_price: mstate.orderType === "lmt" ? mstate.limitPrice : null,
          leverage: mstate.leverage,
          stop_loss: mstate.useSl ? mstate.slPrice : null,
          take_profit: mstate.useTp ? mstate.tpPrice : null,
          trigger_signal: mstate.triggerSignal,
          dry_run: mstate.dryRun,
        };
      } else if (mstate.mode === "open_spot") {
        endpoint = "/api/trade/spot/order";
        payload = {
          pair: sp.pair,
          asset_class: sp.asset_class,
          side: "buy",
          order_type: mstate.spotMode === "tranches" ? "limit" : (mstate.orderType === "mkt" ? "market" : "limit"),
          volume: mstate.spotMode === "tranches" ? null : currentQty(),
          price: mstate.spotMode === "tranches" ? null : mstate.limitPrice,
          tranches: mstate.spotMode === "tranches" ? mstate.tranches : null,
          eurusd,
          dry_run: mstate.dryRun,
        };
      } else if (mstate.mode === "swap") {
        const swFrom = defaults.swap_from;
        endpoint = "/api/trade/swap";
        if (venue === "derivatives") {
          payload = {
            venue: "derivatives",
            close_spec: { symbol: swFrom.symbol, side: swFrom.side, size: swFrom.size, portion_pct: 100 },
            open_spec: {
              symbol: sp.symbol,
              side: mstate.side,
              size: currentQty(),
              order_type: mstate.orderType === "lmt" ? "lmt" : "mkt",
              limit_price: mstate.orderType === "lmt" ? mstate.limitPrice : null,
              leverage: mstate.leverage,
              stop_loss: mstate.useSl ? mstate.slPrice : null,
              take_profit: mstate.useTp ? mstate.tpPrice : null,
              trigger_signal: mstate.triggerSignal,
            },
            dry_run: mstate.dryRun,
          };
        } else {
          payload = {
            venue: "spot",
            close_spec: { pair: swFrom.pair, asset_class: swFrom.asset_type === "xstock" ? "tokenized_asset" : null, volume: swFrom.available_qty || swFrom.qty },
            open_spec: {
              pair: sp.pair,
              asset_class: sp.asset_class,
              order_type: mstate.spotMode === "tranches" ? "limit" : (mstate.orderType === "mkt" ? "market" : "limit"),
              volume: mstate.spotMode === "tranches" ? null : currentQty(),
              price: mstate.spotMode === "tranches" ? null : (mstate.orderType !== "mkt" ? mstate.limitPrice : null),
              tranches: mstate.spotMode === "tranches" ? mstate.tranches : null,
              eurusd,
            },
            dry_run: mstate.dryRun,
          };
        }
      }

      const res = await apiJson(endpoint, { method: "POST", body: JSON.stringify(payload) });
      mstate.submitting = false;
      const ordCount = (res.orders || []).length || ((res.close?.orders?.length || 0) + (res.open?.orders?.length || 0)) || 1;
      mstate.execMsg = res.dry_run
        ? `Dry-Run simulated ${ordCount} order(s) successfully (no live order sent).`
        : `Successfully placed ${ordCount} order(s) on Kraken Pro!`;
      showToast(mstate.execMsg, "ok");
      if (res.portfolio && spec.onExecuted) {
        spec.onExecuted(res.portfolio);
      }
      renderModal();
    } catch (err) {
      mstate.submitting = false;
      mstate.execErr = err.message;
      mstate.permErr = Boolean(err.permissionError);
      renderModal();
    }
  }
}
