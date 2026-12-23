// Number, price and time formatting shared by the dashboard.
export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const nil = (x) => x == null || Number.isNaN(x);
const zero = (x, d) => Math.abs(x) < 0.5 * 10 ** -d;
export const eur = (x, d = 2) => (nil(x) ? "–" : `${x < 0 && !zero(x, d) ? "−" : ""}${Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d })} €`);
export const signedEur = (x) => (nil(x) ? "–" : `${x > 0 && !zero(x, 2) ? "+" : ""}${eur(x)}`);
export const pct = (f, d = 0, sign = false) => (nil(f) ? "–" : `${sign && f > 0 ? "+" : f < 0 ? "−" : ""}${Math.abs(f * 100).toFixed(d)}%`);
export const R = (x) => (nil(x) ? "–" : `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(2)}R`);
export const cls = (x) => (nil(x) || zero(x, 2) ? "" : x > 0 ? "up" : "down");
export const qty = (x) => (nil(x) ? "–" : String(+(+x).toFixed(4)));
export function px(x) {
  if (nil(x)) return "–";
  const a = Math.abs(x), d = a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 5 : 8;
  return x.toLocaleString("en-US", { minimumFractionDigits: Math.min(d, 2), maximumFractionDigits: d });
}
export const title = (s) => { const t = String(s ?? "").replace(/_/g, " "); return t.charAt(0).toUpperCase() + t.slice(1); };
export function inTime(sec) {
  if (nil(sec)) return "–";
  const s = Math.max(0, sec), d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m`;
}
export const until = (sec) => (sec <= 0 ? "now" : inTime(sec));
export const ago = (sec, bare = false) => { const t = sec < 60 ? `${Math.round(sec)}s` : inTime(sec); return bare ? t : `${t} ago`; };
export const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString("en-GB", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).replace(",", "") : "–");
