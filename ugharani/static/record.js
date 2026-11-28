// The recording page: volunteers read the Phase 3 prompts, one at a time, and each reading is
// uploaded as a 16 kHz mono PCM16 WAV (the phone page's mic path, mic-worklet.js).
// Open as /record.html?k=<RECORD_KEY>. Nothing is recorded, and the mic is not opened, before
// the volunteer agrees on the consent screen.

const $ = (id) => document.getElementById(id);
const KEY = new URLSearchParams(location.search).get("k") || "";
const RATE = 16000;
const MAX_SECONDS = 19.5; // the server takes up to 20 s
const MIN_SECONDS = 0.4;
const KINDS = {
  amount: "રકમ · Amount", date: "તારીખ · Date", name: "નામ · Name", mode: "ચુકવણી · Payment",
  digits: "આંકડા · Digits", hindi: "હિન્દી · Hindi", mixed: "મિશ્ર · Mixed",
};

// ---------- what this browser remembers: a random speaker id, the region, what it saved ----------
const store = {
  get(name, fallback) {
    try { const v = localStorage.getItem(`ugharani.record.${name}`); return v === null ? fallback : JSON.parse(v); }
    catch { return fallback; }
  },
  set(name, value) {
    try { localStorage.setItem(`ugharani.record.${name}`, JSON.stringify(value)); } catch { /* private mode */ }
  },
};

// The speaker id works like a password kept in this browser: it is all that proves "this is my
// clip" when saving and deleting, so it is long and random (crypto) and never shown on the page.
function speakerId() {
  let id = store.get("speaker", null);
  if (!/^[a-z0-9-]{24,64}$/.test(id || "")) {
    if (crypto.randomUUID) id = crypto.randomUUID(); // 36 characters
    else {
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      id = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    }
    store.set("speaker", id);
  }
  return id;
}

const speaker = speakerId();
let saved = new Set(store.get(`saved.${speaker}`, []));
const keepSaved = () => store.set(`saved.${speaker}`, [...saved]);

let prompts = [];
let at = 0;       // the prompt on screen
let take = null;  // {blob, url, seconds}: the reading not saved yet
let rec = null;   // {stream, src, node, chunks, samples, timer}
let ctx = null;   // AudioContext, made on the first tap of the record button
let starting = false; // the mic and the worklet are being set up
let busy = false;     // uploading
let deleting = false; // deleting this speaker's clips
let deletes = 0;      // counts deletes started, so a save that lands after one is ignored
let player = null;

// One place decides which buttons work, from what is going on.
function lock() {
  const pending = starting || busy || deleting;
  $("skip").disabled = pending || !!rec;
  $("prev").disabled = pending || !!rec || at === 0;
  for (const id of ["save", "redo", "play"]) $(id).disabled = pending;
  $("rec").disabled = pending;
  $("delete").disabled = starting || busy;
  $("confirm-yes").disabled = pending;
}

const SCREENS = ["loading", "invalid", "consent", "record", "done"];
function screen(name) {
  for (const s of SCREENS) $(s).hidden = s !== name;
  $("danger").hidden = name === "loading" || name === "invalid";
  window.scrollTo(0, 0);
}

function status(el, text, kind = "") {
  el.textContent = text;
  el.className = `status ${kind}`;
}

// ---------- start: check the link, then the consent screen ----------
async function start() {
  if (!KEY) return screen("invalid");
  try {
    const r = await fetch(`/record/prompts?k=${encodeURIComponent(KEY)}`);
    if (!r.ok) return screen("invalid");
    prompts = await r.json();
  } catch {
    return screen("invalid");
  }
  // The server's list wins: after the owner's delete-all, or a wiped disk, nothing shows as saved.
  try {
    const r = await fetch(`/record/mine?k=${encodeURIComponent(KEY)}&speaker=${encodeURIComponent(speaker)}`);
    if (r.ok) saved = new Set((await r.json()).prompt_ids);
  } catch { /* offline: keep what this browser remembers */ }
  saved = new Set([...saved].filter((id) => prompts.some((p) => p.id === id)));
  keepSaved();
  document.querySelectorAll("[data-count]").forEach((el) => { el.textContent = prompts.length; });
  $("region").value = store.get("region", "");
  if (saved.size) {
    $("resume-note").hidden = false;
    $("resume-note").innerHTML = `તમે પહેલાં ${saved.size} લાઇનો સાચવી છે; ત્યાંથી આગળ વધશો.` +
      `<small>You saved ${saved.size} lines before; you'll continue from there.</small>`;
  }
  screen("consent");
}

$("agree").onclick = () => {
  store.set("region", $("region").value);
  const next = firstUnsaved(0);
  if (next < 0) return finish();
  show(next);
  screen("record");
};

function firstUnsaved(from) {
  for (let i = from; i < prompts.length; i++) if (!saved.has(prompts[i].id)) return i;
  return -1;
}

// ---------- one prompt at a time ----------
function show(i) {
  at = i;
  dropTake();
  const p = prompts[i];
  $("prompt-text").textContent = p.text;
  $("prompt-tag").textContent = (KINDS[p.kind] || p.kind) + (saved.has(p.id) ? " · ✓ સાચવેલી · saved" : "");
  const hindi = p.lang === "hi";
  $("hint").classList.toggle("hi", hindi);
  $("hint").innerHTML = hindi
    ? "આ લાઇન હિન્દીમાં છે, હિન્દીની જેમ બોલો <small>This line is Hindi: read it as Hindi</small>"
    : "આ લાઇન સામાન્ય રીતે, ફોન પર બોલતા હો તેમ વાંચો <small>Read it as you would on a phone call</small>";
  $("progress").textContent = `${i + 1} / ${prompts.length}`;
  $("saved-count").innerHTML = `${saved.size} સાચવી <small>saved</small>`;
  $("meter-fill").style.width = `${(100 * saved.size) / prompts.length}%`;
  lock();
  status($("status"), "");
  idleLabel();
}

function idleLabel() {
  $("rec-label").innerHTML = "રેકોર્ડ કરવા ટૅપ કરો <small>Tap to record</small>";
}

function advance() {
  if (at + 1 >= prompts.length) return finish();
  show(at + 1);
}

function finish() {
  dropTake();
  const left = prompts.length - saved.size;
  $("done-text").innerHTML = left
    ? `${saved.size} / ${prompts.length} લાઇનો સાચવી. ${left} છોડેલી છે, ઇચ્છો તો હમણાં કે પછી વાંચી શકો.` +
      `<small>${saved.size} of ${prompts.length} lines saved; ${left} skipped. You can read them now or later.</small>`
    : `બધી ${prompts.length} લાઇનો સાચવી. તમારી મદદ બદલ આભાર!` +
      `<small>All ${prompts.length} lines saved. Thank you for your help!</small>`;
  $("again").hidden = !left;
  screen("done");
}

$("again").onclick = () => { show(firstUnsaved(0)); screen("record"); };
const idle = () => !rec && !starting && !busy && !deleting;
$("skip").onclick = () => { if (idle()) advance(); };
$("prev").onclick = () => { if (idle() && at > 0) show(at - 1); };

// ---------- recording: mic -> mic-worklet (16 kHz PCM16 frames) -> a WAV ----------
$("rec").onclick = () => { if (starting) return; return rec ? stopRec() : startRec(); };
$("redo").onclick = () => { if (idle()) { dropTake(); startRec(); } };

async function startRec() {
  if (!idle()) return;
  starting = true;
  lock();
  dropTake();
  status($("status"), "");
  let stream = null, src = null, node = null, sink = null;
  try {
    ctx = ctx || new (window.AudioContext || window.webkitAudioContext)();
    await ctx.resume();
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
    if (!ctx.audioWorklet) throw new Error("no AudioWorklet in this browser");
    await ctx.audioWorklet.addModule("/mic-worklet.js");
    src = ctx.createMediaStreamSource(stream);
    node = new AudioWorkletNode(ctx, "mic-capture");
    sink = ctx.createGain(); sink.gain.value = 0; // keeps the worklet running, silently
    src.connect(node).connect(sink).connect(ctx.destination);
    rec = { stream, src, node, sink, chunks: [], samples: 0, timer: null };
    node.port.onmessage = (e) => {
      if (!rec) return;
      const frame = new Int16Array(e.data);
      rec.chunks.push(frame);
      rec.samples += frame.length;
      const s = rec.samples / RATE;
      $("rec-label").innerHTML = `બોલો… 0:${String(Math.floor(s)).padStart(2, "0")}<small>Recording · tap to stop</small>`;
      if (s >= MAX_SECONDS) stopRec();
    };
    $("rec").classList.add("on");
    $("rec").setAttribute("aria-label", "Stop");
    $("rec-label").innerHTML = "બોલો… <small>Recording · tap to stop</small>";
  } catch (e) {
    console.warn(e);
    // let go of whatever was set up: the mic light goes off, and the next tap starts clean
    for (const n of [src, node, sink]) { try { n?.disconnect(); } catch { /* not connected */ } }
    if (node) node.port.onmessage = null;
    stream?.getTracks().forEach((t) => t.stop());
    if (ctx) { ctx.close().catch(() => {}); ctx = null; }
    rec = null;
    status($("status"), "માઇક ચાલુ ન થયું. બ્રાઉઝરમાં માઇકની પરવાનગી આપો. · Could not open the mic; allow it in the browser.", "bad");
  } finally {
    starting = false;
    lock();
  }
}

function stopRec() {
  if (!rec) return;
  const { stream, src, node, sink, chunks, samples } = rec;
  rec = null;
  node.port.onmessage = null;
  src.disconnect(); node.disconnect(); sink.disconnect();
  stream.getTracks().forEach((t) => t.stop()); // the mic is closed between readings
  $("rec").classList.remove("on");
  $("rec").setAttribute("aria-label", "Record");
  lock();
  const seconds = samples / RATE;
  if (seconds < MIN_SECONDS) {
    idleLabel();
    return status($("status"), "ખૂબ ટૂંકું. ફરી ટૅપ કરી આખી લાઇન બોલો. · Too short; tap and read the whole line.", "bad");
  }
  const pcm = new Int16Array(samples);
  let o = 0;
  for (const c of chunks) { pcm.set(c, o); o += c.length; }
  const blob = wavBlob(pcm);
  take = { blob, url: URL.createObjectURL(blob), seconds };
  $("take").hidden = false;
  $("rec").hidden = true;
  $("rec-label").innerHTML = `રેકોર્ડ થયું · ${seconds.toFixed(1)} સેકન્ડ<small>Recorded: play it back, then save or re-record</small>`;
}

function wavBlob(pcm) {
  const buf = new ArrayBuffer(44 + pcm.length * 2);
  const v = new DataView(buf);
  const text = (pos, s) => { for (let i = 0; i < s.length; i++) v.setUint8(pos + i, s.charCodeAt(i)); };
  text(0, "RIFF"); v.setUint32(4, 36 + pcm.length * 2, true); text(8, "WAVE");
  text(12, "fmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, RATE, true); v.setUint32(28, RATE * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  text(36, "data"); v.setUint32(40, pcm.length * 2, true);
  new Int16Array(buf, 44).set(pcm);
  return new Blob([buf], { type: "audio/wav" });
}

function dropTake() {
  stopPlayer();
  if (take) URL.revokeObjectURL(take.url);
  take = null;
  $("take").hidden = true;
  $("rec").hidden = false;
}

// ---------- play back, save ----------
$("play").onclick = () => {
  if (!take) return;
  if (player) return stopPlayer();
  player = new Audio(take.url);
  player.onended = stopPlayer;
  $("play").classList.add("playing");
  player.play().catch(stopPlayer);
};

function stopPlayer() {
  if (player) { player.pause(); player = null; }
  $("play").classList.remove("playing");
}

$("save").onclick = async () => {
  if (!take || !idle()) return;
  busy = true;
  const since = deletes;
  stopPlayer();
  lock();
  status($("status"), "સાચવી રહ્યા છીએ… · Saving…");
  const form = new FormData();
  form.append("k", KEY);
  form.append("speaker", speaker);
  form.append("prompt_id", prompts[at].id);
  form.append("consent", "1");
  form.append("region", store.get("region", ""));
  form.append("audio", take.blob, "clip.wav");
  try {
    const r = await fetch("/record/clips", { method: "POST", body: form });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : `error ${r.status}`);
    if (since !== deletes) return; // a delete started meanwhile: don't count this one as saved
    saved.add(prompts[at].id);
    keepSaved();
    busy = false;
    advance();
    if (!$("record").hidden) status($("status"), "✓ સાચવ્યું · Saved", "good");
  } catch (e) {
    status($("status"), `સાચવી ન શકાયું, ફરી પ્રયત્ન કરો. · Could not save: ${e.message}`, "bad");
  } finally {
    busy = false;
    lock();
  }
};

// ---------- delete my recordings (an in-page confirm, never a browser dialog) ----------
$("delete").onclick = () => {
  if (starting || busy) return;
  $("confirm").hidden = false;
  $("delete").hidden = true;
  status($("delete-status"), "");
};
$("confirm-no").onclick = () => { $("confirm").hidden = true; $("delete").hidden = false; };
$("confirm-yes").onclick = async () => {
  if (starting || busy || deleting) return;
  deleting = true;
  deletes++;
  lock();
  try {
    const r = await fetch(`/record/clips?k=${encodeURIComponent(KEY)}&speaker=${encodeURIComponent(speaker)}`,
                          { method: "DELETE" });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : `error ${r.status}`);
    saved = new Set();
    keepSaved();
    $("resume-note").hidden = true;
    status($("delete-status"), `${body.deleted} રેકોર્ડિંગ ડિલીટ થયા. · ${body.deleted} recordings deleted.`, "good");
    if (!$("record").hidden) show(at);
    else if (!$("done").hidden) finish();
  } catch (e) {
    status($("delete-status"), `ડિલીટ ન થયું, ફરી પ્રયત્ન કરો. · Could not delete: ${e.message}`, "bad");
  } finally {
    deleting = false;
    lock();
    $("confirm").hidden = true;
    $("delete").hidden = false;
  }
};

start();
