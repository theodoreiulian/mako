// Shared beginner-friendly (?) explainer popover system across Remora pages.

const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const TERMS = {};
let initialized = false;
let popoverEl = null;
let pinnedBtn = null;
let hideTimer = null;

function ensurePopover() {
  if (popoverEl && popoverEl.isConnected) return popoverEl;
  popoverEl = document.getElementById("remoraHelpPopover");
  if (!popoverEl) {
    popoverEl = document.createElement("div");
    popoverEl.id = "remoraHelpPopover";
    popoverEl.className = "rm-popover";
    popoverEl.setAttribute("role", "tooltip");
    popoverEl.hidden = true;
    popoverEl.innerHTML = `<div class="rm-pop-title"></div><p class="rm-pop-body"></p><div class="rm-pop-tip" hidden></div>`;
    document.body.appendChild(popoverEl);
  }
  return popoverEl;
}

function showHelp(btn, pin = false) {
  clearTimeout(hideTimer);
  const item = TERMS[btn.dataset.help];
  if (!item) return;
  const pop = ensurePopover();

  if (pin) {
    if (pinnedBtn === btn) {
      hideHelp(true);
      return;
    }
    if (pinnedBtn) pinnedBtn.classList.remove("active");
    pinnedBtn = btn;
    btn.classList.add("active");
  }

  pop.querySelector(".rm-pop-title").textContent = item.title || "";
  pop.querySelector(".rm-pop-body").textContent = item.body || "";
  const tipEl = pop.querySelector(".rm-pop-tip");
  if (item.tip) {
    tipEl.textContent = item.tip;
    tipEl.hidden = false;
  } else {
    tipEl.hidden = true;
  }

  pop.hidden = false;
  pop.classList.add("show");

  const r = btn.getBoundingClientRect();
  const pw = pop.offsetWidth || 280;
  const ph = pop.offsetHeight || 96;
  const left = Math.max(12, Math.min(window.innerWidth - pw - 12, r.left + r.width / 2 - pw / 2));
  let top = r.bottom + 8;
  if (top + ph > window.innerHeight - 12 && r.top - ph - 8 > 12) {
    top = r.top - ph - 8;
  }
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
}

function hideHelp(force = false) {
  if (pinnedBtn && !force) return;
  if (pinnedBtn) {
    pinnedBtn.classList.remove("active");
    pinnedBtn = null;
  }
  if (popoverEl) {
    popoverEl.classList.remove("show");
    popoverEl.hidden = true;
  }
}

export function registerHelpTerms(termsObj = {}) {
  Object.assign(TERMS, termsObj);
}

export function helpBtn(key) {
  const title = TERMS[key]?.title || key;
  return `<button type="button" class="help-btn" data-help="${esc(key)}" aria-label="Explain ${esc(title)}">?</button>`;
}

export function initHelpSystem() {
  ensurePopover();
  if (initialized) return;
  initialized = true;

  document.addEventListener("mouseover", (e) => {
    const btn = e.target.closest?.(".help-btn[data-help]");
    if (btn && !pinnedBtn) showHelp(btn, false);
  });
  document.addEventListener("mouseout", (e) => {
    const btn = e.target.closest?.(".help-btn[data-help]");
    if (btn && !pinnedBtn) {
      hideTimer = setTimeout(() => hideHelp(false), 120);
    }
  });
  document.addEventListener("focusin", (e) => {
    const btn = e.target.closest?.(".help-btn[data-help]");
    if (btn && !pinnedBtn) showHelp(btn, false);
  });
  document.addEventListener("focusout", (e) => {
    const btn = e.target.closest?.(".help-btn[data-help]");
    if (btn && !pinnedBtn) {
      hideTimer = setTimeout(() => hideHelp(false), 120);
    }
  });
  document.addEventListener(
    "click",
    (e) => {
      const btn = e.target.closest?.(".help-btn[data-help]");
      if (btn) {
        e.preventDefault();
        e.stopPropagation();
        showHelp(btn, true);
        return;
      }
      if (!e.target.closest?.("#remoraHelpPopover")) {
        hideHelp(true);
      }
    },
    true
  );
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hideHelp(true);
  });
  window.addEventListener("scroll", () => {
    if (pinnedBtn && !pinnedBtn.isConnected) hideHelp(true);
  });
}
