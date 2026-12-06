/* utellcore Field Companion: thin client. It decides nothing about compliance:
   every verdict, reason, citation, retake instruction and action shown here comes from the tool result JSON.
   Plain JS, no dependencies, works offline once loaded (service worker + IndexedDB queue). */
"use strict";

// Presentation mapping only (tests/test_webapp.py asserts this equals siteproof.webapp.VERDICT_LIGHT).
// Anything else (missing verdict, unknown verdict, tool error) is GREY, never green.
const VERDICT_LIGHT = {"PROCEED":"green","PROCEED_WITH_NOTES":"green","NEEDS_HUMAN_REVIEW":"amber","HOLD":"red"};
function light(verdict) {
  return (typeof verdict === "string" && Object.prototype.hasOwnProperty.call(VERDICT_LIGHT, verdict)) ? VERDICT_LIGHT[verdict] : "grey";
}

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const SHOT_LABEL = {slip: "delivery note", nameplate_closeup: "nameplate", zone_placard: "zone placard", cargo_wide: "crate labels / gate tag"};
const FLOWS = {
  gate: {tool: "check_delivery", title: "Gate Check", steps: [
    {type: "slip", label: "Delivery note", required: true, guide: "slip", hint: "Fill the frame with the whole delivery note, square-on."},
    {type: "cargo_wide", label: "Crate labels", required: false, guide: "wide", hint: "Optional: crate labels and the gate tag sticker in one wide shot."}]},
  install: {tool: "check_install", title: "Install Check", steps: [
    {type: "nameplate_closeup", label: "Nameplate", required: true, guide: "plate", hint: "Nameplate close-up, serial number in the box."},
    {type: "zone_placard", label: "Zone placard", required: false, guide: "wide", hint: "Optional: the room placard (QR sign) with the unit in frame."},
    {type: "cargo_wide", label: "Crate / tag", required: false, guide: "wide", hint: "Optional: crate labels and gate tag sticker."}]},
};
const TOOL_FLOW = {check_delivery: "gate", check_install: "install", log_site_note: "voice"};

// ------------------------------------------------------------------ state
const S = {flow: null, steps: [], step: 0, shots: {}, stream: null, detector: null, lockTimer: null, samples: null, cur: null, status: null, syncing: false};

// ------------------------------------------------------------------ storage: IndexedDB queue/inbox, localStorage fallback
const Store = (() => {
  let dbp = null;
  const hasIDB = typeof indexedDB !== "undefined";
  function open() {
    if (!hasIDB) return Promise.reject(new Error("no indexedDB"));
    dbp = dbp || new Promise((res, rej) => {
      const rq = indexedDB.open("siteproof-field", 1);
      rq.onupgradeneeded = () => { rq.result.createObjectStore("queue", {keyPath: "key"}); rq.result.createObjectStore("inbox", {keyPath: "key"}); };
      rq.onsuccess = () => res(rq.result);
      rq.onerror = () => rej(rq.error);
    });
    return dbp;
  }
  async function idb(store, mode, fn) {
    const db = await open();
    return new Promise((res, rej) => {
      const tx = db.transaction(store, mode); const out = fn(tx.objectStore(store));
      tx.oncomplete = () => res(out && "result" in out ? out.result : undefined); tx.onerror = () => rej(tx.error); tx.onabort = () => rej(tx.error);
    });
  }
  const lsKeys = (p) => Object.keys(localStorage).filter((k) => k.startsWith(p));
  const api = {
    async put(store, item) {
      try { await idb(store, "readwrite", (s) => s.put(item)); }
      catch (e) {
        try { localStorage.setItem((store === "queue" ? "spq:" : "spi:") + item.key, JSON.stringify(item)); }
        catch (e2) { throw new Error("device storage is full: cannot keep this capture"); }
      }
    },
    async list(store) {
      let out = [];
      try { out = await idb(store, "readonly", (s) => s.getAll()); } catch (e) { /* fall through to localStorage */ }
      for (const k of lsKeys(store === "queue" ? "spq:" : "spi:")) { try { out.push(JSON.parse(localStorage.getItem(k))); } catch (e) { /* skip */ } }
      const seen = new Set();
      return out.filter((x) => x && !seen.has(x.key) && seen.add(x.key)).sort((a, b) => (a.ts || 0) - (b.ts || 0));
    },
    async del(store, key) {
      try { await idb(store, "readwrite", (s) => s.delete(key)); } catch (e) { /* ignore */ }
      localStorage.removeItem((store === "queue" ? "spq:" : "spi:") + key);
    },
  };
  return api;
})();

// ------------------------------------------------------------------ small helpers
function newKey() {
  if (self.crypto && crypto.randomUUID) return "fld-" + crypto.randomUUID();
  return "fld-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
}
function deviceId() {
  let d = localStorage.getItem("sp_device");
  if (!d) { d = "DEV-SYN-" + Math.random().toString(36).slice(2, 6).toUpperCase().replace(/[^A-Z0-9]/g, "0").padEnd(4, "0"); localStorage.setItem("sp_device", d); }
  return d;
}
function toast(msg, ms = 3200) {
  const t = $("#toast"); t.textContent = msg; t.hidden = false; clearTimeout(toast.h); toast.h = setTimeout(() => { t.hidden = true; }, ms);
}
function firstSentence(t) {
  const s = String(t || "").trim(); const m = s.match(/^.*?[.!?](?=\s|$)/); return (m ? m[0] : s).trim();
}
function show(id) {
  $$(".screen").forEach((s) => s.classList.toggle("on", s.id === id));
  window.scrollTo(0, 0);
  if (id !== "s-capture") stopCamera();
}
function goHome() { show("s-home"); refreshStrip(); }
function busy(on, text) { $("#busy").hidden = !on; if (text) $("#busy-t").textContent = text; }

// ------------------------------------------------------------------ status strip
async function refreshStrip() {
  const on = navigator.onLine;
  const net = $("#st-net"); net.classList.toggle("on", on); net.classList.toggle("off", !on); $("b", net).textContent = on ? "Online" : "Offline";
  let n = 0; try { n = (await Store.list("queue")).length; } catch (e) { /* ignore */ }
  $("#q-n").textContent = n; $("#st-queue").classList.toggle("has", n > 0);
  const name = localStorage.getItem("sp_project_name"); const id = localStorage.getItem("sp_project_id");
  $("#st-proj b").textContent = name || id || "unknown"; $("#dev-id").textContent = deviceId();
}
async function loadStatus() {
  try {
    const r = await fetch("/api/field/status"); if (!r.ok) return;
    S.status = await r.json();
    localStorage.setItem("sp_project_id", S.status.project_id || ""); localStorage.setItem("sp_project_name", S.status.project_name || "");
  } catch (e) { /* offline: keep the cached name */ }
  refreshStrip();
}

// ------------------------------------------------------------------ camera
async function startCamera() {
  const cam = $("#cam"); const msg = $("#cam-msg");
  cam.classList.remove("nocam"); msg.hidden = true;
  const fail = (why) => { cam.classList.add("nocam"); msg.hidden = false; msg.textContent = "Camera not available (" + why + "). Use Take photo or Upload below."; $("#shutter").disabled = true; };
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return fail(window.isSecureContext ? "no camera API" : "needs HTTPS or localhost");
  try {
    S.stream = await navigator.mediaDevices.getUserMedia({video: {facingMode: {ideal: "environment"}, width: {ideal: 1920}, height: {ideal: 1080}}, audio: false});
  } catch (e) { return fail(e.name || "blocked"); }
  const v = $("#video"); v.srcObject = S.stream; $("#shutter").disabled = false;
  try { await v.play(); } catch (e) { /* autoplay handled by attributes */ }
  startLock();
}
function stopCamera() {
  clearInterval(S.lockTimer); S.lockTimer = null;
  if (S.stream) { S.stream.getTracks().forEach((t) => t.stop()); S.stream = null; }
  const v = $("#video"); if (v) v.srcObject = null;
}
function startLock() {
  const el = $("#lock");
  if (!("BarcodeDetector" in window)) { el.textContent = "zone lock unavailable on this browser (the server still decodes QR)"; el.classList.add("none"); return; }
  try { S.detector = S.detector || new BarcodeDetector({formats: ["qr_code"]}); } catch (e) { el.textContent = "zone lock unavailable on this browser (the server still decodes QR)"; el.classList.add("none"); return; }
  el.textContent = "zone lock: searching for QR"; el.classList.add("none");
  let busyDet = false;
  S.lockTimer = setInterval(async () => {
    if (busyDet || !S.stream) return; busyDet = true;
    try {
      const codes = await S.detector.detect($("#video"));
      const raw = codes.length ? codes[0].rawValue : null;
      const m = raw && raw.match(/^(ZONE|TAG):([A-Z0-9][A-Z0-9-]{1,30})$/);
      if (m) { el.textContent = (m[1] === "ZONE" ? "zone lock: " : "tag lock: ") + m[2] + " (preview only, server decides)"; el.classList.remove("none"); }
      else { el.textContent = raw ? "QR seen, not a utellcore code" : "zone lock: searching for QR"; el.classList.add("none"); }
    } catch (e) { /* detector hiccup: keep polling */ }
    busyDet = false;
  }, 450);
}
function frameToDataUri(source, w, h) {
  const max = 2000; const k = Math.min(1, max / Math.max(w, h));
  const c = document.createElement("canvas"); c.width = Math.round(w * k); c.height = Math.round(h * k);
  c.getContext("2d").drawImage(source, 0, 0, c.width, c.height);
  return c.toDataURL("image/jpeg", 0.86);
}
async function burst() {
  const v = $("#video"); if (!S.stream || !v.videoWidth) return;
  const btn = $("#shutter"); btn.disabled = true; const frames = [];
  for (let i = 0; i < 3; i++) {
    if (i) await sleep(250);
    frames.push(frameToDataUri(v, v.videoWidth, v.videoHeight));
    const f = $("#flash"); f.classList.add("go"); setTimeout(() => f.classList.remove("go"), 80);
  }
  setShot(frames, frames);
  btn.disabled = false;
}
async function fileToDataUri(file) {
  try {
    const bmp = await createImageBitmap(file, {imageOrientation: "from-image"});
    const uri = frameToDataUri(bmp, bmp.width, bmp.height); if (bmp.close) bmp.close(); return uri;
  } catch (e) {
    return new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result); r.onerror = () => rej(r.error); r.readAsDataURL(file); });
  }
}
async function onFiles(input) {
  const files = [...input.files]; input.value = ""; if (!files.length) return;
  const uris = []; for (const f of files.slice(0, 12)) uris.push(await fileToDataUri(f));
  setShot(uris, uris);   // several files for one step = a burst of the same shot
}

// ------------------------------------------------------------------ capture flow state
function curSteps() { return S.steps; }
function setShot(images, previews) {
  const st = curSteps()[S.step]; S.shots[st.type] = {images, previews}; renderCapture();
}
function openFlow(flow, stepType) {
  const keep = !!stepType && S.flow === flow && Object.keys(S.shots).length > 0;   // a retake keeps the other shots of this session
  if (!keep) { S.shots = {}; S.steps = FLOWS[flow].steps.map((s) => ({...s})); }
  S.flow = flow; S.step = 0;
  if (stepType) {
    let i = curSteps().findIndex((s) => s.type === stepType);
    if (i < 0) { curSteps().push({type: stepType, label: SHOT_LABEL[stepType] || stepType, required: true, guide: "wide", hint: "Take the shot the check asked for."}); i = curSteps().length - 1; }
    S.step = i; delete S.shots[stepType];
  }
  $("#opt-gate").hidden = flow !== "gate";
  show("s-capture"); renderCapture(); startCamera(); fillSamples();
}
function renderCapture() {
  const f = FLOWS[S.flow]; $("#c-title").textContent = f.title;
  $("#c-steps").innerHTML = curSteps().map((s, i) => `<li><button type="button" data-step="${i}" class="${i === S.step ? "cur" : ""} ${S.shots[s.type] ? "done" : ""}">${i + 1}. ${esc(s.label)}${s.required ? "" : " (optional)"}</button></li>`).join("");
  const st = curSteps()[S.step]; $("#c-label").textContent = st.hint;
  const g = $("#guide"); g.className = "guide " + st.guide; g.dataset.t = st.guide === "slip" ? "fit the delivery note in the box" : st.guide === "plate" ? "put the nameplate in the box" : "frame the labels / placard";
  $("#thumbs").innerHTML = Object.entries(S.shots).map(([t, sh]) => `<div class="thumb"><img alt="${esc(t)}" src="${esc(sh.previews[0])}"><span>${esc(t)} x${sh.images.length}</span></div>`).join("");
  const ok = curSteps().filter((s) => s.required).every((s) => S.shots[s.type]);
  $("#c-run").disabled = !ok;
  $$("#c-steps button").forEach((b) => b.onclick = () => { S.step = +b.dataset.step; renderCapture(); fillSamples(); });
}
async function fillSamples() {
  const sel = $("#o-sample");
  if (!S.samples) { try { S.samples = await (await fetch("/api/samples")).json(); } catch (e) { S.samples = {plates: [], slips: [], cargo: []}; } }
  const st = curSteps()[S.step]; const list = st.type === "slip" ? S.samples.slips : st.type === "cargo_wide" ? S.samples.cargo : S.samples.plates;
  sel.innerHTML = '<option value="">(none)</option>' + (list || []).map((n) => `<option>${esc(n)}</option>`).join("");
  sel.onchange = () => { if (sel.value) setShot([sel.value], ["/api/media/" + encodeURI(sel.value)]); };
}
function buildArgs() {
  const f = FLOWS[S.flow]; const evidence = [];
  for (const s of curSteps()) if (S.shots[s.type]) evidence.push({type: s.type, images: S.shots[s.type].images});
  const args = {evidence, device_id: deviceId()};
  if (S.flow === "gate") {
    delete args.device_id;
    const d = $("#o-driver").value.trim(), po = $("#o-po").value.trim();
    if (d) args.driver_id = d; if (po) args.po_hint = po;
    if ($("#o-commit").checked) args.commit = true;
  }
  return {tool: f.tool, args};
}

// ------------------------------------------------------------------ submit: online -> verdict; offline -> queue
async function postJson(url, body, ms = 240000) {
  const ctl = new AbortController(); const t = setTimeout(() => ctl.abort(), ms);
  try { return await fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body), signal: ctl.signal}); }
  finally { clearTimeout(t); }
}
async function submit(entry) {
  // entry: {key, tool, arguments, meta:{label, captured_at}, ts}
  const queueIt = async (why) => {
    const q = JSON.parse(JSON.stringify(entry)); if (q.tool === "check_delivery" && q.arguments.commit) { q.arguments.commit = false; q.meta.commit_dropped = true; }
    try { await Store.put("queue", q); } catch (e) { busy(false); return showGrey("This capture could not be saved: " + e.message); }
    busy(false); await refreshStrip(); showQueued(q, why);
  };
  if (!navigator.onLine) return queueIt("You are offline.");
  busy(true, "Checking. Reading runs on the server and can take a few seconds.");
  let r;
  try { r = await postJson("/api/field/call", {tool: entry.tool, arguments: entry.arguments, idempotency_key: entry.key, captured_at: entry.meta.captured_at}); }
  catch (e) { return queueIt("The server could not be reached."); }
  if (r.status >= 500) return queueIt("The server had a problem (" + r.status + ").");
  let body = null; try { body = await r.json(); } catch (e) { /* not json */ }
  busy(false);
  if (r.status !== 200 || !body) return showGrey("The request was refused: " + ((body && body.error) || ("HTTP " + r.status)), entry);
  await Store.put("inbox", {key: entry.key, ts: Date.now(), meta: entry.meta, tool: entry.tool, response: body, status: "done"});
  noteTelemetry(body); showResult(body, entry.meta);
}
function noteTelemetry(resp) {
  const p = resp && resp.result && resp.result.telemetry && resp.result.telemetry.active_project;
  if (p && p !== localStorage.getItem("sp_project_id")) { localStorage.setItem("sp_project_id", p); loadStatus(); }
}
async function runCheck() {
  const {tool, args} = buildArgs();
  await submit({key: newKey(), tool, arguments: args, ts: Date.now(), meta: {label: FLOWS[S.flow].title, flow: S.flow, captured_at: new Date().toISOString(), device_id: deviceId()}});
}

// ------------------------------------------------------------------ verdict screen
function actionLine(r) {
  const a = (r.actions || [])[0];
  return {text: (a && a.instruction) || firstSentence(r.summary), owner: a ? a.owner_role : null};
}
function collectCitations(r) {
  const seen = new Set(), out = [];
  const add = (c) => { const k = [c.source_type, c.id, c.ref].join("|"); if (!seen.has(k)) { seen.add(k); out.push(c); } };
  for (const grp of [r.checks, r.lines, r.events]) for (const it of grp || []) for (const c of it.citations || []) add(c);
  for (const c of (r.reversibility && r.reversibility.citations) || []) add(c);
  return out;
}
function checklistItems(r) {
  const cl = r.human_checklist; if (!Array.isArray(cl)) return [];
  return cl.map((x) => typeof x === "string" ? x : (x && (x.text || x.item || x.label || x.description || x.instruction)) || JSON.stringify(x));
}
function detailsHtml(r) {
  let h = "";
  const chips = (arr, mk) => (arr || []).map(mk).join("");
  if ((r.lines || []).length) h += `<div class="card"><h3>Delivery lines</h3>${chips(r.lines, (l) => `<div class="row"><span class="pill p-UNKNOWN">${esc(l.state)}</span>line ${esc(l.slip_line)} ${esc(l.sku || "")}${l.note ? `<p>${esc(l.note)}</p>` : ""}</div>`)}</div>`;
  if ((r.events || []).length) h += `<div class="card"><h3>Events heard</h3>${chips(r.events, (e) => `<div class="row"><span class="pill p-UNKNOWN">${esc(e.type)}</span><span class="pill p-UNKNOWN">${esc(e.status)}</span>${esc(e.text)}${(e.conflicts || []).length ? `<p>${esc(e.conflicts.join("; "))}</p>` : ""}</div>`)}</div>`;
  if ((r.checks || []).length) h += `<div class="card"><h3>Checks</h3>${chips(r.checks, (c) => `<div class="row"><details><summary><span class="pill p-${esc(c.status)}">${esc(c.status)}</span>${esc(c.check_id)}</summary><p>${esc(c.explanation)}</p><p>expected: ${esc(c.expected ?? "unknown")} | observed: ${esc(c.observed ?? "unknown")} | grade ${esc(c.evidence_grade)}</p></details></div>`)}</div>`;
  return h;
}
function inspectorHtml(resp, r) {
  const t = (r && r.telemetry) || {}; const cites = r ? collectCitations(r) : [];
  const pre = (o) => `<pre>${esc(JSON.stringify(o, null, 2))}</pre>`;
  return `<details class="insp"><summary>Amber MCP Inspector</summary><div class="in">
    <p class="note">${esc(resp.transport_note || "Transport unknown.")} Transport: <b>${esc(resp.transport || "unknown")}</b>${resp.replayed ? " | replayed from the idempotency store (no second tool call)" : ""}.</p>
    <h4>Request (tools/call). Images shown as placeholders</h4>${pre(resp.request)}
    <h4>Response (structuredContent${resp.is_error ? ", ERROR" : ""})</h4>${pre(resp.is_error ? {isError: true, error: resp.error} : resp.result)}
    <h4>Verified citations (${cites.length})</h4>${cites.length ? `<table class="cites"><tr><th>source_type</th><th>id</th><th>ref</th><th>verified</th></tr>${cites.map((c) => `<tr><td>${esc(c.source_type)}</td><td>${esc(c.id)}</td><td>${esc(c.ref)}</td><td>${c.verified === true ? "yes" : "NO"}</td></tr>`).join("")}</table>` : "<p>none in this result</p>"}
    <h4>Privacy guard audit</h4>${r && r.privacy_guard ? pre(r.privacy_guard) : "<p>not present in this result</p>"}
    <h4>Telemetry</h4>${r ? `<dl class="kv"><dt>models used</dt><dd>${esc((t.models_used || []).join(", ") || "none")}</dd><dt>readers (stages ms)</dt><dd>${esc(JSON.stringify(t.stages_ms || {}))}</dd><dt>server latency</dt><dd>${esc(t.latency_ms ?? "unknown")} ms (call incl. MCP framing ${esc(resp.latency_ms ?? "unknown")} ms)</dd><dt>estimated cost</dt><dd>$${esc(t.estimated_cost_usd ?? "unknown")} (${esc(t.cost_note || "")})</dd><dt>active project</dt><dd>${esc(t.active_project || "unknown")}</dd></dl>` : "<p>no result</p>"}
  </div></details>`;
}
function showScreen(cls, tag, word, line, sub, extraTop, bodyHtml) {
  const el = $("#s-verdict");
  el.innerHTML = `<div class="v-top v-${cls}" role="alert"><div class="v-tag">${esc(tag)}</div><div class="v-word">${esc(word)}</div><div class="v-line">${esc(line)}</div>${sub ? `<div class="v-sub">${esc(sub)}</div>` : ""}${extraTop || ""}</div><div class="v-sheet">${bodyHtml || ""}<div class="vbtns"><button class="vbtn2" data-home type="button">Home</button><button class="vbtn2" id="v-new" type="button">New check</button></div></div>`;
  $("[data-home]", el).onclick = goHome;
  show("s-verdict");
}
function showResult(resp, meta) {
  const r = resp && resp.result; S.cur = {resp, meta};
  const L = resp.is_error || !r ? "grey" : light(r.verdict);
  const flow = TOOL_FLOW[resp.tool];
  const conf = r && r.confidence;
  let cls = L, tag, word, line, sub = "", extra = "";
  if (L === "green") {
    tag = "Green"; word = r.verdict === "PROCEED" ? "PROCEED" : "PROCEED WITH NOTES"; line = firstSentence(r.summary) || r.summary; sub = "";
  } else if (L === "amber") {
    tag = "Amber"; word = "NEEDS HUMAN REVIEW";
    const gr = r.guided_retake; const nb = (r.next_best_observations || [])[0];
    line = gr ? gr.worker_instruction : (nb ? nb.request : firstSentence(r.summary));
    sub = gr ? "" : "";
    if (gr) extra = `<button id="v-retake" class="v-btn" type="button">Retake: ${esc(SHOT_LABEL[gr.needed_shot] || gr.needed_shot)}</button>`;
    else if (flow === "voice") extra = `<button id="v-again" class="v-btn" type="button">Record again</button>`;
  } else if (L === "red") {
    tag = "Red"; word = "HOLD"; const a = actionLine(r); line = a.text; sub = a.owner ? "Owner: " + a.owner : "";
  } else {
    tag = "Grey"; word = "NO DECISION"; line = "No decision, ask a human.";
    sub = resp.is_error ? (resp.error || "The tool returned an error.") : (r ? "Unrecognised verdict: " + String(r.verdict) : "No result was returned.");
  }
  let body = "";
  const items = checklistItems(r || {});
  if (items.length) body += `<div class="card"><h3>Human checklist</h3>${items.map((t, i) => `<label class="tick"><input type="checkbox" id="tk${i}"><span>${esc(t)}</span></label>`).join("")}</div>`;
  if (conf && L !== "grey") {
    const pct = Math.round((+conf.overall || 0) * 100);
    body += `<div class="card"><h3>Confidence</h3><div><b>${pct}%</b> overall</div><div class="meter" aria-hidden="true"><i style="width:${pct}%"></i></div>${conf.human_handoff_required || conf.handoff_reason ? `<p><b>Handoff reason:</b> ${esc(conf.handoff_reason || "not given")}${r.handoff_id ? " (" + esc(r.handoff_id) + ")" : ""}</p>` : ""}</div>`;
  }
  if (r && r.summary && L !== "grey") body += `<div class="card"><h3>Summary</h3><p style="margin:0">${esc(r.summary)}</p></div>`;
  if (resp.notes && resp.notes.length) body += `<div class="card"><h3>Notes</h3>${resp.notes.map((n) => `<p>${esc(n)}</p>`).join("")}</div>`;
  if (r) body += detailsHtml(r);
  body += inspectorHtml(resp, r);
  showScreen(cls, tag, word, line, sub, extra, body);
  const rb = $("#v-retake"); if (rb && flow) rb.onclick = () => openFlow(flow, r.guided_retake.needed_shot);
  const ra = $("#v-again"); if (ra) ra.onclick = () => show("s-voice");
  $("#v-new").onclick = () => flow ? (flow === "voice" ? show("s-voice") : openFlow(flow)) : goHome();
  if (r) noteTelemetry(resp);
}
function showGrey(msg, entry) {
  showScreen("grey", "Grey", "NO DECISION", "No decision, ask a human.", msg, "", "");
  $("#v-new").onclick = goHome;
}
function showQueued(item, why) {
  const flow = TOOL_FLOW[item.tool];
  showScreen("queued", "Queued", "QUEUED, WILL SYNC", "No decision yet. This capture is saved on this phone, not checked.", why + " It will be sent automatically when the connection returns. Do not treat this item as checked.",
    `<button id="v-sync" class="v-btn" type="button">Sync now</button>`, `<div class="card"><h3>Saved capture</h3><dl class="kv"><dt>what</dt><dd>${esc(item.meta.label)}</dd><dt>key</dt><dd>${esc(item.key)}</dd><dt>captured</dt><dd>${esc(item.meta.captured_at)}</dd><dt>device</dt><dd>${esc(item.meta.device_id)}</dd>${item.meta.commit_dropped ? "<dt>note</dt><dd>commit was switched off: queued captures replay as previews</dd>" : ""}</dl></div>`);
  $("#v-sync").onclick = () => syncNow(true);
  $("#v-new").onclick = () => flow ? (flow === "voice" ? show("s-voice") : openFlow(flow)) : goHome();
}

// ------------------------------------------------------------------ sync + inbox
async function syncNow(manual) {
  if (S.syncing) return;
  const items = await Store.list("queue");
  if (!items.length) { if (manual) toast("Nothing queued."); return; }
  if (!navigator.onLine) { if (manual) toast("Still offline. Items stay queued."); return; }
  S.syncing = true; let done = 0;
  try {
    for (let i = 0; i < items.length; i += 2) {
      const chunk = items.slice(i, i + 2);   // in order, small batches; every item carries its idempotency key
      const r = await postJson("/api/field/sync", {items: chunk.map((q) => ({idempotency_key: q.key, tool: q.tool, arguments: q.arguments, captured_at: q.meta.captured_at}))});
      if (!r.ok) throw new Error("HTTP " + r.status);
      const data = await r.json();
      for (const res of data.results) {
        const q = chunk.find((c) => c.key === res.idempotency_key); if (!q) continue;
        await Store.put("inbox", {key: q.key, ts: Date.now(), meta: q.meta, tool: q.tool, status: res.status, response: res.response || null, error: res.error || null});
        await Store.del("queue", q.key); done += res.status === "done" ? 1 : 0;
      }
      await refreshStrip();
    }
  } catch (e) { if (manual) toast("Sync stopped: " + e.message + ". Items stay queued."); }
  S.syncing = false; await refreshStrip();
  if (done) toast("Synced " + done + " item" + (done > 1 ? "s" : "") + ". Results are in the Inbox.");
  if ($("#s-inbox").classList.contains("on")) renderInbox();
}
async function renderInbox() {
  const q = await Store.list("queue"), inbox = (await Store.list("inbox")).reverse();
  const row = (x, queued) => {
    const resp = x.response, v = resp && resp.result ? resp.result.verdict : null;
    const L = queued ? "queue" : (x.status === "done" && resp && !resp.is_error ? light(v) : "grey");
    return `<div class="card row" data-k="${esc(x.key)}" data-q="${queued ? 1 : 0}"><span class="pill p-${L}">${queued ? "QUEUED" : esc(x.status === "done" ? (v || "NO DECISION") : "REJECTED")}</span><b>${esc(x.meta.label)}</b><br><small>${esc(x.meta.captured_at)}${x.error ? " | " + esc(x.error) : ""}${queued ? " | waiting to sync" : ""}</small>${!queued && resp && resp.result ? `<p>${esc(firstSentence(resp.result.summary))}</p><button class="vbtn2" data-open="${esc(x.key)}" type="button" style="width:100%">Open</button>` : ""}</div>`;
  };
  $("#i-out").innerHTML = (q.map((x) => row(x, true)).join("") + inbox.map((x) => row(x, false)).join("")) || '<p class="fine">Nothing here yet.</p>';
  $$("[data-open]").forEach((b) => b.onclick = () => { const it = inbox.find((i) => i.key === b.dataset.open); if (it) { S.flow = null; S.shots = {}; showResult(it.response, it.meta); } });
}

// ------------------------------------------------------------------ voice note (push to talk)
function wavFromFloat(samples, rate) {
  const buf = new ArrayBuffer(44 + samples.length * 2), v = new DataView(buf);
  const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  w(0, "RIFF"); v.setUint32(4, 36 + samples.length * 2, true); w(8, "WAVE"); w(12, "fmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, "data"); v.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) { const s = Math.max(-1, Math.min(1, samples[i])); v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true); }
  return new Blob([buf], {type: "audio/wav"});
}
async function blobToWav16k(blob) {
  const AC = window.AudioContext || window.webkitAudioContext; const ctx = new AC();
  try {
    const audio = await ctx.decodeAudioData(await blob.arrayBuffer());
    const len = Math.ceil(audio.duration * 16000); const off = new OfflineAudioContext(1, len, 16000);
    const src = off.createBufferSource(); src.buffer = audio; src.connect(off.destination); src.start();
    const rendered = await off.startRendering();
    return {wav: wavFromFloat(rendered.getChannelData(0), 16000), seconds: audio.duration};
  } finally { ctx.close(); }
}
const blobToDataUri = (b) => new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result); r.onerror = () => rej(r.error); r.readAsDataURL(b); });
const Voice = {rec: null, chunks: [], t0: 0, stream: null, starting: false, wantStop: false};
async function voiceStart(ev) {
  ev.preventDefault(); if (Voice.rec || Voice.starting) return;
  try { if (ev.pointerId !== undefined) ev.target.setPointerCapture(ev.pointerId); } catch (e) { /* not capturable */ }
  Voice.wantStop = false;
  const msg = $("#v-msg");
  if (!navigator.mediaDevices || !window.MediaRecorder) { msg.textContent = "Recording is not available here (needs HTTPS or localhost and a browser with MediaRecorder). Type the note instead."; return; }
  Voice.starting = true;
  try { Voice.stream = await navigator.mediaDevices.getUserMedia({audio: true}); } catch (e) { Voice.starting = false; msg.textContent = "Microphone blocked (" + (e.name || "error") + "). Type the note instead."; return; }
  Voice.starting = false; Voice.chunks = [];
  Voice.rec = new MediaRecorder(Voice.stream); Voice.t0 = Date.now();
  Voice.rec.ondataavailable = (e) => { if (e.data && e.data.size) Voice.chunks.push(e.data); };
  Voice.rec.onstop = voiceDone; Voice.rec.start();
  $("#ptt").classList.add("rec"); $("#ptt-t").textContent = "Recording... release to send"; msg.textContent = "";
  if (Voice.wantStop) voiceStop();   // released while the permission prompt was open
}
function voiceStop() {
  if (Voice.starting) Voice.wantStop = true;
  else if (Voice.rec && Voice.rec.state === "recording") Voice.rec.stop();
}
async function voiceDone() {
  const rec = Voice.rec; Voice.rec = null; Voice.stream.getTracks().forEach((t) => t.stop());
  $("#ptt").classList.remove("rec"); $("#ptt-t").textContent = "Hold to talk"; const msg = $("#v-msg");
  if (Date.now() - Voice.t0 < 500) { msg.textContent = "Too short. Hold the button while you speak."; return; }
  try {
    const {wav} = await blobToWav16k(new Blob(Voice.chunks, {type: rec.mimeType || "audio/webm"}));
    const uri = await blobToDataUri(wav);
    await submit({key: newKey(), tool: "log_site_note", arguments: {audio: uri, device_id: deviceId()}, ts: Date.now(), meta: {label: "Voice Note", flow: "voice", captured_at: new Date().toISOString(), device_id: deviceId()}});
  } catch (e) { msg.textContent = "Could not prepare the recording (" + (e.message || e) + "). Type the note instead."; }
}
async function sendTyped() {
  const t = $("#v-text").value.trim(); if (!t) return toast("Type the note first.");
  await submit({key: newKey(), tool: "log_site_note", arguments: {transcript: t, device_id: deviceId()}, ts: Date.now(), meta: {label: "Voice Note (typed)", flow: "voice", captured_at: new Date().toISOString(), device_id: deviceId()}});
}

// ------------------------------------------------------------------ asset lookup + evidence pack
async function lookupAsset(ev) {
  ev.preventDefault(); const q = $("#a-q").value.trim(); const out = $("#a-out"); if (!q) return;
  out.innerHTML = '<p class="fine">Looking up...</p>';
  try {
    const r = await fetch("/api/asset/" + encodeURIComponent(q) + "/timeline"); const d = await r.json();
    if (!r.ok) { out.innerHTML = `<div class="err">${esc(d.detail || d.error || "Not found")}</div>`; return; }
    const tg = encodeURIComponent(d.tag);
    out.innerHTML = `<div class="card"><h3>${esc(d.tag)}: readiness ${esc(d.readiness)}</h3><p style="margin:0 0 6px">${esc(d.summary)}</p><dl class="kv">${Object.entries(d.subject).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v ?? "unknown")}</dd>`).join("")}</dl></div>
      <div class="card"><h3>Custody timeline (${d.custody.length})</h3>${d.custody.map((c) => `<div class="row"><b>#${esc(c.seq)}</b> ${esc(c.kind)} ${esc(c.ts)}<br><small>zone ${esc(c.zone_id ?? "unknown")} | grade ${esc(c.grade ?? "unknown")}${c.reported_only ? " | reported, not seen" : ""}</small></div>`).join("") || "<p>No custody events on record.</p>"}</div>
      <div class="card"><h3>Unknowns</h3>${d.unknowns.map((u) => `<div class="row">${esc(u)}</div>`).join("") || "<p>none listed</p>"}<p class="fine">Ledger hash chain intact: ${d.ledger_chain_ok}</p></div>
      <div class="dl"><a href="/api/asset/${tg}/evidence-pack?format=md" download>Download evidence pack (Markdown)</a></div><p></p><div class="dl"><a href="/api/asset/${tg}/evidence-pack?format=json" download>Download evidence pack (JSON)</a></div>`;
  } catch (e) { out.innerHTML = '<div class="err">Asset lookup needs a connection to the server. You are offline or it cannot be reached.</div>'; }
}

// ------------------------------------------------------------------ wiring
function init() {
  $$("[data-go]").forEach((b) => b.onclick = () => b.dataset.go === "voice" ? show("s-voice") : openFlow(b.dataset.go));
  $$("[data-home]").forEach((b) => b.onclick = goHome);
  $("#h-asset").onclick = () => show("s-asset"); $("#h-inbox").onclick = () => { renderInbox(); show("s-inbox"); };
  $("#st-queue").onclick = () => { renderInbox(); show("s-inbox"); };
  $("#h-sync").onclick = () => syncNow(true); $("#i-sync").onclick = () => syncNow(true);
  $("#i-clear").onclick = async () => { for (const x of await Store.list("inbox")) await Store.del("inbox", x.key); renderInbox(); };
  $("#shutter").onclick = burst; $("#f-cam").onchange = (e) => onFiles(e.target); $("#f-up").onchange = (e) => onFiles(e.target);
  $("#c-run").onclick = runCheck;
  const p = $("#ptt");
  p.addEventListener("pointerdown", voiceStart); p.addEventListener("pointerup", voiceStop); p.addEventListener("pointercancel", voiceStop); p.addEventListener("pointerleave", voiceStop);
  p.addEventListener("keydown", (e) => { if ((e.key === " " || e.key === "Enter") && !e.repeat) voiceStart(e); }); p.addEventListener("keyup", (e) => { if (e.key === " " || e.key === "Enter") voiceStop(); });
  p.addEventListener("contextmenu", (e) => e.preventDefault());
  $("#v-send").onclick = sendTyped; $("#a-form").onsubmit = lookupAsset;
  window.addEventListener("online", () => { refreshStrip(); loadStatus(); syncNow(false); });
  window.addEventListener("offline", refreshStrip);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { refreshStrip(); syncNow(false); } });
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => { /* needs HTTPS or localhost */ });
  refreshStrip(); loadStatus(); syncNow(false);
  demoHook();
}
// Desktop demo hook (documented in docs/FIELD_APP.md): /#demo=install:I2.jpg  or  /#demo=gate:G1_slip.jpg+G1_cargo.jpg
// Loads bundled sample images into the normal capture flow and presses "Run check". It sends the same tool call a phone would.
async function demoHook() {
  const m = location.hash.match(/^#demo=(gate|install):(.+)$/); if (!m) return;
  const names = decodeURIComponent(m[2]).split("+"); S.flow = m[1]; S.steps = FLOWS[S.flow].steps.map((s) => ({...s})); S.shots = {}; S.step = 0;
  names.forEach((n, i) => { if (S.steps[i]) S.shots[S.steps[i].type] = {images: [n], previews: ["/api/media/" + encodeURI(n)]}; });
  await runCheck();
}
document.addEventListener("DOMContentLoaded", init);
