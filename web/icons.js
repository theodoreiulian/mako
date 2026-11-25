// Minimal 16x16 inline SVG vector icons (no emojis or symbol glyphs).

const PATHS = {
  bolt: `<path d="M9.2 1.5 3.5 9h4.3l-1 5.5L12.5 7H8.2l1-5.5Z"/>`,
  warn: `<path d="M8 2.2 14.2 13H1.8L8 2.2Z"/><path d="M8 6.2v3.2"/><circle cx="8" cy="11.3" r="0.65" fill="currentColor" stroke="none"/>`,
  gear: `<circle cx="8" cy="8" r="2.2"/><path d="M8 1.8v1.6M8 12.6v1.6M1.8 8h1.6M12.6 8h1.6M3.6 3.6l1.1 1.1M11.3 11.3l1.1 1.1M12.4 3.6l-1.1 1.1M4.7 11.3l-1.1 1.1"/>`,
  spark: `<path d="M8 1.8 9.6 6.4 14.2 8 9.6 9.6 8 14.2 6.4 9.6 1.8 8 6.4 6.4 8 1.8Z"/>`,
  star: `<path d="m8 2 1.8 3.7 4.1.6-3 2.9.7 4.1L8 11.4l-3.6 1.9.7-4.1-3-2.9 4.1-.6L8 2Z"/>`,
  refresh: `<path d="M13.2 8A5.2 5.2 0 1 1 11.6 4.3"/><path d="M13.2 2.4v2.8h-2.8"/>`,
  check: `<path d="M3 8.4 6.3 11.7 13 4.5"/>`,
  close: `<path d="M4 4l8 8M12 4l-8 8"/>`,
  moveV: `<path d="M8 2.2v11.6M5.5 4.7 8 2.2l2.5 2.5M5.5 11.3 8 13.8l2.5-2.5"/>`,
  chevron: `<path d="M4.5 6.2 8 9.8l3.5-3.6"/>`,
  arrowUpRight: `<path d="M5.5 10.5 11 5M6.5 5H11v4.5"/>`,
};

export function icon(name, cls = "") {
  const body = PATHS[name];
  if (!body) return "";
  const extra = cls ? ` ${cls}` : "";
  return `<svg class="ico${extra}" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="square" stroke-linejoin="miter" aria-hidden="true">${body}</svg>`;
}
