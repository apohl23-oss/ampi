"use strict";

/* ---------- Model choice ----------
   The models a provider offered ("Load models", or by itself for a ChatGPT plan), by provider id. They stay while
   the page is open, so drawing the settings again or saving them does not lose the list. */
const AI_MODELS = {};
const AI_MODELS_ASKED = new Set();        // a ChatGPT plan asked by itself once per page, not on every redraw
const modelLabel = (m) => {
  const name = m.name && m.name.toLowerCase() !== m.id.toLowerCase() ? `${m.name} · ${m.id}` : m.name || m.id;
  return m.running ? `${name} (${t("running")})` : name;
};
const modelOptions = (models) => models.map((m) => h("option", { value: m.id }, modelLabel(m)));

// A model name with the browser's suggestions and, once the models are loaded, a list to choose from next to it.
// A name that is not on the list (a new model, an OpenRouter route) can still be typed in.
function modelField(i, p, placeholder) {
  const models = AI_MODELS[p.id] || [];
  const pick = h("select", { class: "model-pick", "data-models-for": String(i), "data-pick": "1", hidden: !models.length,
    "aria-label": t("Choose a model from the list") }, h("option", { value: "" }, t("Choose from the list …")), modelOptions(models));
  pick.addEventListener("change", () => {
    const input = pick.closest(".field").querySelector("input");
    if (pick.value && input) input.value = pick.value;
    pick.value = "";
  });
  return field(t("Model"), `ai.providers.${i}.model`, "text", { list: `models-${i}`, placeholder, after: pick });
}

// The ChatGPT plan offers a short, fixed list: a real list to choose from, filled by itself once an account is chosen
function planModelField(i, p, signedIn) {
  const models = AI_MODELS[p.id] || [];
  const current = p.model || "";
  const options = [["", t("First model of the plan")], ...models.map((m) => [m.id, modelLabel(m)])];
  if (current && !models.some((m) => m.id === current)) options.push([current, current]);
  const box = field(t("Model"), `ai.providers.${i}.model`, "select", { options });
  box.querySelector("select").dataset.modelsFor = String(i);
  if (p.id && signedIn && !AI_MODELS[p.id] && !AI_MODELS_ASKED.has(p.id)) {
    AI_MODELS_ASKED.add(p.id);
    api(`/api/ai/models?provider=${encodeURIComponent(p.id)}`).then((list) => {
      AI_MODELS[p.id] = list;
      showModels(i, list);
    }, () => {});                         // not signed in on the server yet: "Load models" shows why
  }
  return box;
}

// Puts loaded models into a provider's fields: the suggestions, the list next to a text field, or the plan's list
// (keeping what is chosen there)
function showModels(i, models) {
  const list = $(`#models-${i}`);
  if (list) list.replaceChildren(...modelOptions(models));
  document.querySelectorAll(`#settings [data-models-for="${i}"]`).forEach((sel) => {
    if (sel.dataset.pick) {
      sel.replaceChildren(h("option", { value: "" }, t("Choose from the list …")), ...modelOptions(models));
      sel.hidden = !models.length;
      return;
    }
    const value = sel.value;
    const options = [["", t("First model of the plan")], ...models.map((m) => [m.id, modelLabel(m)])];
    if (value && !models.some((m) => m.id === value)) options.push([value, value]);
    sel.replaceChildren(...options.map(([v, l]) => h("option", { value: v, selected: v === value }, l)));
  });
}

// New providers only get their id when saved, so save first and then look them up by index.
async function loadModels(i) {
  if (!(await saveSettings(true))) return;
  const out = $(`#ai-result-${i}`);
  out.textContent = t("Loading …");
  try {
    const id = S.config.ai.providers[i].id;
    const models = await api(`/api/ai/models?provider=${encodeURIComponent(id)}`);
    AI_MODELS[id] = models;
    showModels(i, models);
    out.textContent = t("{count} models – pick one in the “Model” field.", { count: models.length });
  } catch (e) {
    out.textContent = e.message;
  }
}

async function testAI(i) {
  if (!(await saveSettings(true))) return;
  const out = $(`#ai-result-${i}`);
  out.textContent = t("Testing … (switching models can take a while)");
  try {
    const id = S.config.ai.providers[i].id;
    const r = await api(`/api/ai/test?provider=${encodeURIComponent(id)}`, { method: "POST" });
    out.textContent = t("{model}: “{reply}” after {seconds} s", { model: r.model, reply: r.reply, seconds: r.seconds });
  } catch (e) {
    out.textContent = e.message;
  }
}

async function loadVoices() {
  if (!(await saveSettings(true))) return;
  const out = $("#tts-result");
  out.textContent = t("Loading …");
  try {
    const voices = await api("/api/tts/voices");
    $("#eleven-voices").replaceChildren(...voices.map((v) => h("option", { value: v.id }, v.name)));
    out.textContent = t("{count} voices – pick one in the “Voice” field.", { count: voices.length });
  } catch (e) {
    out.textContent = e.message;
  }
}

async function testTTS() {
  if (!(await saveSettings(true))) return;
  const out = $("#tts-result");
  out.textContent = t("Generating …");
  try {
    const res = await api("/api/tts", { method: "POST", body: {}, raw: true });
    if ((res.headers.get("content-type") || "").includes("json")) {
      const d = await res.json();
      out.textContent = t("Browser voice");
      await speakBrowser(d.text);
    } else {
      const url = URL.createObjectURL(await res.blob());
      out.textContent = t("Playing …");
      await playAudio(url);
      URL.revokeObjectURL(url);
    }
    out.textContent = t("Done.");
  } catch (e) {
    out.textContent = e.message;
  }
}
