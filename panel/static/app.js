"use strict";
// Forever Panel front end. No libraries: small helpers, SVG charts, fetch.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-Panel": "1" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  let data = {};
  try { data = await r.json(); } catch { /* empty */ }
  if (r.status === 401) { showLogin(); throw new Error("login required"); }
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = msg;
  $("#toast").appendChild(el);
  setTimeout(() => el.remove(), kind === "bad" ? 9000 : 5000);
}

async function act(path, body, okMsg) {
  try {
    const r = await api(path, body);
    const text = [okMsg, r.output, ...(r.notes || [])].filter(Boolean).join("\n");
    toast(text || "Done", r.ok === false ? "bad" : "ok");
    return r;
  } catch (e) { toast(e.message, "bad"); return null; }
}

const fmtBytes = (b) => b == null ? "–" : b >= 2 ** 30 ? (b / 2 ** 30).toFixed(1) + " GB" : (b / 2 ** 20).toFixed(0) + " MB";
const fmtDur = (s) => {
  if (s == null) return "–";
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m ${Math.floor(s % 60)}s`;
};
const num = (v, d = 0) => v == null ? "–" : Number(v).toFixed(d);

// ------------------------------------------------------------------ login
function showLogin() { $("#app").classList.add("hidden"); $("#login").classList.remove("hidden"); $("#loginPass").focus(); stopTimers(); }
let features = { bots: true, updates: true };
function applyFeatures() {  // hide tabs for parts this server doesn't have
  $$("#tabs button").forEach((b) => b.classList.toggle("hidden", features[b.dataset.tab] === false));
}
async function openApp() {  // after signing in
  const s = await api("/api/session");
  if (!s.authed) return showLogin();
  features = s.features;
  applyFeatures();
  showApp();
  if (features.updates) api("/api/updates").then((d) => setUpdBadge(d.check)).catch(() => {});
}
function showApp() { $("#login").classList.add("hidden"); $("#app").classList.remove("hidden"); switchTab(location.hash.slice(1) || "dash"); }

$("#loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#loginErr").textContent = "";
  try { await api("/api/login", { password: $("#loginPass").value }); $("#loginPass").value = ""; await openApp(); }
  catch (err) { $("#loginErr").textContent = err.message; }
});
$("#logout").addEventListener("click", async () => { await api("/api/logout", {}); showLogin(); });

// ------------------------------------------------------------------ tabs & timers
let timers = [];
function stopTimers() { timers.forEach(clearInterval); timers = []; }
function every(ms, fn) { fn(); timers.push(setInterval(fn, ms)); }

function switchTab(name) {
  if (!$("#tab-" + name) || features[name] === false) name = "dash";
  stopTimers();
  $$("#tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("hidden", t.id !== "tab-" + name));
  history.replaceState(null, "", "#" + name);
  ({
    dash: () => { every(5000, loadStatus); every(30000, loadMetrics); },
    players: () => every(10000, loadPlayers),
    accounts: loadAccounts,
    settings: loadSettings,
    bots: () => { loadBots(); every(30000, loadBotChart); },
    console: () => $("#consoleIn").focus(),
    logs: () => { logPos = -1; $("#logOut").textContent = ""; logRaw = ""; every(2500, loadLog); },
    updates: () => { updLogPos = -1; updLogRaw = ""; $("#updLog").textContent = ""; updCfgLoaded = false; every(3000, loadUpdates); },
  })[name]();
}
$$("#tabs button").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
addEventListener("hashchange", () => { if (!$("#app").classList.contains("hidden")) switchTab(location.hash.slice(1)); });

// ------------------------------------------------------------------ dashboard
function setSvc(id, u, extra) {
  const card = $("#svc-" + id);
  const dot = $(".dot", card);
  const state = u.active === "active" ? "up" : ["activating", "deactivating", "reloading"].includes(u.active) ? "busy" : "down";
  dot.className = "dot " + state;
  const since = u.since ? new Date(u.since.replace(/ [A-Z]+$/, "")).toLocaleString() : "";
  $(".svc-meta", card).innerHTML =
    `<b>${esc(u.active)}</b> (${esc(u.sub)})${u.active === "active" && since ? ` since ${esc(since)}` : ""}<br>` +
    `Crash restarts: ${u.restarts}${extra ? " · " + extra : ""}`;
  $$("button", card).forEach((b) => {
    if (b.dataset.act === "start") b.disabled = state === "up";
    else if (b.dataset.act) b.disabled = state === "down";
  });
}

function tile(k, v, s, pct) {
  return `<div class="tile"><div class="k">${esc(k)}</div><div class="v">${v}</div>` +
    (s ? `<div class="s">${s}</div>` : "") + (pct != null ? `<div class="bar"><i style="width:${Math.min(100, pct).toFixed(1)}%"></i></div>` : "") + `</div>`;
}

async function loadStatus() {
  let s;
  try { s = await api("/api/status"); } catch { return; }
  const st = s.status || {};
  setSvc("world", s.world, s.world.active === "active" ? `game: ${esc(st.status || (s.soap && s.status === null ? "no status yet (restart once to enable)" : "starting…"))}` : "");
  setSvc("bnet", s.bnet);
  const lag = st.lag_ms || {};
  $("#tiles").innerHTML = [
    tile("Players online", num(s.players), st.players_peak != null ? `peak ${st.players_peak}` : ""),
    tile("Bots online", num(s.bots)),
    tile("Uptime", fmtDur(st.uptime_s)),
    tile("World lag", lag.avg != null ? `${lag.avg} ms` : "–", lag.peak != null ? `peak ${lag.peak} ms` : ""),
    tile("Worldserver CPU", s.wcpu != null ? num(s.wcpu) + "%" : "–", "100% = one core"),
    tile("Worldserver RAM", s.wmem != null ? fmtBytes(s.wmem * 2 ** 20) : "–"),
    tile("System CPU", num(s.cpu) + "%", `load ${s.load.map((l) => l.toFixed(2)).join(" ")}`, s.cpu),
    tile("System RAM", fmtBytes(s.mem_used), `of ${fmtBytes(s.mem_total)}`, 100 * s.mem_used / s.mem_total),
    tile("Disk free", fmtBytes(s.disk_free), `of ${fmtBytes(s.disk_total)}`, 100 * (1 - s.disk_free / s.disk_total)),
  ].join("");
  if (!s.soap) $("#tiles").insertAdjacentHTML("afterbegin", `<div class="tile"><div class="k">Commands</div><div class="v" style="color:var(--red);font-size:16px">SOAP off</div><div class="s">see README</div></div>`);
}

$$("#tab-dash [data-svc]").forEach((b) => b.addEventListener("click", async () => {
  const unit = b.dataset.svc, action = b.dataset.act;
  const delay = unit === "world" ? Number($("#restartDelay").value) : 0;
  const name = unit === "world" ? "world server" : "login server";
  const what = delay && action !== "start" ? `${action} the ${name} in ${delay} seconds (players get a countdown)` : `${action} the ${name} now`;
  if (action !== "start" && !confirm(`Really ${what}?`)) return;
  b.disabled = true;
  toast(`${action} ${name}…`);
  await act("/api/service", { unit, action, delay });
  setTimeout(loadStatus, 1500);
}));

$("#announceForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const message = $("#announceText").value.trim();
  if (!message) return;
  if (await act("/api/announce", { message, kind: $("#announceKind").value }, "Sent.")) $("#announceText").value = "";
});

// ------------------------------------------------------------------ charts
let rangeH = 1;
$$("#range button").forEach((b) => b.addEventListener("click", () => {
  $$("#range button").forEach((x) => x.classList.toggle("on", x === b));
  rangeH = Number(b.dataset.h);
  loadMetrics();
}));

async function getMetrics(hours) {
  const m = await api("/api/metrics?hours=" + hours);
  const idx = Object.fromEntries(m.cols.map((c, i) => [c, i]));
  return { rows: m.rows, col: (name) => m.rows.map((r) => [r[idx.t] * 1000, r[idx[name]]]) };
}

async function loadMetrics() {
  let m;
  try { m = await getMetrics(rangeH); } catch { return; }
  lineChart($("#ch-online"), [
    { name: "Players", color: "#e8b64c", pts: m.col("players") },
    { name: "Bots", color: "#5aa9ff", pts: m.col("bots") }], { min0: true });
  lineChart($("#ch-lag"), [
    { name: "Average", color: "#4fc98a", pts: m.col("lag_avg") },
    { name: "Peak", color: "#f39c4a", pts: m.col("lag_peak") }], { min0: true, unit: " ms" });
  lineChart($("#ch-cpu"), [
    { name: "System", color: "#5aa9ff", pts: m.col("cpu") },
    { name: "Worldserver (% of a core)", color: "#b18cff", pts: m.col("wcpu") }], { min0: true, unit: "%" });
  lineChart($("#ch-mem"), [
    { name: "System RAM %", color: "#4fc98a", pts: m.col("mem") }], { min0: true, max: 100, unit: "%" });
}

function niceMax(v) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v)), n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
}

function lineChart(el, series, opt = {}) {
  const pts = series.flatMap((s) => s.pts.filter((p) => p[1] != null));
  if (!pts.length) { el.innerHTML = `<div class="empty">No data yet – samples are taken every 15 seconds.</div>`; return; }
  const W = el.clientWidth || 500, H = el.clientHeight - 20 || 170, L = 40, R = 8, T = 8, B = 20;
  const t0 = Math.min(...pts.map((p) => p[0])), t1 = Math.max(...pts.map((p) => p[0]), t0 + 1);
  const ymax = opt.max ?? niceMax(Math.max(...pts.map((p) => p[1])) * 1.1);
  const x = (t) => L + (t - t0) / (t1 - t0) * (W - L - R);
  const y = (v) => T + (1 - v / ymax) * (H - T - B);
  let svg = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">`;
  for (let i = 0; i <= 4; i++) {
    const v = ymax * i / 4, yy = y(v);
    svg += `<line x1="${L}" x2="${W - R}" y1="${yy}" y2="${yy}" stroke="#2a3242" stroke-width="1"/>` +
      `<text x="${L - 6}" y="${yy + 4}" fill="#8b94a7" font-size="10" text-anchor="end">${+v.toFixed(v < 10 ? 1 : 0)}</text>`;
  }
  const span = t1 - t0;
  for (let i = 0; i <= 4; i++) {
    const t = t0 + span * i / 4, d = new Date(t);
    const lab = span > 36e5 * 30 ? d.toLocaleDateString([], { weekday: "short" }) + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    svg += `<text x="${x(t)}" y="${H - 4}" fill="#8b94a7" font-size="10" text-anchor="${i === 0 ? "start" : i === 4 ? "end" : "middle"}">${lab}</text>`;
  }
  const gap = Math.max(60e3, span / 50); // break the line where samples are missing (server down)
  for (const s of series) {
    let d = "", prev = null;
    for (const [t, v] of s.pts) {
      if (v == null) { prev = null; continue; }
      d += (prev == null || t - prev > gap ? "M" : "L") + x(t).toFixed(1) + "," + y(v).toFixed(1);
      prev = t;
    }
    svg += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="1.8" stroke-linejoin="round"/>`;
  }
  svg += `<line class="cursor" x1="0" x2="0" y1="${T}" y2="${H - B}" stroke="#8b94a7" stroke-dasharray="3 3" visibility="hidden"/></svg>`;
  el.innerHTML = svg + `<div class="legend">${series.map((s) => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join("")}</div>`;
  const svgEl = $("svg", el), cur = $(".cursor", el), tip = $("#tip");
  svgEl.onmousemove = (e) => {
    const rect = svgEl.getBoundingClientRect();
    const t = t0 + ((e.clientX - rect.left) / rect.width * W - L) / (W - L - R) * (t1 - t0);
    const lines = series.map((s) => {
      let best = null;
      for (const p of s.pts) if (p[1] != null && (!best || Math.abs(p[0] - t) < Math.abs(best[0] - t))) best = p;
      return best ? `<span style="color:${s.color}">●</span> ${esc(s.name)}: <b>${(+best[1]).toFixed(best[1] < 10 ? 1 : 0)}${opt.unit || ""}</b>` : "";
    });
    const xx = Math.max(L, Math.min(W - R, x(t)));
    cur.setAttribute("x1", xx); cur.setAttribute("x2", xx); cur.setAttribute("visibility", "visible");
    tip.innerHTML = `<div style="color:#8b94a7">${new Date(t).toLocaleString()}</div>` + lines.join("<br>");
    tip.classList.remove("hidden");
    tip.style.left = Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8) + "px";
    tip.style.top = e.clientY + 14 + "px";
  };
  svgEl.onmouseleave = () => { cur.setAttribute("visibility", "hidden"); tip.classList.add("hidden"); };
}

// ------------------------------------------------------------------ players
const RACES = { 1: "Human", 2: "Orc", 3: "Dwarf", 4: "Night Elf", 5: "Undead", 6: "Tauren", 7: "Gnome", 8: "Troll", 9: "Goblin", 10: "Blood Elf", 11: "Draenei" };
const CLASSES = { 1: ["Warrior", "#c79c6e"], 2: ["Paladin", "#f58cba"], 3: ["Hunter", "#abd473"], 4: ["Rogue", "#fff569"], 5: ["Priest", "#ffffff"],
  6: ["Death Knight", "#c41f3b"], 7: ["Shaman", "#0070de"], 8: ["Mage", "#69ccf0"], 9: ["Warlock", "#9482c9"], 11: ["Druid", "#ff7d0a"] };
const ZONES = { 1: "Dun Morogh", 3: "Badlands", 4: "Blasted Lands", 8: "Swamp of Sorrows", 10: "Duskwood", 11: "Wetlands", 12: "Elwynn Forest",
  14: "Durotar", 15: "Dustwallow Marsh", 16: "Azshara", 17: "The Barrens", 28: "Western Plaguelands", 33: "Stranglethorn Vale",
  36: "Alterac Mountains", 38: "Loch Modan", 40: "Westfall", 41: "Deadwind Pass", 44: "Redridge Mountains", 45: "Arathi Highlands",
  46: "Burning Steppes", 47: "The Hinterlands", 51: "Searing Gorge", 85: "Tirisfal Glades", 130: "Silverpine Forest",
  139: "Eastern Plaguelands", 141: "Teldrassil", 148: "Darkshore", 215: "Mulgore", 267: "Hillsbrad Foothills", 331: "Ashenvale",
  357: "Feralas", 361: "Felwood", 400: "Thousand Needles", 405: "Desolace", 406: "Stonetalon Mountains", 440: "Tanaris",
  490: "Un'Goro Crater", 493: "Moonglade", 618: "Winterspring", 1377: "Silithus", 1497: "Undercity", 1519: "Stormwind City",
  1537: "Ironforge", 1637: "Orgrimmar", 1638: "Thunder Bluff", 1657: "Darnassus", 2597: "Alterac Valley", 3277: "Warsong Gulch", 3358: "Arathi Basin" };

$("#showBots").addEventListener("change", loadPlayers);
async function loadPlayers() {
  let d;
  try { d = await api("/api/players"); } catch { return; }
  const showBots = $("#showBots").checked;
  const rows = d.players.filter((p) => showBots || p.is_bot !== "1");
  const nBots = d.players.length - d.players.filter((p) => p.is_bot !== "1").length;
  if (!rows.length) {
    $("#playersTbl").innerHTML = `<tr><td class="hint">No players online${nBots ? ` (${nBots} bots – tick “Show bots”)` : ""}.</td></tr>`;
    return;
  }
  $("#playersTbl").innerHTML = `<tr><th>Name</th><th>Level</th><th>Race</th><th>Class</th><th>Zone</th><th>Account</th><th></th></tr>` +
    rows.map((p) => {
      const [cls, col] = CLASSES[p.class] || ["?", "#ccc"];
      const bot = p.is_bot === "1";
      return `<tr><td><b>${esc(p.name)}</b> ${bot ? '<span class="tag">bot</span>' : ""}</td><td>${esc(p.level)}</td>
        <td>${esc(RACES[p.race] || p.race)}</td><td style="color:${col}">${cls}</td>
        <td>${esc(ZONES[p.zone] || "Zone " + p.zone)}</td><td class="mono">${bot ? "" : esc((p.email || "").toLowerCase())}</td>
        <td class="act">${bot ? "" : `
          <button data-p="level" data-n="${esc(p.name)}">Set level</button>
          <button data-p="revive" data-n="${esc(p.name)}">Revive</button>
          <button data-p="recall" data-n="${esc(p.name)}">Send home</button>
          <button data-p="mute" data-n="${esc(p.name)}">Mute</button>
          <button data-p="kick" data-n="${esc(p.name)}" class="danger">Kick</button>`}</td></tr>`;
    }).join("");
}
$("#playersTbl").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-p]");
  if (!b) return;
  const name = b.dataset.n, action = b.dataset.p, body = { name, action };
  if (action === "level") { const v = prompt(`New level for ${name}:`, "60"); if (!v) return; body.level = Number(v); }
  if (action === "mute") { const v = prompt(`Mute ${name} for how many minutes?`, "10"); if (!v) return; body.minutes = Number(v); }
  if (action === "kick" && !confirm(`Kick ${name}?`)) return;
  await act("/api/players", body);
  setTimeout(loadPlayers, 800);
});

// ------------------------------------------------------------------ accounts
async function loadAccounts() {
  let d;
  try { d = await api("/api/accounts"); } catch (e) { toast(e.message, "bad"); return; }
  const gmName = ["player", "moderator", "game master", "admin"];
  $("#accTbl").innerHTML = `<tr><th>Login</th><th>Game account</th><th>GM</th><th>Characters</th><th>Last login</th><th>Created</th><th></th></tr>` +
    d.accounts.map((a) => {
      const email = (a.email || "").toLowerCase();
      return `<tr><td><b class="mono">${esc(email)}</b> ${a.online > 0 ? '<span class="tag ok">online</span>' : ""} ${a.banned > 0 ? '<span class="tag bad">banned</span>' : ""}</td>
      <td class="mono">${esc(a.game_account)}</td>
      <td>${a.gm > 0 ? `<span class="tag gm">${a.gm} – ${gmName[a.gm] || ""}</span>` : '<span class="tag">player</span>'}</td>
      <td>${esc(a.chars)}</td><td>${esc(a.last_login === "NULL" ? "never" : a.last_login)}</td><td>${esc((a.joindate || "").slice(0, 10))}</td>
      <td class="act">
        <button data-a="password" data-e="${esc(email)}">Password</button>
        <button data-a="gm" data-e="${esc(email)}">GM level</button>
        ${a.banned > 0 ? `<button data-a="unban" data-e="${esc(email)}">Unban</button>` : `<button data-a="ban" data-e="${esc(email)}" class="danger">Ban</button>`}
      </td></tr>`;
    }).join("");
}
$("#accTbl").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-a]");
  if (!b) return;
  const email = b.dataset.e, action = b.dataset.a, body = { action, email };
  if (action === "password") { const v = prompt(`New password for ${email} (6–16 characters, no spaces):`); if (!v) return; body.password = v; }
  if (action === "gm") { const v = prompt(`GM level for ${email}: 0 player, 1 moderator, 2 game master, 3 admin`, "0"); if (v === null) return; body.level = Number(v); }
  if (action === "ban") {
    const v = prompt(`Ban ${email} for how long? e.g. 1h, 3d, 2w, or -1 for forever`, "1d"); if (!v) return;
    body.duration = v; body.reason = prompt("Reason (optional):", "") || "";
  }
  await act("/api/accounts", body);
  loadAccounts();
});
$("#newAcc").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await act("/api/accounts", { action: "create", email: $("#naEmail").value.trim(), password: $("#naPass").value, gm: Number($("#naGm").value) });
  if (r && r.ok) { $("#naEmail").value = ""; $("#naPass").value = ""; loadAccounts(); }
});

// ------------------------------------------------------------------ settings
let settings = [], edits = {};
async function loadSettings() {
  try { settings = (await api("/api/settings")).settings; } catch (e) { toast(e.message, "bad"); return; }
  edits = {};
  renderSettings();
}
function renderSettings() {
  const groups = {};
  settings.forEach((s) => (groups[s.group] ||= []).push(s));
  $("#settingsBox").innerHTML = Object.entries(groups).map(([g, list]) => `<div class="sgroup"><h3>${esc(g)}</h3><div class="sgrid">` +
    list.map((s) => {
      const v = edits[s.key] ?? s.value;
      let input;
      if (s.kind === "bool") input = `<label class="switch"><input type="checkbox" data-k="${s.key}" ${v === "1" ? "checked" : ""}><span></span></label>`;
      else if (s.kind === "size") input = `<select data-k="${s.key}">${["Off", "Low", "Normal", "High"].map((o) => `<option ${o === v ? "selected" : ""}>${o}</option>`).join("")}</select>`;
      else input = `<input type="text" inputmode="decimal" data-k="${s.key}" value="${esc(v)}">`;
      const meta = `${esc(s.key)}${s.live ? "" : ' · <span class="tag warn">restart</span>'}${s.mine ? ' · <span class="tag ok">yours</span>' : ""}`;
      return `<div class="srow ${s.key in edits ? "changed" : ""}"><div class="name">${esc(s.label)}<small>${meta}</small></div>${input}</div>`;
    }).join("") + `</div></div>`).join("");
  $("#saveSettings").disabled = !Object.keys(edits).length;
  $("#saveSettings").textContent = Object.keys(edits).length ? `Save & apply (${Object.keys(edits).length})` : "Save & apply";
}
$("#settingsBox").addEventListener("change", (e) => {
  const el = e.target.closest("[data-k]");
  if (!el) return;
  const s = settings.find((x) => x.key === el.dataset.k);
  const v = el.type === "checkbox" ? (el.checked ? "1" : "0") : el.value.trim();
  if (v === s.value) delete edits[s.key]; else edits[s.key] = v;
  renderSettings();
});
$$("#presets button").forEach((b) => b.addEventListener("click", () => {
  const f = b.dataset.preset;
  for (const k of ["Rate.XP.Kill", "Rate.XP.Quest", "Rate.XP.Explore", "Rate.Drop.Money", "Rate.Reputation.Gain", "Rate.Honor"]) {
    const s = settings.find((x) => x.key === k);
    if (s && s.value !== f) edits[k] = f; else delete edits[k];
  }
  renderSettings();
  toast(`${f}× preset filled in for XP, money, reputation and honor. Press “Save & apply”.`);
}));
$("#saveSettings").addEventListener("click", async () => {
  $("#saveSettings").disabled = true;
  const r = await act("/api/settings", { changes: edits }, "Saved.");
  if (r) loadSettings(); else $("#saveSettings").disabled = false;
});

// ------------------------------------------------------------------ bots
async function loadBots() {
  try {
    const d = await api("/api/bots");
    $("#botPop").textContent = d.population || d.error || "";
    const m = /(off|low|medium|high)/i.exec(d.population || "");
    const cur = m ? { off: "Off", low: "Low", medium: "Normal", high: "High" }[m[1].toLowerCase()] : null;
    $$("#botSize button").forEach((b) => b.classList.toggle("on", b.dataset.size === cur));
  } catch { /* shown by toast elsewhere */ }
}
async function loadBotChart() {
  try {
    const m = await getMetrics(24);
    lineChart($("#ch-bots"), [{ name: "Bots", color: "#5aa9ff", pts: m.col("bots") }, { name: "Players", color: "#e8b64c", pts: m.col("players") }], { min0: true });
  } catch { /* ignore */ }
}
$$("#botSize button").forEach((b) => b.addEventListener("click", async () => {
  await act("/api/bots", { size: b.dataset.size, persist: $("#botPersist").checked });
  loadBots();
}));

// ------------------------------------------------------------------ console
const history_ = JSON.parse(localStorage.getItem("fp_hist") || "[]");
let hIdx = history_.length;
function consoleRun(cmd) {
  const out = $("#consoleOut");
  out.insertAdjacentHTML("beforeend", `<span class="cmd">TC&gt; ${esc(cmd)}</span>\n`);
  api("/api/command", { command: cmd }).then((r) => {
    out.insertAdjacentHTML("beforeend", `<span class="${r.ok ? "" : "bad"}">${esc(r.output || "(no output)")}</span>\n\n`);
  }).catch((e) => out.insertAdjacentHTML("beforeend", `<span class="bad">${esc(e.message)}</span>\n\n`))
    .finally(() => { out.scrollTop = out.scrollHeight; });
}
$("#consoleForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const cmd = $("#consoleIn").value.trim();
  if (!cmd) return;
  history_.push(cmd); if (history_.length > 100) history_.shift();
  localStorage.setItem("fp_hist", JSON.stringify(history_)); hIdx = history_.length;
  $("#consoleIn").value = "";
  consoleRun(cmd);
});
$("#consoleIn").addEventListener("keydown", (e) => {
  if (e.key === "ArrowUp" && hIdx > 0) { $("#consoleIn").value = history_[--hIdx]; e.preventDefault(); }
  if (e.key === "ArrowDown") { hIdx = Math.min(history_.length, hIdx + 1); $("#consoleIn").value = history_[hIdx] || ""; e.preventDefault(); }
});
$$(".quick button").forEach((b) => b.addEventListener("click", () => consoleRun(b.dataset.cmd)));

// ------------------------------------------------------------------ logs
let logName = "Server", logPos = -1, logRaw = "";
$$("#logPick button").forEach((b) => b.addEventListener("click", () => {
  $$("#logPick button").forEach((x) => x.classList.toggle("on", x === b));
  logName = b.dataset.log; logPos = -1; logRaw = ""; $("#logOut").textContent = ""; loadLog();
}));
$("#logFilter").addEventListener("input", renderLog);
async function loadLog() {
  let d;
  try { d = await api(`/api/log?file=${logName}&pos=${logPos}`); } catch { return; }
  if (logPos >= 0 && d.pos < logPos) logRaw = ""; // rotated
  if (d.text) { logRaw = (logRaw + d.text).slice(-400000); renderLog(); }
  logPos = d.pos;
}
function renderLog() {
  const f = $("#logFilter").value.toLowerCase();
  const lines = logRaw.split("\n").filter((l) => !f || l.toLowerCase().includes(f)).slice(-3000);
  $("#logOut").innerHTML = lines.map((l) => {
    const cls = /error|fail|crash|assert/i.test(l) ? "bad" : /warn/i.test(l) ? "warn" : "";
    return cls ? `<span class="${cls}">${esc(l)}</span>` : esc(l);
  }).join("\n");
  if ($("#logFollow").checked) $("#logOut").scrollTop = $("#logOut").scrollHeight;
}

// ------------------------------------------------------------------ updates
const UPD_STEPS = [["checking", "Fetch"], ["backup", "Back up DBs"], ["merging", "Merge"], ["building", "Compile"],
  ["countdown", "Warn players"], ["stopping", "Stop"], ["installing", "Install"], ["starting", "Start"], ["done", "Done"]];
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
let updLogPos = -1, updLogRaw = "", updCfgLoaded = false, updRunning = false;
$("#updHour").innerHTML = Array.from({ length: 24 }, (_, h) => `<option value="${h}">${String(h).padStart(2, "0")}:00</option>`).join("");
const fmtTime = (t) => t ? new Date(t * 1000).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "never";

async function loadUpdates() {
  let d;
  try { d = await api("/api/updates"); } catch { return; }
  const c = d.check, job = d.job || {};
  updRunning = !!job.running;
  setUpdBadge(c);

  // versions
  const st = $("#updStatus");
  if (!c) { st.className = "tag"; st.textContent = "not checked yet"; }
  else if (c.error) { st.className = "tag bad"; st.textContent = "check failed"; }
  else if (c.up_to_date) { st.className = "tag ok"; st.textContent = "up to date"; }
  else if (c.resume) { st.className = "tag warn"; st.textContent = updRunning ? "installing" : "unfinished update"; }
  else if (!c.clean_merge) { st.className = "tag bad"; st.textContent = "update conflicts with local changes"; }
  else { st.className = "tag warn"; st.textContent = `${c.commit_count} update${c.commit_count === 1 ? "" : "s"} available`; }
  $("#updVersions").innerHTML = c && c.local ? `
    <span class="k">Installed</span><span><b class="mono">${esc(c.local.sha)}</b> ${esc(c.local.date)} · ${esc(c.local.subject.slice(0, 120))}</span>
    <span class="k">Branch</span><span class="mono">${esc(c.local.branch)}</span>
    <span class="k">Upstream</span><span><b class="mono">${esc(c.upstream.sha)}</b> ${esc(c.upstream.date)} · ${esc(c.upstream.subject.slice(0, 120))}</span>
    ${c.new_client_builds && c.new_client_builds.length ? `<span class="k">New clients</span><span>accepts build ${c.new_client_builds.map(esc).join(", ")} after updating</span>` : ""}
    ${c.sql_files ? `<span class="k">Database</span><span>${c.sql_files} SQL update file(s), applied at the next start</span>` : ""}` : "";
  $("#updChecked").textContent = c ? `Last checked ${fmtTime(c.checked_at)}${c.error ? " – " + c.error : ""}${c.dirty ? " · the source has uncommitted changes, install is blocked" : ""}` : "";
  $("#updBranch").textContent = d.config.upstream_branch;
  $("#updBackupDir").textContent = d.backup_dir;
  $("#updCheck").disabled = updRunning;
  $("#updInstall").disabled = updRunning || !c || c.error || c.up_to_date || !c.clean_merge || c.dirty;
  $("#updInstall").textContent = c && c.resume && !updRunning ? "Resume update" : "Install update";
  $("#updRollback").disabled = updRunning || !d.can_rollback;
  $("#updRollback").title = d.can_rollback ? `Back to ${d.prev.commit.slice(0, 10)} (installed before ${fmtTime(d.prev.t)})` : "No previous version kept yet";

  // schedule
  if (!updCfgLoaded) {
    const k = d.config;
    $("#updAuto").checked = !!k.update_auto_check; $("#updAutoInstall").checked = !!k.update_auto_install;
    $("#updDay").value = k.update_check_weekday; $("#updHour").value = k.update_check_hour;
    $("#updAutoDelay").value = k.update_install_delay;
    updCfgLoaded = true;
  }
  $("#updNext").textContent = d.next_check ? `Next check: ${fmtTime(d.next_check)}` : "Weekly check is off.";

  // job
  const phase = job.phase || "";
  const ph = $("#updPhase");
  ph.className = "tag " + (updRunning ? "warn" : phase === "done" ? "ok" : ["failed", "interrupted"].includes(phase) ? "bad" : "");
  ph.textContent = phase ? `${job.action || ""} · ${phase}${job.detail ? ": " + job.detail : ""}` : "no update has run yet";
  const idx = UPD_STEPS.findIndex(([p]) => p === phase);
  $("#updSteps").innerHTML = job.action === "rollback" && !phase ? "" : UPD_STEPS.map(([p, label], i) => {
    let cls = "";
    if (phase === "done") cls = "done";
    else if (["failed", "interrupted"].includes(phase)) cls = "";
    else if (idx >= 0) cls = i < idx ? "done" : i === idx ? "now" : "";
    return `<li class="${cls}">${label}</li>`;
  }).join("");
  if (["failed", "interrupted"].includes(phase)) $("#updSteps").insertAdjacentHTML("beforeend", `<li class="bad">${esc(phase)}</li>`);
  if (phase === "interrupted" && c && c.resume) ph.textContent += " – press Resume update to continue";

  // log
  try {
    const l = await api(`/api/log?file=Update&pos=${updLogPos}`);
    if (updLogPos >= 0 && l.pos < updLogPos) updLogRaw = "";
    if (l.text) {
      updLogRaw = (updLogRaw + l.text).slice(-200000);
      const out = $("#updLog");
      const atEnd = out.scrollTop + out.clientHeight >= out.scrollHeight - 30;
      out.innerHTML = updLogRaw.split("\n").map((ln) => /error|fail|conflict/i.test(ln) ? `<span class="bad">${esc(ln)}</span>`
        : /^=== /.test(ln) ? `<span class="cmd">${esc(ln)}</span>` : esc(ln)).join("\n");
      if (atEnd || updLogPos < 0) out.scrollTop = out.scrollHeight;
    }
    updLogPos = l.pos;
    if (!updLogRaw) $("#updLog").textContent = "(no update log yet)";
  } catch { /* ignore */ }

  // commits
  const commits = (c && c.commits) || [];
  $("#updConflicts").innerHTML = c && c.conflicts && c.conflicts.length
    ? `<p class="err">Conflicting files (install is blocked; these need a manual merge):</p><pre class="term" style="height:auto">${c.conflicts.map(esc).join("\n")}</pre>` : "";
  $("#updCommits").innerHTML = commits.length
    ? `<tr><th>Commit</th><th>Date</th><th>Change</th></tr>` + commits.map((x) =>
      `<tr><td class="mono">${esc(x.sha)}</td><td style="white-space:nowrap">${esc(x.date)}</td><td>${esc(x.subject)}</td></tr>`).join("")
    : `<tr><td class="hint">${c ? (c.up_to_date ? "Nothing new – you have everything upstream has." : "No changes listed.") : "Press “Check now”."}</td></tr>`;
}

function setUpdBadge(c) {
  const b = $("#updBadge");
  const n = c && !c.error && !c.up_to_date ? c.commit_count : 0;
  b.classList.toggle("hidden", !n);
  b.textContent = n || "";
}

$("#updCheck").addEventListener("click", async () => {
  $("#updCheck").disabled = true; $("#updCheck").textContent = "Checking…";
  await act("/api/updates", { action: "check" });
  $("#updCheck").textContent = "Check now";
  loadUpdates();
});
$("#updInstall").addEventListener("click", async () => {
  const delay = Number($("#updDelay").value);
  if (!confirm(`Install the update now?\n\nIt backs up the databases and compiles first (the game stays up, often 30–90 minutes), ` +
    `then ${delay ? `warns players and restarts after ${delay / 60} min` : "restarts the servers right away"}.`)) return;
  await act("/api/updates", { action: "install", delay });
  updLogPos = -1; updLogRaw = "";
  loadUpdates();
});
$("#updRollback").addEventListener("click", async () => {
  const delay = Number($("#updDelay").value);
  if (!confirm("Roll back to the version from before the last update?\n\nThe servers restart. Database updates from the newer " +
    "version stay. The backup made before the update is in the backup folder if you need it.")) return;
  await act("/api/updates", { action: "rollback", delay });
  updLogPos = -1; updLogRaw = "";
  loadUpdates();
});
$("#updSaveCfg").addEventListener("click", async () => {
  if ($("#updAutoInstall").checked && !$("#updAuto").checked) { toast("Automatic install needs the weekly check on.", "bad"); return; }
  await act("/api/updates", {
    action: "config", update_auto_check: $("#updAuto").checked, update_auto_install: $("#updAutoInstall").checked,
    update_check_weekday: Number($("#updDay").value), update_check_hour: Number($("#updHour").value),
    update_install_delay: Number($("#updAutoDelay").value),
  });
  loadUpdates();
});

// ------------------------------------------------------------------ start
openApp().catch(showLogin);
