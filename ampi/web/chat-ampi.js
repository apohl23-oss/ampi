"use strict";

/* ---------- Ampi, the little helper ----------
   One figure for two jobs: it leads through the setup assistant and it is the face of the AI assistant (chat, the
   round button, the side panel). Drawn from AMPI's logo, the three lamps of a printer's signal tower: the lit lamp,
   the eyes and the mouth show the mood – wave and ok green, think and warn yellow, bad red. */
const AMPI_LIT = { red: "#ff4b3e", yellow: "#ffb21a", green: "#5cff4e" };
const AMPI_DIM = { red: "#3d1a17", yellow: "#3a2e12", green: "#173a1a" };
const AMPI_MOUTH = { wave: "M61 49 Q70 56 79 49", ok: "M61 49 Q70 56 79 49", think: "M66 51 L74 51",
  warn: "M62 51 L78 51", bad: "M61 54 Q70 47 79 54" };
const AMPI_ARM = { fill: "none", stroke: "#5b646c", "stroke-width": 8, "stroke-linecap": "round" };

function ampiLabel(mood) {
  return { wave: t("Ampi waves"), ok: t("Ampi: all good"), think: t("Ampi is thinking"),
    warn: t("Ampi needs you for a moment"), bad: t("Ampi: something is wrong here") }[mood];
}

// face: only the head (chat, round button); label false: next to a text that already says what it shows
function ampiFigure(mood = "wave", size = 140, { face = false, label = true } = {}) {
  if (!AMPI_MOUTH[mood]) mood = "wave";
  const lamp = mood === "bad" ? "red" : mood === "warn" || mood === "think" ? "yellow" : "green";
  const glow = AMPI_LIT[lamp];
  const lampY = { red: 84, yellow: 116, green: 148 }[lamp];
  const think = mood === "think", wave = mood === "wave";
  const parts = [];
  if (!face) {
    parts.push(sv("ellipse", { cx: 70, cy: 212, rx: 48, ry: 8, fill: glow, opacity: 0.3 }),
      sv("path", { d: "M30 100 Q8 108 12 132", ...AMPI_ARM }), sv("circle", { cx: 12, cy: 134, r: 7, fill: "#8c9891" }),
      sv("g", { class: wave ? "ampi-arm waving" : "ampi-arm" },
        sv("path", { d: wave ? "M110 96 Q134 84 130 58" : "M110 100 Q132 108 128 132", ...AMPI_ARM }),
        sv("circle", { cx: wave ? 130 : 128, cy: wave ? 54 : 134, r: 7, fill: "#8c9891" })),
      sv("rect", { x: 54, y: 168, width: 32, height: 12, fill: "#3a4046" }),
      sv("polygon", { points: "54,180 86,180 81,192 59,192", fill: "#c39a3f", stroke: "#6e4e15", "stroke-width": 1.5 }),
      sv("polygon", { points: "59,192 81,192 70,207", fill: "#e7c56a", stroke: "#6e4e15", "stroke-width": 1.5 }));
  }
  parts.push(sv("rect", { x: 26, y: 12, width: 88, height: 160, rx: 26, fill: "#262b30", stroke: "#5b646c", "stroke-width": 3 }),
    sv("rect", { x: 38, y: 22, width: 64, height: 36, rx: 14, fill: "#0d100e", stroke: "#3b4249", "stroke-width": 2 }),
    sv("g", { class: "ampi-eyes" },
      sv("ellipse", { cx: 57, cy: think ? 36 : 40, rx: 5, ry: think ? 4 : 6, fill: glow }),
      sv("ellipse", { cx: 83, cy: think ? 36 : 40, rx: 5, ry: think ? 4 : 6, fill: glow })),
    sv("path", { d: AMPI_MOUTH[mood], fill: "none", stroke: glow, "stroke-width": 2.6, "stroke-linecap": "round" }));
  if (!face) {
    parts.push(sv("circle", { cx: 70, cy: lampY, r: 23, fill: glow, opacity: 0.2, class: "ampi-halo" }));
    for (const [name, y] of [["red", 84], ["yellow", 116], ["green", 148]]) {
      parts.push(sv("circle", { cx: 70, cy: y, r: 17, fill: "#121513" }),
        sv("circle", { cx: 70, cy: y, r: 12, fill: name === lamp ? AMPI_LIT[name] : AMPI_DIM[name],
          class: name === lamp ? "ampi-lit" : null }));
    }
    parts.push(sv("circle", { cx: 66, cy: lampY - 4, r: 3, fill: "#ffffff", opacity: 0.55 }));
  }
  const box = face ? [24, 8, 92, 56] : [0, 0, 140, 224];
  return sv("svg", { viewBox: box.join(" "), width: size, height: Math.round((size * box[3]) / box[2]),
    class: `ampi-fig ${mood}${face ? " face" : ""}`, focusable: "false", role: label ? "img" : null,
    "aria-label": label ? ampiLabel(mood) : null, "aria-hidden": label ? null : "true" }, ...parts);
}

// Ampi in the chat: thinking while an answer is on its way, unhappy after a failed one, content otherwise
function chatMood() {
  if (!$("#chat-busy").hidden) return "think";
  const last = S.chat[S.chat.length - 1];
  return last && last.role === "assistant" && last.ok === false ? "bad" : "ok";
}
function renderAmpiChat() {
  $("#drawer-ampi").replaceChildren(ampiFigure(chatMood(), 40, { face: true }));
}
$("#chat-ampi").replaceChildren(ampiFigure("think", 34, { face: true, label: false }));
$("#chat-fab .fab-face").replaceChildren(ampiFigure("ok", 44, { face: true, label: false }));
