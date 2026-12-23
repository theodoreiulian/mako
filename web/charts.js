// Inline SVG charts. Text uses text colours; colour carries only the marks.
import { esc, eur, inTime, px, R, signedEur, title, when } from "/static/format.js";

const inner = (el) => { const c = getComputedStyle(el); return el.clientWidth - parseFloat(c.paddingLeft) - parseFloat(c.paddingRight); };
const tip = () => document.getElementById("tip");
// Tooltip rows are built with textContent: contract names come from outside.
function showTip(x, y, rows) {
  const t = tip();
  t.replaceChildren(...rows.map(([strong, rest]) => { const d = document.createElement("div"), b = document.createElement("b"), s = document.createElement("span"); b.textContent = strong; s.textContent = rest; d.append(b, s); return d; }));
  t.hidden = false;
  const r = t.getBoundingClientRect();
  t.style.left = `${Math.max(8, Math.min(innerWidth - r.width - 8, x + 14))}px`;
  t.style.top = `${y - r.height - 12 < 8 ? y + 16 : y - r.height - 12}px`;
}
const hideTip = () => { tip().hidden = true; };

function ticks(lo, hi, n = 4) {
  const raw = (hi - lo) / n, mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw);
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(+v.toFixed(6));
  return { out, d: step >= 1 ? (step % 1 ? 1 : 0) : 2 };
}

export function equityChart(el, pts, range) {
  if (pts.length < 2) { el.innerHTML = `<p class="chart-empty">The curve starts once the bot has been running for a few minutes.</p>`; return; }
  const W = Math.max(280, inner(el)), H = 240, L = 54, Rt = 64, T = 12, B = 24;
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
  let lo = Math.min(...ys), hi = Math.max(...ys);
  const pad = Math.max((hi - lo) * 0.12, hi * 0.004); lo -= pad; hi += pad;
  const X = (t) => L + ((t - xs[0]) / (xs.at(-1) - xs[0] || 1)) * (W - L - Rt), Y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
  const { out, d } = ticks(lo, hi);
  const line = pts.map((p, i) => `${i ? "L" : "M"}${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join("");
  const nX = Math.max(2, Math.min(6, Math.floor(W / 190))), span = xs.at(-1) - xs[0];
  const lab = (t) => new Date(t * 1000).toLocaleString("en-GB", span < 2 * 86400 ? { hour: "2-digit", minute: "2-digit" } : { day: "numeric", month: "short" });
  const xt = Array.from({ length: nX }, (_, i) => xs[0] + (span * i) / (nX - 1));
  const end = pts.at(-1);
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" tabindex="0" role="img" aria-label="Equity over ${esc(range)}: from ${eur(ys[0])} to ${eur(end[1])}, low ${eur(Math.min(...ys))}, high ${eur(Math.max(...ys))}">
    ${out.map((v) => `<line class="gl" x1="${L}" x2="${W - Rt}" y1="${Y(v)}" y2="${Y(v)}"/><text class="ax" x="${L - 8}" y="${Y(v) + 3.5}" text-anchor="end">${v.toFixed(d)}</text>`).join("")}
    ${xt.map((t, i) => `<text class="ax" x="${X(t)}" y="${H - 6}" text-anchor="${i === 0 ? "start" : i === nX - 1 ? "end" : "middle"}">${lab(t)}</text>`).join("")}
    <path class="area" d="${line}L${X(end[0])},${H - B}L${L},${H - B}Z"/><path class="ln" d="${line}"/>
    <circle class="end" cx="${X(end[0])}" cy="${Y(end[1])}" r="4"/><text class="lbl" x="${X(end[0]) + 9}" y="${Y(end[1]) + 4}">${end[1].toFixed(2)}</text>
    <g class="cross" hidden><line y1="${T}" y2="${H - B}"/><circle r="4"/></g></svg>`;
  const svg = el.firstElementChild, g = svg.querySelector(".cross");
  let cur = pts.length - 1;
  const at = (i) => {
    cur = Math.max(0, Math.min(pts.length - 1, i));
    const [t, v] = pts[cur], x = X(t), y = Y(v), r = svg.getBoundingClientRect();
    g.removeAttribute("hidden");
    g.firstElementChild.setAttribute("x1", x); g.firstElementChild.setAttribute("x2", x);
    g.lastElementChild.setAttribute("cx", x); g.lastElementChild.setAttribute("cy", y);
    showTip(r.left + x, r.top + y, [[eur(v), ""], [signedEur(v - ys[0]), "since the left edge"], ["", when(t)]]);
  };
  const off = () => { g.setAttribute("hidden", ""); hideTip(); };
  svg.addEventListener("pointermove", (e) => {
    const t = xs[0] + ((e.clientX - svg.getBoundingClientRect().left - L) / (W - L - Rt)) * span;
    let a = 0, b = xs.length - 1;
    while (b - a > 1) { const m = (a + b) >> 1; if (xs[m] < t) a = m; else b = m; }
    at(t - xs[a] < xs[b] - t ? a : b);
  });
  svg.addEventListener("pointerleave", off);
  svg.addEventListener("focus", () => at(cur));
  svg.addEventListener("blur", off);
  svg.addEventListener("keydown", (e) => { const k = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (k) { e.preventDefault(); at(cur + k * Math.max(1, Math.round(pts.length / 60))); } });
}

// Signed columns from a zero line, one hover target per column. items: [{v, tip: [[strong, rest], ...], name}]
function columns(el, items, { H, max = 24, labels = null, unit = null }) {
  const W = Math.max(200, inner(el)), L = unit ? 40 : 0, B = labels ? 18 : 4, T = 6, n = items.length;
  const hi = Math.max(0, ...items.map((i) => i.v)), lo = Math.min(0, ...items.map((i) => i.v)), span = hi - lo || 1;
  const Y = (v) => T + ((hi - v) / span) * (H - T - B), slot = (W - L) / Math.max(n, labels ? 7 : 24), w = Math.min(max, Math.max(2, slot - 2));
  const bar = (i, k) => {
    const x = L + slot * k + (slot - w) / 2, y0 = Y(0), y1 = Y(i.v), h = Math.abs(y1 - y0), r = Math.min(4, w / 2, h), s = i.v >= 0 ? 1 : -1;
    if (h < 0.75) return `<rect class="flat" x="${x}" y="${y0 - 1}" width="${w}" height="2"/>`;
    return `<path class="${s > 0 ? "pos" : "neg"}" d="M${x},${y0}V${y1 + s * r}Q${x},${y1} ${x + r},${y1}H${x + w - r}Q${x + w},${y1} ${x + w},${y1 + s * r}V${y0}Z"/>`;
  };
  const grid = unit ? ticks(lo, hi, 3).out.map((v) => `<line class="gl" x1="${L}" x2="${W}" y1="${Y(v)}" y2="${Y(v)}"/><text class="ax" x="${L - 8}" y="${Y(v) + 3.5}" text-anchor="end">${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v)}${unit}</text>`).join("") : "";
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="group">${grid}<line class="zero" x1="${L}" x2="${W}" y1="${Y(0)}" y2="${Y(0)}"/>
    ${items.map((i, k) => `<g class="col" tabindex="0" role="img" aria-label="${esc(i.name)}" data-k="${k}"><rect class="hit" x="${L + slot * k}" y="0" width="${slot}" height="${H}"/>${bar(i, k)}${labels ? `<text class="ax" x="${L + slot * (k + 0.5)}" y="${H - 4}" text-anchor="middle">${esc(labels[k])}</text>` : ""}</g>`).join("")}</svg>`;
  for (const g of el.querySelectorAll(".col")) {
    const on = () => { const r = g.getBoundingClientRect(); showTip(r.left + r.width / 2, r.top + 14, items[+g.dataset.k].tip); };
    g.addEventListener("pointerenter", on); g.addEventListener("focus", on);
    g.addEventListener("pointerleave", hideTip); g.addEventListener("blur", hideTip);
  }
}

export function dayBars(el, days) {
  if (!days.length) { el.innerHTML = `<p class="chart-empty">Daily results appear after the first day.</p>`; return; }
  const name = (d) => new Date(`${d.day}T12:00:00Z`).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
  columns(el, days.map((d) => ({ v: d.eur, name: `${name(d)}: ${signedEur(d.eur)}`, tip: [[signedEur(d.eur), ""], ["", name(d)]] })), { H: 84, labels: days.map((d) => name(d).slice(0, 2)) });
}

export function rBars(el, trades) {
  if (!el) return;
  const t = trades.filter((x) => x.r != null);
  if (!t.length) { el.innerHTML = `<p class="chart-empty">Needs a closed trade with a known stop.</p>`; return; }
  columns(el, t.map((x) => ({ v: x.r, name: `${x.display} ${x.side}: ${R(x.r)}`, tip: [[R(x.r), signedEur(x.net_eur)], [`${x.display} ${x.side}`, `held ${inTime(x.closed_at - x.opened_at)}`], ["", `${title(x.exit_reason)}, ${when(x.closed_at)}`]] })), { H: 170, unit: "R" });
}

// Stop (left) to target (right), whichever way the trade points: right is always good.
export function priceTrack(p) {
  const { stop_px: s, entry_px: e, mark_px: m } = p, sg = p.side === "long" ? 1 : -1;
  if (!s || !e || !m) return `<span class="muted">No stop set</span>`;
  const end = p.target_px || Math.max(sg * m, sg * e + Math.abs(e - s)) * sg;
  const lo = Math.min(sg * s, sg * m), hi = Math.max(sg * end, sg * m), f = (v) => 3 + ((sg * v - lo) / (hi - lo || 1)) * 194;
  const a = f(e), b = f(m), good = b >= a;
  return `<svg class="ptrack" viewBox="0 0 200 34" role="img" aria-label="Stop ${px(s)}, entry ${px(e)}, now ${px(m)}${p.target_px ? `, target ${px(p.target_px)}` : ", no target"}">
    <rect class="base" x="3" y="10" width="194" height="3"/><rect class="${good ? "pos" : "neg"}" x="${Math.min(a, b)}" y="10" width="${Math.max(0.5, Math.abs(b - a))}" height="3"/>
    <rect class="entry" x="${a - 0.75}" y="5" width="1.5" height="13"/><circle class="now ${good ? "pos" : "neg"}" cx="${b}" cy="11.5" r="4.5"/>
    <text class="ax" x="3" y="31">${px(s)}</text><text class="ax" x="197" y="31" text-anchor="end">${p.target_px ? px(p.target_px) : "no target"}</text></svg>`;
}
