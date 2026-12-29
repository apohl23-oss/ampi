"use strict";

/* ---------- The “?” help texts: one tooltip layer for the whole page ----------
   Every field of the settings has a small “?” button (see helpBits). Its text is read from its aria-controls span
   and shown in one fixed layer, because the tables and fieldsets would cut an absolutely placed tip off.
   Hover opens it after a moment and closes it 150 ms after the pointer left; click, tap, Enter and Space toggle it;
   Esc, a click outside, scrolling and resizing close it. One tip is open at a time. */
const tipLayer = h("div", { id: "tip-layer", role: "tooltip", "aria-hidden": "true" });
document.body.append(tipLayer);
const openTip = { btn: null, timer: 0 };       // the button whose tip is open, and the pending hover timer
function tipText(btn) {
  const span = document.getElementById(btn.getAttribute("aria-controls") || "");
  return span ? span.textContent : "";
}
function closeTip() {
  clearTimeout(openTip.timer);
  openTip.timer = 0;
  if (openTip.btn) openTip.btn.setAttribute("aria-expanded", "false");
  openTip.btn = null;
  tipLayer.setAttribute("aria-hidden", "true");
  tipLayer.textContent = "";
  tipLayer.classList.remove("show");
}
function placeTip() {
  const btn = openTip.btn;
  if (!btn) return;
  const r = btn.getBoundingClientRect();
  const pad = 8;
  const w = tipLayer.offsetWidth;
  const hgt = tipLayer.offsetHeight;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  let left = r.left + r.width / 2 - w / 2;
  left = Math.max(pad, Math.min(left, vw - w - pad));
  let top = r.bottom + 6;
  if (top + hgt > vh - pad) top = Math.max(pad, r.top - hgt - 6);   // no room below: above the button
  tipLayer.style.left = `${Math.round(left)}px`;
  tipLayer.style.top = `${Math.round(top)}px`;
}
function showTip(btn) {
  if (openTip.btn === btn && tipLayer.classList.contains("show")) return;
  closeTip();
  const text = tipText(btn);
  if (!text) return;
  openTip.btn = btn;
  tipLayer.textContent = text;
  tipLayer.classList.add("show");
  tipLayer.setAttribute("aria-hidden", "false");
  btn.setAttribute("aria-expanded", "true");
  placeTip();
}
// A hover opens the tip once the pointer rests on the button, a click at once
function hoverTip(btn, delay = 150) {
  if (openTip.btn === btn) return;
  clearTimeout(openTip.timer);
  openTip.timer = setTimeout(() => showTip(btn), delay);
}
function leaveTip(btn) {
  clearTimeout(openTip.timer);
  openTip.timer = 0;
  if (openTip.btn === btn) {
    openTip.timer = setTimeout(() => {
      openTip.timer = 0;
      if (openTip.btn === btn) closeTip();
    }, 150);
  }
}
document.addEventListener("mouseover", (e) => {
  const btn = e.target instanceof Element ? e.target.closest(".field-help") : null;
  if (btn && btn !== openTip.btn) hoverTip(btn);
});
document.addEventListener("mouseout", (e) => {
  const btn = e.target instanceof Element ? e.target.closest(".field-help") : null;
  if (btn) leaveTip(btn);
});
document.addEventListener("click", (e) => {
  const btn = e.target instanceof Element ? e.target.closest(".field-help") : null;
  if (btn) {
    e.preventDefault();
    if (openTip.btn === btn) closeTip();
    else showTip(btn);
    return;
  }
  if (openTip.btn) closeTip();                 // a click anywhere else closes the tip
});
document.addEventListener("keydown", (e) => {
  const btn = e.target instanceof Element ? e.target.closest(".field-help") : null;
  if (btn && (e.key === "Enter" || e.key === " ")) {   // same as the click, without the page scrolling
    e.preventDefault();
    if (openTip.btn === btn) closeTip();
    else showTip(btn);
    return;
  }
  if (openTip.btn) closeTip();                 // Tab away or Esc: both close the tip (the focus stays where it is)
});
window.addEventListener("scroll", () => { if (openTip.btn) closeTip(); }, true);
window.addEventListener("resize", () => { if (openTip.btn) closeTip(); });
