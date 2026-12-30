"use strict";

/* ---------- Assistant ---------- */
// The answers of a question of the assistant (ask_user), under its latest answer only: 🟢 recommended, 🟡 to check,
// 🔴 declining. A tap sends the answer as the next message; "own answer" puts the cursor into the input.
const CHOICE_MARK = { recommended: "🟢", check: "🟡", reject: "🔴", neutral: "" };
function choiceButtons(choices) {
  const pick = (e, text) => {       // a double tap must not answer twice: lock the group before the answer goes out
    e.currentTarget.closest(".choices").querySelectorAll("button").forEach((b) => { b.disabled = true; });
    sendChat(text);
  };
  const options = (choices.options || []).map((o) => h("button", { type: "button", class: `choice ${o.kind}`,
    onclick: (e) => pick(e, o.label) },
  CHOICE_MARK[o.kind] ? `${CHOICE_MARK[o.kind]} ${o.label}` : o.label,
  o.kind === "recommended" ? h("small", {}, ` · ${t("recommended")}`) : null));
  const own = h("button", { type: "button", class: "choice own", onclick: () => {
    const input = $("#chat-input");
    input.dataset.placeholder = input.dataset.placeholder || input.placeholder;
    input.placeholder = t("Your own answer …");
    input.focus();
  } }, `✏️ ${t("Own answer")}`);
  return h("div", { class: "choices", role: "group", "aria-label": choices.question || t("Answers") }, options, own);
}

// Prompt suggestions that fit the printers right now: shown in an empty chat, later behind "💡 Suggestions"
let chatIdeas = false;
function chatSuggestions() {
  const all = Object.values(S.states || {}).filter((s) => s.online);
  const busy = all.find((s) => ["printing", "paused"].includes(s.status));
  const idle = all.find((s) => s.motion && s.can_control !== false && !["printing", "paused", "busy"].includes(s.status));
  const lights = all.filter((s) => typeof s.light === "boolean");
  const out = [];
  if (busy) {
    out.push(t("How long until the print on {printer} is done?", { printer: busy.name }));
    if (busy.camera) out.push(t("How does the print on {printer} look on the camera?", { printer: busy.name }));
  }
  if (lights.length) out.push(lights.some((s) => s.light) ? t("Switch all lights off") : t("Switch all lights on"));
  if (idle) out.push(t("Home {printer}", { printer: idle.name }));
  out.push(t("Which filaments are loaded?"));
  if (idle) out.push(t("Preheat {printer} for PLA", { printer: idle.name }));
  out.push(t("What is in the print queue?"));
  return out.slice(0, 6);
}
function renderSuggest() {
  const ready = !!S.client.ai_ready;
  const show = ready && (!S.chat.length || chatIdeas);
  const toggle = $("#chat-ideas");
  toggle.hidden = !ready || !S.chat.length;
  toggle.setAttribute("aria-pressed", String(chatIdeas));
  $("#chat-suggest").hidden = !show;
  if (!show) return;
  $("#chat-suggest").replaceChildren(...chatSuggestions().map((text) => h("button", { type: "button", class: "suggest",
    onclick: (e) => {
      if (e.currentTarget.disabled) return;
      $("#chat-suggest").querySelectorAll("button").forEach((b) => { b.disabled = true; });
      chatIdeas = false;
      sendChat(text);
    } }, text)));
}
$("#chat-ideas").addEventListener("click", () => { chatIdeas = !chatIdeas; renderSuggest(); });

// Cards under an answer of the assistant. Setup cards (propose_printer_setup) are the setup assistant's: the access
// code goes from the card straight to /api/setup/printer and never into the chat. They stay usable under older answers.
const CHAT_SETUP = {};
function chatSetupCards(m) {
  return h("div", { class: "chat-cards" }, m.setup.map((f) => setupPrinterCard(f, { cards: CHAT_SETUP,
    rerender: renderChat, root: $("#chat-log") })));
}
// A GitHub draft (draft_issue): AMPI sends nothing; the user copies it, downloads the report and opens GitHub
function chatIssueCard(issue) {
  // without a clipboard, copyText selects this part: title and text, nothing else of the card
  const draft = h("div", { class: "setup-wide" }, h("div", { class: "setup-card-name" }, issue.title),
    h("pre", { class: "issue-body" }, issue.body));
  const text = `${issue.title}\n\n${issue.body}`;
  const copy = h("button", { type: "button", class: "primary", onclick: () => copyText(text, draft, copy, t("Copy text")) },
    t("Copy text"));
  return h("div", { class: "chat-cards" }, h("div", { class: "setup-card issue-card" },
    h("div", { class: "muted setup-wide" }, t("Draft for GitHub")), draft,
    h("div", { class: "row setup-wide" }, copy,
      issue.printer ? h("a", { class: "button ghost", href: `/api/printers/${encodeURIComponent(issue.printer)}/report`,
        download: "" }, t("Download anonymous report")) : null,
      h("a", { class: "button ghost", href: issue.url, target: "_blank", rel: "noopener noreferrer" }, t("Open GitHub"))),
    h("p", { class: "setup-small setup-wide" },
      t("AMPI sends nothing. Copy the text, open GitHub, paste it there and attach the report if you like."))));
}

function renderChat() {
  const log = $("#chat-log");
  renderAmpiChat();
  renderSuggest();
  if (!S.chat.length) {
    log.replaceChildren(h("div", { class: "chat-hello" }, ampiFigure("wave", 84),
      h("p", {}, t("Hi, I am Ampi. Ask me about your printers or let me do something, e.g. “How long until the print is done?” or “Pause the print”. I only carry out actions after you confirm them."))));
    return;
  }
  // Camera images the assistant looked at (look_at_camera) come with its answer; a tap opens the full image
  const pics = (m) => (m.images || []).map((name) => {
    const src = `/api/images/${encodeURIComponent(name)}`;
    return imageLink(src, t("Camera image"), "chat-image", h("img", { src, alt: t("Camera image"), loading: "lazy" }));
  });
  const last = S.chat[S.chat.length - 1];
  log.replaceChildren(...S.chat.map((m) => {
    const bubble = h("div", { class: `bubble ${m.role}` + (m.ok === false ? " failed" : "") }, m.text, pics(m),
      m.role === "assistant" && m.provider ? h("small", { class: "via" }, m.provider) : null);
    if (m.role !== "assistant") return bubble;
    const row = h("div", { class: "chat-row" }, ampiFigure(m.ok === false ? "bad" : "ok", 34, { face: true, label: false }), bubble);
    const cards = [m.setup && m.setup.length ? chatSetupCards(m) : null, m.issue ? chatIssueCard(m.issue) : null,
      ...(m.cards || []).map(extCard).filter(Boolean)];   // extension cards (ADR 0011): inactive ones are dropped by extCard
    // Only the latest answer keeps its buttons: once anything follows, the question is answered or overtaken
    const choices = m === last && m.choices ? choiceButtons(m.choices) : null;
    return choices || cards.some(Boolean) ? h("div", { class: "chat-ask" }, row, cards, choices) : row;
  }));
  if (S.tab === "assistant" || S.drawer) log.lastElementChild.scrollIntoView({ block: "end" });
}

/* The assistant on every tab: a round button opens the chat of the Assistant tab in a side panel (on a phone a
   sheet from below). It is the same chat – moved, not copied – so messages, confirmations and input stay one. */
const chatBox = $("#tab-assistant .chat");
function renderFab() {
  const on = !!S.client.ai_ready && S.tab !== "assistant";      // only with an AI that is really on
  const fab = $("#chat-fab");
  fab.hidden = !on || !!S.drawer;
  fab.querySelector(".dot").hidden = !(S.unread || S.pending.length);
  if (!on && S.drawer) closeDrawer();
}
function openDrawer() {
  $("#chat-drawer").append(chatBox);
  $("#chat-drawer").hidden = false;
  S.drawer = true;
  S.unread = false;
  renderFab();
  renderChat();
  $("#chat-input").focus();
}
function closeDrawer() {
  $("#tab-assistant").append(chatBox);
  $("#chat-drawer").hidden = true;
  S.drawer = false;
  renderFab();
}
$("#chat-fab").addEventListener("click", openDrawer);
$("#chat-drawer-close").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && S.drawer && !document.querySelector("dialog[open]")) closeDrawer();
});

// The server tells the seconds left, not a time: a clock that is off on this device changes nothing
const undoEntries = (list) => (list || []).map((u) => ({ ...u, until: Date.now() + u.left * 1000 }));
let undoTimer = 0;
function undoCards() {
  const now = Date.now();
  const open = S.undo.filter((u) => u.until > now);
  clearTimeout(undoTimer);           // the button goes when its time is up
  if (open.length) undoTimer = setTimeout(renderPending, Math.min(...open.map((u) => u.until)) - now + 500);
  return open.map((u) => h("div", { class: "pending-card undo-card" },
    h("span", {}, h("b", {}, t("Changed:")), " ", u.text),
    h("button", { class: "ghost", onclick: async (e) => {
      const button = e.currentTarget;
      button.disabled = true;          // one tap, one undo
      try {
        toast((await api(`/api/undo/${u.id}`, { method: "POST" })).message);
      } catch (err) {
        toast(err.message, "warn");
        button.disabled = false;       // e.g. AMPI was not reachable: try again
      }
    } }, t("Undo"))));
}

function renderPending() {
  $("#pending").replaceChildren(...undoCards(), ...S.pending.map((p) => h("div", { class: "pending-card" },
    h("span", {}, h("b", {}, t("Confirm:")), " ", p.description),
    h("div", { class: "row" },
      h("button", { class: "ghost", onclick: () => api(`/api/pending/${p.id}/reject`, { method: "POST" }).catch((e) => toast(e.message, "warn")) }, t("No")),
      h("button", { class: "primary", onclick: async () => {
        try {
          toast((await api(`/api/pending/${p.id}/confirm`, { method: "POST" })).message);
        } catch (e) {
          toast(e.message, "warn");
        }
      } }, t("Yes, do it"))))));
  if (S.pending.length > lastPendingCount && S.tab !== "assistant") toast(t("An action is waiting for your confirmation (Assistant)."), "warn");
  lastPendingCount = S.pending.length;
}

function resetChatPlaceholder() {     // after "own answer": back to the usual hint, however the turn ended
  const input = $("#chat-input");
  if (input.dataset.placeholder) input.placeholder = input.dataset.placeholder;
}
async function sendChat(text) {
  text = (text || "").trim();
  if (!text) return;
  resetChatPlaceholder();
  $("#chat-busy").hidden = false;
  renderAmpiChat();
  try {
    await api("/api/chat", { method: "POST", body: { text, speak: true } });
  } catch (e) {
    toast(e.message, "warn");
  } finally {
    $("#chat-busy").hidden = true;
    renderAmpiChat();
  }
}
$("#chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("#chat-input");
  const text = input.value;
  input.value = "";
  sendChat(text);
});
$("#chat-reset").addEventListener("click", () => {
  resetChatPlaceholder();
  api("/api/chat/reset", { method: "POST" }).catch((e) => toast(e.message, "warn"));
});
