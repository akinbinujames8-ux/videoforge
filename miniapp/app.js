const AG = window.AntiGem;
const $ = (id) => document.getElementById(id);
const DEFAULT_BASE = "http://10.38.157.238:8000";

const state = {
  base: AG.storage.get("base", DEFAULT_BASE),
  jobs: [],
  active: [],
  cancel: false,
  current: null,
  online: false,
};

const api = (path) => state.base.replace(/\/+$/, "") + path;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const EXAMPLES = [
  "neon city at night, rain",
  "a dragon over gold mountains",
  "deep ocean light, slow waves",
  "fire in the void",
  "ghost in the static",
];

function fillSelect(id, pairs, value) {
  const el = $(id);
  el.innerHTML = pairs.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
  if (value && pairs.some(([v]) => v === value)) el.value = value;
}

async function ping() {
  try {
    const res = await fetch(api("/api/providers"));
    const data = await res.json();
    state.online = true;
    const providers = [["auto", "Auto — best free AI (fallback)"], ...data.providers.filter((p) => p.available).map((p) => [p.id, p.label])];
    fillSelect("provider", providers, AG.storage.get("provider2", "auto"));
    fillSelect("style", data.styles.map((s) => [s, s]), AG.storage.get("style", "auto"));
  } catch (e) {
    state.online = false;
  }
  $("status").classList.toggle("on", state.online);
  $("statusText").textContent = state.online ? "online" : "offline";
}

function wire() {
  $("settings").onclick = () => editBase();
  $("go").onclick = () => submit();
  $("refresh").onclick = () => refresh();
  $("stop").onclick = () => { state.cancel = true; };
  $("duration").oninput = () => ($("durLabel").textContent = $("duration").value + "s");
  $("aspect").querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      $("aspect").querySelectorAll("button").forEach((x) => x.classList.toggle("is-selected", x === b));
      AG.device.haptic("selection");
    };
  });
  $("save").onclick = () => saveCurrent();
  $("open").onclick = () => openCurrent();
}

async function editBase() {
  const v = await AG.ui.prompt({
    title: "Render server",
    message: "Base URL of the VIDEOFORGE server",
    value: state.base,
    placeholder: DEFAULT_BASE,
  });
  if (!v) return;
  state.base = v.trim().replace(/\/+$/, "");
  AG.storage.set("base", state.base);
  await ping();
  await refresh();
}

function showProgress(on) {
  $("progressCard").hidden = !on;
}

function setProgress(frac, msg) {
  const pct = Math.round(frac * 100);
  $("bar").style.setProperty("--value", pct + "%");
  $("progressPct").textContent = pct + "%";
  $("progressMsg").textContent = msg;
}

async function submit() {
  const prompt = $("prompt").value.trim();
  if (!prompt) { AG.ui.toast("Write a prompt first"); $("prompt").focus(); return; }
  if (!state.online) { AG.ui.toast("Server offline · " + state.base); return; }
  AG.storage.set("prompt", prompt);
  AG.storage.set("duration", Number($("duration").value));
  AG.storage.set("provider2", $("provider").value);
  AG.storage.set("style", $("style").value);
  $("go").disabled = true;
  try {
    const body = {
      prompt,
      provider: $("provider").value,
      style: $("style").value,
      aspect: $("aspect").querySelector(".is-selected").dataset.v,
      duration: Number($("duration").value),
      fps: Number($("fps").value),
      variations: Number($("variations").value),
      audio: $("audio").checked,
    };
    const res = await fetch(api("/api/jobs"), {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || String(res.status));
    AG.device.haptic("success");
    await track(data.jobs.map((j) => j.id));
  } catch (e) {
    AG.ui.alert({ title: "Render failed", message: String(e.message || e) });
  } finally {
    $("go").disabled = false;
    showProgress(false);
    refresh();
  }
}

async function track(ids) {
  state.active = ids;
  state.cancel = false;
  showProgress(true);
  setProgress(0, "queued");
  while (!state.cancel) {
    let jobs;
    try {
      jobs = await Promise.all(ids.map((id) => fetch(api("/api/jobs/" + id)).then((r) => r.json())));
    } catch (e) {
      setProgress(0, "lost the server");
      break;
    }
    const running = jobs.filter((j) => j.status === "queued" || j.status === "running");
    const done = jobs.filter((j) => j.status === "done");
    const bad = jobs.filter((j) => j.status === "error");
    const frac = jobs.reduce((a, j) => a + (j.progress || 0), 0) / jobs.length;
    setProgress(frac, running.length ? (running[0].message || `${running.length} rendering · ${done.length}/${jobs.length} done`) : "archived");
    if (!running.length) {
      if (bad.length) AG.ui.alert({ title: "Render failed", message: bad[0].error || "unknown error" });
      if (done.length) await show(done[0]);
      AG.device.haptic(bad.length ? "error" : "success");
      break;
    }
    await sleep(900);
  }
  state.active = [];
}

async function show(job) {
  state.current = job;
  $("playerCard").hidden = false;
  $("pPrompt").textContent = job.prompt + " · " + job.duration + "s · seed " + (job.seed ?? "auto");
  const v = $("player");
  v.pause();
  const res = await fetch(api(job.output));
  const blob = await res.blob();
  if (v.dataset.url) URL.revokeObjectURL(v.dataset.url);
  const url = URL.createObjectURL(blob);
  v.dataset.url = url;
  v.src = url;
  v.play().catch(() => {});
  $("playerCard").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function saveCurrent() {
  const job = state.current;
  if (!job) return;
  try {
    const res = await fetch(api(job.output));
    const blob = await res.blob();
    const path = `data/clips/${job.id}.mp4`;
    await AG.fs.write(path, blob);
    AG.device.haptic("success");
    AG.ui.toast("Saved · " + path);
  } catch (e) {
    AG.ui.alert({ title: "Save failed", message: String(e.message || e) });
  }
}

async function openCurrent() {
  const job = state.current;
  if (!job) return;
  const path = `data/clips/${job.id}.mp4`;
  if (!(await AG.fs.exists(path))) {
    const res = await fetch(api(job.output));
    await AG.fs.write(path, await res.blob());
  }
  await AG.ui.viewMedia([{ src: path, type: "video", title: job.prompt }]);
}

async function refresh() {
  try {
    const res = await fetch(api("/api/jobs"));
    const data = await res.json();
    state.jobs = data.jobs;
  } catch (e) {
    state.jobs = [];
  }
  renderList();
}

function renderList() {
  const done = state.jobs.filter((j) => j.status === "done").slice(0, 30);
  if (!done.length) {
    $("renders").innerHTML = `<div class="ag-empty"><div class="ag-empty-title">Nothing rendered yet</div><p>Write a prompt and hit generate.</p></div>`;
    return;
  }
  $("renders").innerHTML = done.map((j) => `
    <div class="ag-card ag-card-outlined render">
      <div class="rprompt">${esc(j.prompt)}</div>
      <div class="rmeta">${esc(j.style)} · ${j.duration}s · ${j.fps}fps · seed ${j.seed ?? "auto"} · ${esc(j.provider || "")}</div>
      <div class="ag-row">
        <button class="ag-btn ag-btn-tonal ag-btn-sm" data-play="${j.id}">Play</button>
        <button class="ag-btn ag-btn-text ag-btn-sm" data-del="${j.id}">Delete</button>
      </div>
    </div>`).join("");
  document.querySelectorAll("[data-play]").forEach((b) => {
    b.onclick = () => show(state.jobs.find((j) => j.id === b.dataset.play));
  });
  document.querySelectorAll("[data-del]").forEach((b) => {
    b.onclick = async () => {
      const ok = await AG.ui.confirm({ title: "Delete render?", message: "The mp4 is removed from the server.", ok: "Delete", destructive: true });
      if (!ok) return;
      await fetch(api("/api/jobs/" + b.dataset.del), { method: "DELETE" });
      refresh();
    };
  });
}

async function boot() {
  $("prompt").value = AG.storage.get("prompt", "");
  $("duration").value = AG.storage.get("duration", 4);
  $("durLabel").textContent = $("duration").value + "s";
  $("chips").innerHTML = EXAMPLES.map((e) => `<button class="chip">${esc(e)}</button>`).join("");
  document.querySelectorAll(".chip").forEach((c) => {
    c.onclick = () => { $("prompt").value = c.textContent; AG.device.haptic("selection"); };
  });
  wire();
  await ping();
  await refresh();
  if (typeof AG.on === "function") AG.on("resume", () => { ping(); refresh(); });
}

boot();
