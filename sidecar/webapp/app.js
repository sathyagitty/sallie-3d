import * as THREE from "three";
import { createViewer } from "./viewer.js";

const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
const $ = (id) => document.getElementById(id);

let token = sessionStorage.getItem("sallie_token");
let state = null;
let connected = false;
let pickMode = false;
let pickIndex = 0;
let glbVersion = null;
let lastWorld = null;
const blobUrls = new Map(); // ref file -> object URL

const viewer = createViewer($("viewer"), onViewerPick);

// ---------- helpers ----------
function showError(msg) {
  $("error").textContent = msg;
  $("error").hidden = !msg;
}

async function api(path, opts = {}) {
  const headers = { Authorization: `Bearer ${token}`, ...(opts.headers || {}) };
  const r = await fetch(path, { ...opts, headers });
  if (r.status === 401) {
    sessionStorage.removeItem("sallie_token");
    token = null;
    showError("Session expired. Open the web app again from Blender.");
  }
  return r;
}

async function send(cmd) {
  const r = await api("/api/web/commands", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(cmd),
  });
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail || detail; } catch { /* keep statusText */ }
    showError(`Command failed: ${typeof detail === "string" ? detail : JSON.stringify(detail)}`);
    return false;
  }
  showError("");
  return true;
}

// ---------- login ----------
async function login() {
  const m = /[#&]code=([^&]+)/.exec(location.hash);
  if (!m) return;
  const code = decodeURIComponent(m[1]);
  history.replaceState(null, "", location.pathname + location.search);
  const r = await fetch("/api/web/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code }),
  });
  if (!r.ok) {
    showError("Login failed (launch link expired or already used). Open the web app again from Blender.");
    return;
  }
  token = (await r.json()).token;
  sessionStorage.setItem("sallie_token", token);
}

// ---------- SSE over fetch ----------
function handleEvent(event, data) {
  if (event === "bridge") {
    if (data.connected && !connected) glbVersion = null; // Blender (re)connected: its GLB version may have restarted
    connected = !!data.connected;
    renderConn();
    renderButtons();
  } else if (event === "state") {
    state = data;
    renderState();
  } else if (event === "result") {
    if (data.ok === false) showError(data.error || "Command failed");
  }
}

async function readEvents() {
  const r = await api("/api/web/events");
  if (r.status === 429) showError("Too many open web app tabs. Close another tab and reload.");
  if (!r.ok || !r.body) throw new Error(`events ${r.status}`);
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buf += dec.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, i);
      buf = buf.slice(i + 2);
      let event = "message";
      const dataLines = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) dataLines.push(line.slice(5).trimStart());
      }
      if (dataLines.length) {
        try { handleEvent(event, JSON.parse(dataLines.join("\n"))); } catch (e) { console.error(e); }
      }
    }
  }
}

async function eventLoop() {
  let delay = 500;
  while (token) {
    const started = Date.now();
    try {
      await readEvents();
    } catch (e) {
      console.warn("event stream", e);
    }
    if (!token) break;
    connected = false;
    glbVersion = null; // sidecar may have restarted (its state version counter restarts too)
    renderConn();
    renderButtons();
    if (Date.now() - started > 10000) delay = 500;
    await new Promise((res) => setTimeout(res, delay));
    delay = Math.min(delay * 2, 10000);
  }
}

// ---------- rendering ----------
function renderConn() {
  const el = $("conn");
  el.textContent = connected ? "Blender connected" : "Blender disconnected";
  el.className = "conn " + (connected ? "on" : "off");
}

function renderButtons() {
  const idle = connected && state && !state.busy;
  const hasTray = idle && state.tray.length > 0;
  const hasPrompt = idle && $("prompt").value.trim() !== "";
  $("generate").disabled = !(hasTray || hasPrompt);
  $("swap").disabled = !(idle && state.selection && (hasTray || hasPrompt));
  $("describe").disabled = !(idle && state.tray.length > 0);
  $("cancel").hidden = !(connected && state && state.busy);
  $("add-image").disabled = !idle;
  $("clear-images").disabled = !(idle && state.tray.length > 0);
  $("pick-light").disabled = !(idle && state.tray.length > 0);
  $("gen-light").disabled = !(idle && state.tray.length > 0 && state.light_point && lightingAsset());
  $("pick-light").classList.toggle("active", pickMode);
}

function lightingAsset() {
  if (!state) return null;
  if (state.selection) return state.selection.asset;
  return state.assets.length ? state.assets[0].asset : null;
}

function renderState() {
  $("status").textContent = (state.busy ? "Working: " : "") + (state.status || "");
  if (document.activeElement !== $("prompt") && $("prompt").value !== state.prompt) {
    $("prompt").value = state.prompt;
  }
  if (document.activeElement !== $("brief") && $("brief").value !== state.brief) {
    $("brief").value = state.brief || "";
  }
  $("self-check").checked = !!state.self_check;
  renderTray();
  renderParts();
  renderPick();
  renderButtons();
  if (state.world && JSON.stringify(state.world.color) !== lastWorld) {
    lastWorld = JSON.stringify(state.world.color);
    viewer.setBackground(state.world.color);
  }
  viewer.setWorldStrength(state.world ? state.world.strength : null);
  viewer.setLights(state.lights || []);
  updateSelection();
  const v = state.glb && state.glb.version;
  if (state.glb && state.glb.error) $("empty").textContent = `Scene export failed: ${state.glb.error}`;
  if (v && v !== glbVersion) {
    glbVersion = v;
    loadScene();
  }
}

async function refBlobUrl(file) {
  if (blobUrls.has(file)) return blobUrls.get(file);
  const r = await api(`/api/web/refs/${encodeURIComponent(file)}`);
  if (!r.ok) return null;
  const url = URL.createObjectURL(await r.blob());
  blobUrls.set(file, url);
  return url;
}

function pruneBlobs() {
  const keep = new Set(state.tray.map((t) => t.file));
  for (const [file, url] of blobUrls) {
    if (!keep.has(file)) {
      URL.revokeObjectURL(url);
      blobUrls.delete(file);
    }
  }
}

function renderTray() {
  pruneBlobs();
  const tray = $("tray");
  tray.replaceChildren();
  for (const t of state.tray) {
    const box = document.createElement("div");
    box.className = "thumb";
    const img = document.createElement("img");
    img.alt = `Reference ${t.index + 1}`;
    refBlobUrl(t.file).then((u) => { if (u) img.src = u; });
    const rm = document.createElement("button");
    rm.type = "button";
    rm.className = "rm";
    rm.textContent = "x";
    rm.title = "Remove";
    rm.addEventListener("click", () => send({ type: "remove_image", index: t.index }));
    box.append(img, rm);
    tray.append(box);
  }
}

function renderParts() {
  const root = $("parts");
  root.replaceChildren();
  if (!state.assets.length) {
    const s = document.createElement("span");
    s.className = "muted";
    s.textContent = "No assets yet";
    root.append(s);
    return;
  }
  for (const a of state.assets) {
    const h = document.createElement("div");
    h.className = "asset";
    h.textContent = a.asset;
    root.append(h);
    const byId = new Map(a.parts.map((p) => [p.part_id, p]));
    for (const p of a.parts) {
      let depth = 0;
      for (let q = p; q.parent && byId.has(q.parent) && depth < 8; q = byId.get(q.parent)) depth++;
      const b = document.createElement("button");
      b.type = "button";
      b.className = "part";
      b.textContent = p.part_id;
      b.style.paddingLeft = `${10 + depth * 14}px`;
      const sel = state.selection;
      if (sel && sel.asset === a.asset && sel.part_id === p.part_id) b.classList.add("sel");
      b.addEventListener("click", () => send({ type: "select_part", asset: a.asset, part_id: p.part_id }));
      root.append(b);
    }
  }
}

function updateSelection() {
  const names = [];
  const sel = state.selection;
  if (sel) {
    const a = state.assets.find((x) => x.asset === sel.asset);
    const p = a && a.parts.find((x) => x.part_id === sel.part_id);
    if (p) names.push(...p.objects);
  }
  viewer.setSelection(names);
}

function onViewerPick(names) {
  if (!state || !names) return;
  const set = new Set(names);
  for (const a of state.assets) {
    for (const p of a.parts) {
      if (p.objects.some((o) => set.has(THREE.PropertyBinding.sanitizeNodeName(o)))) {
        send({ type: "select_part", asset: a.asset, part_id: p.part_id });
        return;
      }
    }
  }
}

async function loadScene() {
  const version = glbVersion;
  const r = await api(`/api/web/scene.glb?v=${version}`);
  if (!r.ok) return;
  try {
    await viewer.loadGlb(await r.arrayBuffer());
    $("empty").hidden = true;
  } catch (e) {
    showError(`Could not load scene: ${e.message || e}`);
  }
}

// ---------- pick light ----------
async function renderPick() {
  $("pick").hidden = !pickMode;
  if (!pickMode) return;
  if (!state.tray.some((t) => t.index === pickIndex)) {
    pickIndex = state.light_point ? state.light_point.index : (state.tray[0] ? state.tray[0].index : 0);
  }
  const thumbs = $("pick-thumbs");
  thumbs.replaceChildren();
  for (const t of state.tray) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = `Image ${t.index + 1}`;
    if (t.index === pickIndex) b.classList.add("active");
    b.addEventListener("click", () => { pickIndex = t.index; renderPick(); });
    thumbs.append(b);
  }
  const cur = state.tray.find((t) => t.index === pickIndex);
  const url = cur ? await refBlobUrl(cur.file) : null;
  if (url && $("pick-img").src !== url) $("pick-img").src = url;
  const lp = state.light_point;
  const marker = $("pick-marker");
  marker.hidden = !(lp && lp.index === pickIndex);
  if (!marker.hidden) {
    marker.style.left = `${lp.u * 100}%`;
    marker.style.top = `${(1 - lp.v) * 100}%`;
  }
}

$("pick-img").addEventListener("click", (e) => {
  const r = e.currentTarget.getBoundingClientRect();
  if (r.width === 0 || r.height === 0) return;
  const u = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
  const v = Math.min(1, Math.max(0, 1 - (e.clientY - r.top) / r.height));
  send({ type: "set_light_point", index: pickIndex, u, v });
});

$("pick-light").addEventListener("click", () => {
  pickMode = !pickMode;
  if (state) renderPick();
  renderButtons();
});

// ---------- image intake ----------
function toPng(file) {
  if (file.type === "image/png" && file.size <= MAX_IMAGE_BYTES) return Promise.resolve(file);
  return createImageBitmap(file).then((bmp) => {
    const c = document.createElement("canvas");
    c.width = bmp.width;
    c.height = bmp.height;
    c.getContext("2d").drawImage(bmp, 0, 0);
    bmp.close();
    return new Promise((res, rej) => c.toBlob((b) => (b ? res(b) : rej(new Error("PNG conversion failed"))), "image/png"));
  });
}

async function addFiles(files) {
  for (const f of files) {
    if (!f.type.startsWith("image/")) continue;
    if (state && state.tray.length >= 4) {
      showError("The tray holds at most 4 images.");
      return;
    }
    try {
      const png = await toPng(f);
      if (png.size > MAX_IMAGE_BYTES) throw new Error("image is larger than 10 MB");
      const r = await api("/api/web/refs", { method: "POST", headers: { "Content-Type": "image/png" }, body: png });
      if (!r.ok) throw new Error(`upload failed (${r.status})`);
      await send({ type: "stage_image", ref: (await r.json()).ref });
    } catch (e) {
      showError(`Could not add image: ${e.message || e}`);
    }
  }
}

$("add-image").addEventListener("click", () => $("file").click());
$("file").addEventListener("change", (e) => { addFiles([...e.target.files]); e.target.value = ""; });
$("clear-images").addEventListener("click", () => send({ type: "clear_images" }));
const drop = $("drop");
drop.addEventListener("click", () => $("file").click());
document.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
document.addEventListener("dragleave", () => drop.classList.remove("over"));
document.addEventListener("drop", (e) => {
  e.preventDefault();
  drop.classList.remove("over");
  addFiles([...e.dataTransfer.files]);
});
document.addEventListener("paste", (e) => {
  const files = [...(e.clipboardData ? e.clipboardData.files : [])];
  if (files.length) {
    e.preventDefault();
    addFiles(files);
  }
});

// ---------- prompt and actions ----------
let promptTimer = null;
function flushPrompt() {
  clearTimeout(promptTimer);
  const text = $("prompt").value;
  if (state && text === state.prompt) return Promise.resolve(true);
  return send({ type: "set_prompt", text });
}
$("prompt").addEventListener("input", () => {
  clearTimeout(promptTimer);
  promptTimer = setTimeout(flushPrompt, 500);
  renderButtons();
});
$("prompt").addEventListener("blur", flushPrompt);

let briefTimer = null;
function flushBrief() {
  clearTimeout(briefTimer);
  const text = $("brief").value;
  if (state && text === (state.brief || "")) return Promise.resolve(true);
  return send({ type: "set_brief", text });
}
$("brief").addEventListener("input", () => {
  clearTimeout(briefTimer);
  briefTimer = setTimeout(flushBrief, 800);
});
$("brief").addEventListener("blur", flushBrief);
$("self-check").addEventListener("change", (e) => send({ type: "set_self_check", on: e.target.checked }));
$("describe").addEventListener("click", async () => {
  await flushPrompt();
  send({ type: "describe" });
});
$("cancel").addEventListener("click", () => send({ type: "cancel" }));

$("generate").addEventListener("click", async () => {
  await flushPrompt();
  await flushBrief();
  send({ type: "generate" });
});
$("swap").addEventListener("click", async () => {
  if (!state.selection) return;
  await flushPrompt();
  send({ type: "swap_part", asset: state.selection.asset, part_id: state.selection.part_id });
});
$("gen-light").addEventListener("click", () => {
  const asset = lightingAsset();
  if (asset) send({ type: "generate_lighting", asset, view: viewer.cameraQuaternion() });
});

// ---------- start ----------
await login();
if (!token) {
  showError("Not signed in. Open the web app from the Sallie 3D panel in Blender.");
} else {
  renderConn();
  eventLoop();
}
