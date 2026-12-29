"use strict";

/* ---------- Speech output ---------- */
const sayQueue = [];
let saying = false;
// Announcements this device did not play: switched off here (some devices stay silent on purpose, so only the
// button shows it), or blocked by the browser until the page is tapped (then a toast, and the last two minutes
// are played after the tap). Before, both went unnoticed: the server had announced, the device stayed silent.
const missedSay = { count: 0, reason: "", replay: [] };
const REPLAY_MS = 120000;
function renderSound() {
  const b = $("#sound-toggle");
  const n = missedSay.count;
  b.textContent = (S.sound ? t("Sound here: on") : t("Sound here: off")) + (n ? ` · ${n}` : "");
  b.setAttribute("aria-pressed", String(S.sound));
  b.setAttribute("aria-label", t("Mute or unmute announcements on this device"));
  b.classList.toggle("missed", n > 0);
  b.title = !n ? t("Mute or unmute announcements on this device. Which events are announced is set under Settings → Announcements & voice.")
    : missedSay.reason === "blocked" ? t("The browser blocked {n} announcement(s). Tap anywhere on the page to allow sound.", { n })
    : t("{n} announcement(s) were not played because “Sound here” is off on this device. Tap to switch them on.", { n });
}

function noteMissed(reason, m) {
  if (m.kind === "chat") return;              // a reply read aloud is in the chat anyway
  missedSay.count += 1;
  missedSay.reason = reason;
  if (reason === "blocked") {
    missedSay.replay.push({ m, at: Date.now() });
    // after the event's own toast, which shows the same text
    if (missedSay.replay.length === 1) {
      setTimeout(() => toast(t("The browser blocked an announcement. Tap anywhere on the page so AMPI may play sound."), "warn"), 5500);
    }
  }
  renderSound();
}
function clearMissed() {
  missedSay.count = 0;
  missedSay.reason = "";
  missedSay.replay = [];
  renderSound();
}
// The first tap or key after a blocked announcement allows sound: play what is still recent
function replayMissed() {
  if (missedSay.reason !== "blocked") return;
  const recent = missedSay.replay.filter((x) => Date.now() - x.at < REPLAY_MS).map((x) => x.m);
  clearMissed();
  if (!S.sound || !recent.length) return;
  unlockAudio();                               // inside the gesture, for iOS
  sayQueue.push(...recent);
  if (!saying) drainSay();
}
document.addEventListener("pointerdown", replayMissed, true);
document.addEventListener("keydown", replayMissed, true);
const SILENT_WAV = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=";
function unlockAudio() {
  // iOS only allows audio and speech after they were started once inside a tap.
  new Audio(SILENT_WAV).play().catch(() => {});
  if ("speechSynthesis" in window) {
    speechSynthesis.getVoices();
    speechSynthesis.speak(new SpeechSynthesisUtterance(""));
  }
}
$("#sound-toggle").addEventListener("click", () => {
  S.sound = !S.sound;
  localStorage.setItem("ampi-sound", S.sound ? "1" : "0");
  clearMissed();
  if (S.sound) {
    unlockAudio();
    toast(t("Sound is on here in this browser."));
  } else {
    sayQueue.length = 0;
    if ("speechSynthesis" in window) speechSynthesis.cancel();
  }
});

function speak(m) {
  if (!S.sound) return noteMissed("off", m);
  sayQueue.push(m);
  if (!saying) drainSay();
}
async function drainSay() {
  saying = true;
  while (sayQueue.length) {
    const m = sayQueue.shift();
    try {
      const played = m.audio ? await playAudio(m.audio) : await speakBrowser(m.text);
      if (played === "blocked") noteMissed("blocked", m);
    } catch (e) {
      console.warn("Announcement failed", e);
    }
  }
  saying = false;
}
function playAudio(url) {
  return new Promise((resolve) => {
    const a = new Audio(url);
    a.onended = () => resolve("ok");
    a.onerror = () => resolve("error");
    a.play().catch((e) => resolve(e && e.name === "NotAllowedError" ? "blocked" : "error"));
  });
}
/* Browser voice: chosen per device (every device has its own voices) and stored only there.
   Automatic choice: natural/neural voices first, then voices that run locally; network voices such as
   "Google Deutsch" last – they stream from a server and stutter or stop on longer texts. */
const VOICE_KEY = "ampi-voice";
function voiceScore(v) {
  const name = v.name || "";
  return (/natural|neural|premium|enhanced/i.test(name) ? 4 : 0) + (v.localService ? 2 : 0)
    - (/^google/i.test(name) ? 3 : 0) + (v.default ? 0.5 : 0);
}
function langVoices() {
  if (!("speechSynthesis" in window)) return [];
  return speechSynthesis.getVoices().filter((v) => (v.lang || "").toLowerCase().startsWith(I18N.lang))
    .sort((a, b) => voiceScore(b) - voiceScore(a));
}
function pickVoice() {
  const voices = langVoices();
  const wanted = localStorage.getItem(VOICE_KEY) || S.client.browser_voice || "";
  return voices.find((v) => v.name === wanted) || voices[0] || null;
}
async function speakBrowser(text) {
  if (!("speechSynthesis" in window) || !text) return "ok";
  // Sentence by sentence: long utterances stall or break off in several browsers
  const parts = String(text).match(/[^.!?]+[.!?]*\s*/g) || [String(text)];
  for (const part of parts) {
    if (await speakSentence(part.trim()) === "blocked") return "blocked";
  }
  return "ok";
}
function speakSentence(text) {
  return new Promise((resolve) => {
    if (!text) return resolve("ok");
    const u = new SpeechSynthesisUtterance(text);
    u.lang = I18N.lang === "de" ? "de-DE" : "en-US";
    const v = pickVoice();
    if (v) {
      u.voice = v;
      u.lang = v.lang;
    }
    u.onend = () => resolve("ok");
    u.onerror = (e) => resolve(e && e.error === "not-allowed" ? "blocked" : "error");
    speechSynthesis.speak(u);
    setTimeout(() => resolve("ok"), 30000);
  });
}

/* ---------- Microphone ---------- */
const mic = { active: false, rec: null, recognition: null };
$("#mic").addEventListener("click", () => (mic.active ? stopMic() : startMic()));

function setMic(mode) {
  const b = $("#mic");
  b.classList.toggle("recording", mode === "recording");
  b.classList.toggle("working", mode === "working");
}

async function startMic() {
  const provider = S.client.stt_provider || "browser";
  if (provider === "browser") {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) return toast(t("This browser has no speech recognition. Choose a server provider under Settings → Speech recognition."), "warn");
    const r = new SR();
    const lang = S.client.stt_language || I18N.lang;
    r.lang = lang.includes("-") ? lang : lang === "en" ? "en-US" : `${lang}-${lang.toUpperCase()}`;
    r.interimResults = false;
    r.onresult = (e) => handleSpoken(e.results[0][0].transcript);
    r.onerror = (e) => e.error !== "no-speech" && toast(t("Speech recognition: {error}", { error: e.error }), "warn");
    r.onend = () => {
      mic.active = false;
      mic.recognition = null;
      setMic("idle");
    };
    mic.recognition = r;
    mic.active = true;
    setMic("recording");
    r.start();
    return;
  }
  if (!window.isSecureContext || !navigator.mediaDevices) {
    return toast(t("The microphone only works over HTTPS or on localhost."), "warn");
  }
  // Create the audio context inside the tap: iOS keeps it suspended if it is created after an await.
  const ctx = new (window.AudioContext || window.webkitAudioContext)();
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
    await ctx.resume();
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    const rec = { stream, ctx, src, proc, chunks: [], spoke: false };
    const started = performance.now();
    let lastVoice = started;
    proc.onaudioprocess = (e) => {
      const data = e.inputBuffer.getChannelData(0);
      rec.chunks.push(new Float32Array(data));
      let sum = 0;
      for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
      const now = performance.now();
      if (Math.sqrt(sum / data.length) > 0.02) {
        rec.spoke = true;
        lastVoice = now;
      }
      // Stop automatically: pause after speaking, maximum length, or silence at the start
      if ((rec.spoke && now - lastVoice > 1600) || now - started > 30000 || (!rec.spoke && now - started > 8000)) stopMic();
    };
    src.connect(proc);
    proc.connect(ctx.destination);
    mic.rec = rec;
    mic.active = true;
    setMic("recording");
  } catch (e) {
    ctx.close().catch(() => {});
    toast(t("Microphone not available: {error}", { error: e.message }), "warn");
  }
}

async function stopMic() {
  mic.active = false;
  if (mic.recognition) {
    mic.recognition.stop();
    return;
  }
  const rec = mic.rec;
  if (!rec) return;
  mic.rec = null;
  rec.proc.onaudioprocess = null;
  rec.proc.disconnect();
  rec.src.disconnect();
  rec.stream.getTracks().forEach((x) => x.stop());
  const rate = rec.ctx.sampleRate;
  await rec.ctx.close();
  if (!rec.spoke) {
    setMic("idle");
    return toast(t("I didn't hear anything."));
  }
  setMic("working");
  try {
    const wav = encodeWav(downsample(mergeChunks(rec.chunks), rate, 16000), 16000);
    const r = await api("/api/stt", { method: "POST", body: new Blob([wav], { type: "audio/wav" }) });
    if (r.text) handleSpoken(r.text);
    else toast(t("I didn't understand that."));
  } catch (e) {
    toast(e.message, "warn");
  } finally {
    setMic("idle");
  }
}

function handleSpoken(text) {
  toast(t("Heard: “{text}”", { text }));
  sendChat(text);
}
function mergeChunks(chunks) {
  const out = new Float32Array(chunks.reduce((a, c) => a + c.length, 0));
  let o = 0;
  for (const c of chunks) {
    out.set(c, o);
    o += c.length;
  }
  return out;
}
function downsample(buf, from, to) {
  if (from === to) return buf;
  const ratio = from / to, len = Math.floor(buf.length / ratio), out = new Float32Array(len);
  for (let i = 0; i < len; i++) {
    const start = Math.floor(i * ratio), end = Math.min(buf.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j++) sum += buf[j];
    out[i] = sum / Math.max(1, end - start);
  }
  return out;
}
function encodeWav(samples, rate) {
  const buf = new ArrayBuffer(44 + samples.length * 2), v = new DataView(buf);
  const str = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  str(0, "RIFF"); v.setUint32(4, 36 + samples.length * 2, true); str(8, "WAVE"); str(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, "data");
  v.setUint32(40, samples.length * 2, true);
  let o = 44;
  for (const s of samples) {
    const c = Math.max(-1, Math.min(1, s));
    v.setInt16(o, c < 0 ? c * 0x8000 : c * 0x7fff, true);
    o += 2;
  }
  return buf;
}
