// realtime-transcribe browser demo.
//
// Captures the microphone at 16 kHz, sends it to the WebSocket service as hex encoded
// Int16 PCM, and shows partial and final transcripts. A silence gauge shows how long
// you have been quiet, so you can watch the turn model commit before the timer limit.
//
// Open this page with ?demo to run a scripted session with no microphone or service.

"use strict";

// ── Settings ───────────────────────────────────────────────────────────────
const SAMPLE_RATE = 16000;
const SPEECH_RMS = 0.01;      // same default as the service's RMS_THRESHOLD
const SILENCE_LIMIT_MS = 1500; // the service's SILENCE_MS default (hard limit)
const TURN_CHECK_MS = 300;     // the service's TURN_DEBOUNCE_MS default
const STORE_KEY = "realtime-transcribe";

const params = new URLSearchParams(location.search);

// Opened from your own machine, or hosted somewhere (like Vercel)?
const ON_LOCALHOST = ["localhost", "127.0.0.1", "[::1]", ""].includes(location.hostname);

// A hosted page has no service next to it, so it opens in demo mode. ?live opens the real mode
// (it then looks for a service on the visitor's own machine, or at ?ws=).
const DEMO = params.has("demo") || (!ON_LOCALHOST && !params.has("live") && !params.has("ws"));

const DEFAULT_WS_URL =
  params.get("ws") ||
  (ON_LOCALHOST
    ? `${location.protocol === "https:" ? "wss" : "ws"}://${location.hostname || "localhost"}:8765`
    : "ws://localhost:8765");

// ── Elements ───────────────────────────────────────────────────────────────
const $ = (id) => document.getElementById(id);
const el = {
  mic: $("mic"), micWrap: document.querySelector(".mic-wrap"), ring: $("ring"),
  iconMic: $("icon-mic"), iconStop: $("icon-stop"), hint: $("hint"),
  status: $("status"), statusText: $("status-text"),
  modeLive: $("mode-live"), modeDemo: $("mode-demo"),
  language: $("language"), context: $("context"), wsUrl: $("ws-url"),
  log: $("log"), empty: $("empty"), copy: $("copy"), clear: $("clear"),
  gaugeFill: $("gauge-fill"), gaugeRead: $("gauge-read"),
  tickTurn: $("tick-turn"), tickLimit: $("tick-limit"),
  statTurns: $("stat-turns"), statAvg: $("stat-avg"), statLimit: $("stat-limit"),
};

// ── State ──────────────────────────────────────────────────────────────────
const state = {
  recording: false,
  ws: null, audioCtx: null, worklet: null, stream: null, analyser: null,
  lastSpeechAt: 0,        // performance.now() of the last loud moment
  silenceFrozenMs: null,  // gauge value frozen when a turn commits
  stopping: false,        // true after we sent "end", so the next final is a flush
  partialEl: null,
  turns: [],              // { text, delayMs | null, at }
  demoTimer: null,
  service: "unknown",     // "unknown" | "online" | "offline", from the health check
};

// ── Small helpers ──────────────────────────────────────────────────────────
function store(key, value) {
  try {
    if (value === undefined) return JSON.parse(localStorage.getItem(STORE_KEY) || "{}")[key];
    const all = JSON.parse(localStorage.getItem(STORE_KEY) || "{}");
    localStorage.setItem(STORE_KEY, JSON.stringify({ ...all, [key]: value }));
  } catch { /* storage blocked: settings just won't persist */ }
}

function setStatus(text, kind = "idle") {
  el.statusText.textContent = text;
  el.status.dataset.state = kind;
}

/** Shows help or an error under the mic. Pass null to restore the default hint. */
function setNotice(text) {
  el.hint.classList.toggle("error", !!text);
  if (text) el.hint.textContent = text;
  else el.hint.innerHTML = state.recording ? "Listening. Pause to commit a turn." : DEMO ? "Demo mode. Scripted text, no microphone or service." : "Press <kbd>Space</kbd> or click to start";
}

/** This page's address with demo mode on or off, keeping any other settings such as ?ws=. */
function modeHref(demo) {
  const p = new URLSearchParams(location.search);
  p.delete("demo");
  p.delete("live");
  if (demo) p.set("demo", "");
  else if (!ON_LOCALHOST) p.set("live", ""); // on a hosted page, plain "/" means demo
  const query = p.toString().replace(/\b(demo|live)=(&|$)/g, "$1$2");
  return location.pathname + (query ? "?" + query : "");
}

function fmtSeconds(ms) { return (ms / 1000).toFixed(2) + " s"; }
function fmtClock(d) { return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }); }

const HEX = Array.from({ length: 256 }, (_, i) => i.toString(16).padStart(2, "0"));
/** Float32 samples in [-1, 1] to the hex encoded little-endian Int16 PCM the service expects. */
function floatsToHex(floats) {
  const int16 = new Int16Array(floats.length);
  for (let i = 0; i < floats.length; i++) {
    int16[i] = Math.max(-32768, Math.min(32767, Math.round(floats[i] * 32768)));
  }
  const bytes = new Uint8Array(int16.buffer);
  const out = new Array(bytes.length);
  for (let i = 0; i < bytes.length; i++) out[i] = HEX[bytes[i]];
  return out.join("");
}

// ── Empty state and service check ──────────────────────────────────────────
function node(tag, className, text) {
  const n = document.createElement(tag);
  if (className) n.className = className;
  if (text) n.textContent = text;
  return n;
}

/** What the transcript area says before the first turn. It depends on the mode and on whether the service answers. */
function renderEmpty() {
  const box = el.empty;
  box.replaceChildren();

  if (DEMO) {
    box.append(node("p", "empty-title", "Press the mic to run the demo"));
    const note = node("p", "note", "Scripted text, no microphone or service. ");
    const back = node("a", "", "Switch to Live");
    back.href = modeHref(false);
    note.append(back, ".");
    box.append(note);
    return;
  }

  if (state.service === "online") {
    box.append(node("p", "empty-title", "Ready when you are"));
    box.append(node("p", "note", "Press the mic and speak. Pause, and watch the turn commit before the timer runs out."));
    return;
  }

  if (state.service === "offline") {
    box.append(node("p", "empty-title", "The service isn't running"));
    const steps = node("ol");
    const first = node("li", "", ON_LOCALHOST ? "Start it with " : "Clone the repo, then run ");
    first.append(node("code", "", "make dev"));
    if (!ON_LOCALHOST) {
      const repo = node("a", "", "GitHub repo");
      repo.href = "https://github.com/Umer-2612/realtime-transcribe";
      repo.target = "_blank";
      repo.rel = "noopener noreferrer";
      first.append(document.createTextNode(" ("), repo, document.createTextNode(")"));
    }
    steps.append(first, node("li", "", "Press the mic and speak"));
    box.append(steps);
    const note = node("p", "note", "Looking for ");
    note.append(node("code", "", el.wsUrl.value.trim() || "(no address)"), document.createTextNode(". Change it under Connection. No service? "));
    const demo = node("a", "", "Try the demo");
    demo.href = modeHref(true);
    note.append(demo, ".");
    box.append(note);
    return;
  }

  box.append(node("p", "empty-title", "Checking the service"));
}

/** The health endpoint lives on the same host and port as the WebSocket. */
function healthUrl(wsUrl) {
  try {
    const u = new URL(wsUrl);
    u.protocol = u.protocol === "wss:" ? "https:" : "http:";
    u.pathname = "/health";
    u.search = u.hash = "";
    return u.toString();
  } catch { return null; }
}

function applyServiceState() {
  const online = state.service === "online";
  setStatus(online ? "Service online" : "Service offline", online ? "ready" : "idle");
  if (online && el.hint.classList.contains("error")) setNotice(null);
  renderEmpty();
}

/** Pings the service. no-cors is enough: a reply means it is up, a refused connection means it is down. */
async function probe() {
  if (DEMO) return;
  const url = healthUrl(el.wsUrl.value.trim());
  let online = false;
  if (url) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 2000);
    try { await fetch(url, { mode: "no-cors", cache: "no-store", signal: ctl.signal }); online = true; } catch { /* offline */ }
    clearTimeout(timer);
  }
  const next = online ? "online" : "offline";
  if (next === state.service) return;
  state.service = next;
  if (state.recording || el.status.dataset.state === "connecting") return; // do not fight a live session
  applyServiceState();
}

// ── Transcript ─────────────────────────────────────────────────────────────
function showLog() {
  el.empty.hidden = state.turns.length > 0 || !!state.partialEl;
  el.copy.disabled = el.clear.disabled = state.turns.length === 0;
}

function addTurnEl(text, partial) {
  const turn = document.createElement("div");
  turn.className = "turn" + (partial ? " partial" : "");
  const t = document.createElement("div");
  t.className = "turn-text";
  t.textContent = text;
  turn.append(t);
  el.log.append(turn);
  return turn;
}

function onPartial(text) {
  text = (text || "").trim();
  if (!text) return;
  state.silenceFrozenMs = null;
  if (!state.partialEl) state.partialEl = addTurnEl(text, true);
  else state.partialEl.querySelector(".turn-text").textContent = text;
  showLog();
  el.log.scrollTop = el.log.scrollHeight;
}

function onFinal(text, delayOverrideMs) {
  text = (text || "").trim();
  if (!text) return;

  // A normal commit: measure how long you had been quiet. A flush on stop has no pause to measure.
  let delayMs = null;
  if (!state.stopping) {
    delayMs = delayOverrideMs ?? (state.lastSpeechAt ? performance.now() - state.lastSpeechAt : null);
    if (delayMs !== null) state.silenceFrozenMs = delayMs;
  }

  const turn = state.partialEl || addTurnEl(text, true);
  state.partialEl = null;
  turn.classList.remove("partial");
  turn.querySelector(".turn-text").textContent = text;

  const meta = document.createElement("div");
  meta.className = "turn-meta";
  const time = document.createElement("span");
  time.textContent = fmtClock(new Date());
  meta.append(time);
  const why = document.createElement("span");
  if (delayMs === null) {
    why.textContent = "flushed on stop";
  } else {
    const early = delayMs < SILENCE_LIMIT_MS;
    why.className = "chip" + (early ? "" : " slow");
    why.textContent = early
      ? `committed ${fmtSeconds(delayMs)} after silence, ${fmtSeconds(SILENCE_LIMIT_MS - delayMs)} before the timer`
      : `committed ${fmtSeconds(delayMs)} after silence (timer limit)`;
  }
  meta.append(why);
  turn.append(meta);

  state.turns.push({ text, delayMs, at: new Date() });
  updateStats();
  showLog();
  el.log.scrollTop = el.log.scrollHeight;
}

function updateStats() {
  const measured = state.turns.filter((t) => t.delayMs !== null);
  el.statTurns.textContent = String(state.turns.length);
  el.statAvg.textContent = measured.length
    ? fmtSeconds(measured.reduce((s, t) => s + t.delayMs, 0) / measured.length)
    : "n/a";
}

function clearTranscript() {
  state.turns = [];
  state.partialEl = null;
  state.silenceFrozenMs = null;
  el.log.querySelectorAll(".turn").forEach((n) => n.remove());
  updateStats();
  showLog();
}

async function copyTranscript() {
  const text = state.turns.map((t) => t.text).join("\n");
  try {
    await navigator.clipboard.writeText(text);
    el.copy.textContent = "Copied";
  } catch {
    el.copy.textContent = "Copy failed";
  }
  setTimeout(() => { el.copy.textContent = "Copy"; }, 1400);
}

// ── Service messages ───────────────────────────────────────────────────────
function handleMessage(msg) {
  switch (msg.type) {
    case "partial": onPartial(msg.text); break;
    case "final": onFinal(msg.text, msg.delayMs); break;
    case "timeout": setStatus("Session timed out", "error"); stop(); break;
    case "error": setStatus("Service error", "error"); setNotice(msg.message ?? "The service reported an error."); break;
    default: break; // "ready" is handled while connecting
  }
}

function connect(url) {
  return new Promise((resolve, reject) => {
    let opened = false;
    let ws;
    try { ws = new WebSocket(url); } catch (e) { reject(new Error(`Invalid WebSocket URL: ${url}`)); return; }
    state.ws = ws;

    ws.onmessage = (e) => {
      let msg;
      try { msg = JSON.parse(e.data); } catch { return; }
      if (msg.type === "ready") {
        opened = true;
        ws.send(JSON.stringify({ type: "start", language: el.language.value, prev_line: el.context.value.trim() }));
        resolve();
      } else {
        handleMessage(msg);
      }
    };
    ws.onerror = () => { if (!opened) reject(new Error(`Can't reach ${url}. Start the service with "make dev".`)); };
    ws.onclose = () => { if (opened && state.recording) { setStatus("Disconnected", "error"); setNotice("The service closed the connection."); stop(false); } };
  });
}

function sendContext() {
  if (state.ws?.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify({ type: "context", prev_line: el.context.value.trim() }));
  }
}

// ── Microphone ─────────────────────────────────────────────────────────────
async function startAudio() {
  state.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  state.audioCtx = new AudioContext({ sampleRate: SAMPLE_RATE });
  if (state.audioCtx.state === "suspended") await state.audioCtx.resume();
  await state.audioCtx.audioWorklet.addModule("./worklet.js");

  const source = state.audioCtx.createMediaStreamSource(state.stream);
  state.worklet = new AudioWorkletNode(state.audioCtx, "mic-processor");
  state.analyser = state.audioCtx.createAnalyser();
  state.analyser.fftSize = 512;

  // The worklet output goes to a muted gain node so the graph runs without echoing the mic.
  const mute = state.audioCtx.createGain();
  mute.gain.value = 0;
  source.connect(state.worklet);
  source.connect(state.analyser);
  state.worklet.connect(mute);
  mute.connect(state.audioCtx.destination);

  state.worklet.port.onmessage = (e) => {
    if (!state.recording || state.ws?.readyState !== WebSocket.OPEN) return;
    state.ws.send(JSON.stringify({ type: "audio", data: floatsToHex(e.data) }));
  };
}

function stopAudio() {
  state.worklet?.disconnect();
  state.worklet = null;
  state.analyser = null;
  state.audioCtx?.close();
  state.audioCtx = null;
  state.stream?.getTracks().forEach((t) => t.stop());
  state.stream = null;
}

// ── Level meter and silence gauge ──────────────────────────────────────────
const levelBuf = new Float32Array(512);
function frame() {
  if (!state.recording) return;
  let level = 0;
  if (state.analyser) {
    state.analyser.getFloatTimeDomainData(levelBuf);
    let sum = 0;
    for (let i = 0; i < levelBuf.length; i++) sum += levelBuf[i] * levelBuf[i];
    level = Math.sqrt(sum / levelBuf.length);
    if (level > SPEECH_RMS) { state.lastSpeechAt = performance.now(); state.silenceFrozenMs = null; }
  }
  el.ring.style.setProperty("--level", Math.min(1, level * 8).toFixed(3));
  drawGauge();
  requestAnimationFrame(frame);
}

function drawGauge() {
  let ms = 0;
  if (state.silenceFrozenMs !== null) ms = state.silenceFrozenMs;
  else if (state.lastSpeechAt && state.recording) ms = performance.now() - state.lastSpeechAt;
  const over = ms > SILENCE_LIMIT_MS;
  el.gaugeFill.style.width = Math.min(100, (ms / SILENCE_LIMIT_MS) * 100) + "%";
  el.gaugeFill.classList.toggle("over", over);
  el.gaugeRead.textContent = fmtSeconds(Math.min(ms, 9990));
}

// ── Start and stop ─────────────────────────────────────────────────────────
function setRecordingUi(on) {
  el.mic.setAttribute("aria-pressed", String(on));
  el.mic.setAttribute("aria-label", on ? "Stop recording" : "Start recording");
  el.iconMic.hidden = on;
  el.iconStop.hidden = !on;
  el.micWrap.classList.toggle("live", on);
  if (!on) el.ring.style.setProperty("--level", "0");
}

async function start() {
  if (state.recording) return;
  el.mic.disabled = true;
  state.stopping = false;
  setNotice(null);
  try {
    if (DEMO) {
      state.recording = true;
      setStatus("Demo running", "live");
      runDemo();
    } else {
      setStatus("Connecting", "connecting");
      await connect(el.wsUrl.value.trim());
      await startAudio();
      state.recording = true;
      setStatus("Listening", "live");
    }
    state.lastSpeechAt = performance.now();
    setRecordingUi(true);
    setNotice(null);
    requestAnimationFrame(frame);
  } catch (err) {
    state.recording = false;
    stopAudio();
    state.ws?.close();
    const denied = err && (err.name === "NotAllowedError" || err.name === "SecurityError");
    setStatus(denied ? "Microphone blocked" : "Couldn't connect", "error");
    setNotice(denied ? "Allow microphone access in the address bar, then try again." : err.message || "Could not start.");
    if (!denied) probe();
  } finally {
    el.mic.disabled = false;
  }
}

function stop(notifyService = true) {
  if (!state.recording) return;
  state.recording = false;
  clearTimeout(state.demoTimer);
  if (notifyService && state.ws?.readyState === WebSocket.OPEN) {
    state.stopping = true;
    state.ws.send(JSON.stringify({ type: "end" }));
    // Give the service a moment to send the last final before closing.
    const ws = state.ws;
    setTimeout(() => ws.close(), 600);
  } else {
    state.ws?.close();
  }
  stopAudio();
  setRecordingUi(false);
  if (el.status.dataset.state !== "error") {
    setNotice(null);
    if (state.service === "unknown") setStatus("Stopped", "idle"); else applyServiceState();
  }
  drawGauge();
}

// ── Demo mode: a scripted session, no microphone or service ────────────────
const DEMO_SCRIPT = [
  { words: "Hi, my name is Sam and I'm applying for the backend role.", commitMs: 380 },
  { words: "My phone number is 0 8 5 5 5 5 0 1 2 3.", commitMs: 460 },
  { words: "Yes, I can start on the first of next month.", commitMs: 340 },
];

function runDemo() {
  let i = 0;
  const next = () => {
    if (!state.recording) return;
    const { words, commitMs } = DEMO_SCRIPT[i % DEMO_SCRIPT.length];
    i += 1;
    const list = words.split(" ");
    let n = 0;
    const speak = () => {
      if (!state.recording) return;
      n += 1;
      state.lastSpeechAt = performance.now();
      state.silenceFrozenMs = null;
      onPartial(list.slice(0, n).join(" "));
      if (n < list.length) { state.demoTimer = setTimeout(speak, 230); return; }
      // Speaker stops. The turn commits commitMs later, well before the 1.5 s timer.
      state.demoTimer = setTimeout(() => {
        onFinal(words, commitMs);
        state.demoTimer = setTimeout(next, 1400);
      }, commitMs);
    };
    speak();
  };
  next();
}

// ── Wire up ────────────────────────────────────────────────────────────────
function init() {
  if (location.protocol === "file:") {
    document.body.innerHTML =
      '<main class="layout"><section class="card"><h2 class="label">Serve this page over HTTP</h2>' +
      "<p class=\"note\" style=\"margin:10px 0\">Microphone access and AudioWorklet do not work from file://. From the repo root run:</p>" +
      "<p><code>make example</code></p><p class=\"note\" style=\"margin-top:10px\">Then open http://localhost:3000</p></section></main>";
    return;
  }

  el.tickTurn.style.left = (TURN_CHECK_MS / SILENCE_LIMIT_MS) * 100 + "%";
  el.tickLimit.style.left = "100%";
  el.statLimit.textContent = fmtSeconds(SILENCE_LIMIT_MS);

  // An address in the link (?ws=) wins over a saved one.
  el.wsUrl.value = params.get("ws") || store("wsUrl") || DEFAULT_WS_URL;
  el.language.value = store("language") || "en";
  el.context.value = store("context") || "";
  // Live | Demo switch. Other settings in the address (like ?ws=) are kept.
  el.modeLive.href = modeHref(false);
  el.modeDemo.href = modeHref(true);
  (DEMO ? el.modeDemo : el.modeLive).setAttribute("aria-current", "page");
  renderEmpty();
  if (DEMO) {
    setNotice(null);
    setStatus("Demo ready", "ready");
    document.querySelector("details.field").hidden = true;
  } else {
    probe();
    setInterval(() => { if (!document.hidden && !state.recording) probe(); }, 4000);
  }

  el.mic.addEventListener("click", () => (state.recording ? stop() : start()));
  el.copy.addEventListener("click", copyTranscript);
  el.clear.addEventListener("click", clearTranscript);
  el.language.addEventListener("change", () => store("language", el.language.value));
  el.wsUrl.addEventListener("change", () => {
    store("wsUrl", el.wsUrl.value.trim());
    state.service = "unknown";
    setStatus("Checking service", "idle");
    renderEmpty();
    probe();
  });
  el.context.addEventListener("change", () => { store("context", el.context.value.trim()); sendContext(); });

  document.addEventListener("keydown", (e) => {
    const typing = /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName || "");
    if (e.code === "Space" && !typing && !e.repeat) { e.preventDefault(); el.mic.click(); }
  });

  showLog();
}

init();
