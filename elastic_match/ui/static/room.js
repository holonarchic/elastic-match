// The control room's page. It draws what /api/state says and nothing else: a process lights up when it runs,
// and a card travels when its job is in another bucket than last time. The rules are in docs/ui-design.md.
"use strict";
const TOKEN = document.body.dataset.token;
const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const calm = matchMedia("(prefers-reduced-motion:reduce)").matches;
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const web = u => /^https?:\/\//i.test(u || "") ? esc(u) : "";

const GLYPH = {
 watch:'<circle class="breathe" cx="16" cy="16" r="5"/><path d="M3 16c7-12 19-12 26 0-7 12-19 12-26 0z"/>',
 find:'<circle cx="16" cy="16" r="13"/><path class="spin" d="M16 16V4"/><circle cx="21" cy="19" r="1"/><circle cx="10" cy="12" r="1"/>',
 sort:'<path class="b1" d="M4 8h15"/><path class="b2" d="M4 16h10"/><path class="b3" d="M4 24h18"/>',
 score:'<path d="M4 23a12 12 0 1 1 24 0"/><path class="needle" d="M16 23V13"/>',
 choose:'<path d="M4 27h24M7 21h18"/><path class="scan" d="M16 5v9M12 10l4 4 4-4"/>',
 check:'<path d="M7 3h18v26H7zM11 10h10M11 16h10M11 22h6"/><path class="scan" d="M3 16h26"/>',
 write:'<path class="draw" d="M4 25c5-9 6 3 11-3s6 4 12-2"/><path d="M19 13l7-8 3 3-8 7-3 1z"/>',
 send:'<path class="fly" d="M4 16L27 5l-7 22-5-9zM15 18L27 5"/>',
 mail:'<path d="M4 9h24v17H4z"/><path class="flap" d="M4 9l12 10L28 9"/>'};
const ICON = {stop:'<rect x="8" y="8" width="16" height="16" rx="2"/>',link:'<path d="M13 7H6v19h19v-7M18 5h9v9M27 5L14 18"/>',page:'<path d="M8 3h11l6 6v20H8zM19 3v6h6M12 16h9M12 21h9"/>',cross:'<path d="M8 8l16 16M24 8L8 24"/>',again:'<path d="M26 16a10 10 0 1 1-3-7M24 3v7h-7"/>',plus:'<path d="M16 6v20M6 16h20"/>',minus:'<path d="M6 16h20"/>',fit:'<path d="M4 11V4h7M21 4h7v7M28 21v7h-7M11 28H4v-7M11 13h10v6H11z"/>',aim:'<circle cx="16" cy="16" r="9"/><circle cx="16" cy="16" r="2.5" fill="currentColor"/><path d="M16 2v6M16 24v6M2 16h6M24 16h6"/>',pause:'<path d="M11 7v18M21 7v18"/>',play:'<path d="M10 6l16 10-16 10z"/>',next:'<path d="M7 7l13 9-13 9zM26 7v18"/>',shrink:'<path d="M27 5l-9 9M18 6v8h8M5 27l9-9M14 26v-8H6"/>',grow:'<path d="M19 5h8v8M27 5l-9 9M13 27H5v-8M5 27l9-9"/>',
 clock:'<circle cx="16" cy="16" r="12"/><path d="M16 9v7l5 3"/>',step:'<path d="M5 8l10 8-10 8zM21 8v16M27 8v16"/>',loop:'<rect x="4" y="8" width="24" height="16" rx="8"/><circle cx="12" cy="8" r="2.6" fill="currentColor"/><circle cx="20" cy="24" r="2.600" fill="currentColor"/>',cols:'<path d="M5 6h5v20H5zM14 6h5v13h-5zM23 6h5v8h-5z"/>',
 tick:'<path d="M6 17l7 7L26 9"/>',aside:'<path d="M5 15h6l2 4h6l2-4h6v11H5zM16 4v9M12 9l4 4 4-4"/>',you:'<path d="M4 6h24v16H15l-6 6v-6H4zM16 10v5M16 18.400v.2"/>'};
const icon = k => `<svg class="g" viewBox="0 0 32 32" aria-hidden="true">${ICON[k] || GLYPH[k]}</svg>`;
const key = (k, label, attrs = "", cls = "") =>
  `<button class="key ${cls}" ${attrs} data-tip="${esc(label)}" aria-label="${esc(label)}">${icon(k)}</button>`;

// Processes and buckets alternate around one loop. A bucket has the id of the process that empties it.
const BUCKET = {sort: "Found", score: "Sorted", choose: "Scored", check: "Picked", write: "Form read", send: "Ready",
  mail: "Sent", done: "Replied", aside: "Set aside", you: "Needs you"};
const TOP = ["find", "b-sort", "sort", "b-score", "score", "b-choose", "choose", "b-check"];
const LOW = ["b-done", "mail", "b-mail", "send", "b-send", "write", "b-write", "check"];
const SEQ = ["watch", ...TOP, ...[...LOW].reverse()], MID = ["watch", "b-aside", "log", "b-you"];
const EDGES = [...SEQ.map((a, i) => [a, SEQ[(i + 1) % SEQ.length]]), ["sort", "b-aside"], ["write", "b-you"]];
const DOING = {find: "Finding jobs", sort: "Sorting", score: "Scoring fit", choose: "Picking the best", check: "Reading forms",
  write: "Writing resumes", send: "Submitting", mail: "Checking replies"};
const GAP = 104, FLIGHTS = 8;       // more cards than this changing bucket at once just appear in place

const view = $("#view"), world = $("#world"), U = {}, opened = new Set(), seen = {}, cards = {}, at = {}, flights = new Set();
const cam = {x: 0, y: 0, s: .4, tx: 0, ty: 0, ts: .4};
let S = null, cur = "watch", moving = null, follow = true, autoOpen = false, mine = null, cardOpen = null, asking = null;
let startedAt = 0, quiet = 0, toastTimer = 0;

const phone = () => innerWidth < 700;
const mix = (a, b, k) => a + (b - a) * k;
const ease = t => t < .5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2;
const step = id => S.steps.find(s => s.id === id);
const inBucket = b => S.flow.cards.filter(c => c.bucket === b);
// Only rewrite a block when it changed, so a control doesn't vanish under the pointer.
function put(k, node, html) {
  if (!node || seen[k] === html) return false;
  if (node.contains(document.activeElement) && document.activeElement.matches("input, select")) return false;
  node.innerHTML = html;
  seen[k] = html;
  return true;
}

// --- talking to the program -------------------------------------------------------------------

async function api(path, body) {
  const r = await fetch(path, {method: body ? "POST" : "GET", headers: {"X-Token": TOKEN}, body: body ? JSON.stringify(body) : undefined});
  return r.json();
}
async function send(path, body) {
  let r;
  try { r = await api(path, body); } catch { return toast("Elastic Match isn't answering."); }
  if (r.status && !["ok", "partial"].includes(r.status)) toast(r.notes || "Couldn't do that: " + r.status.replaceAll("_", " "));
  await refresh();
  return r;
}
function toast(text) {
  $("#toast").textContent = text;
  $("#toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("#toast").hidden = true; }, 7000);
}
// Words, not an icon: these are the steps that can't be undone.
function sure(text, yes) {
  const d = $("#ask");
  d.firstElementChild.textContent = text;
  d.querySelector("[value=yes]").textContent = yes;
  d.returnValue = "no";
  d.showModal();
  return new Promise(done => d.addEventListener("close", () => done(d.returnValue === "yes"), {once: true}));
}
const allowSubmitting = () => sure("Elastic Match will submit real applications in your name, without asking each time.", "Allow submitting");

// --- the units ----------------------------------------------------------------------------------

function closedSize(id) {
  return id === "watch" ? [250, 150] : id === "log" ? [520, 250] : id === "b-aside" || id === "b-you" ? [440, 250] : id[0] === "b" ? [284, 430] : [262, 190];
}
function openSize(id) {
  if (id === "log") return [760, U.log.el.querySelector(".log").offsetHeight + 90];
  if (id === "b-aside" || id === "b-you") return [700, 260];
  if (id[0] === "b") return [620, 440];
  return [900, U[id].el.querySelector(".inner").offsetHeight + 212];
}

function build() {
  const parts = s => s.parts.map(([name, help]) => `<div class="step"><b>${esc(name)}</b><span>${esc(help)}</span></div>`).join("");
  const wide = n => n === 1 ? "one" : n % 3 === 0 && n < 7 ? "three" : "";
  world.innerHTML = EDGES.map((e, i) => `<div class="edge" data-e="${i}"><i></i></div>`).join("")
    + EDGES.map((e, i) => `<div class="head" data-h="${i}"></div>`).join("")
    + S.steps.map(s => `<div class="gate" data-g="${s.id}"></div>`).join("") + '<div id="token"></div>'
    + `<section class="u p round" data-u="watch"><div class="hd">${icon("watch")}<b>Watching</b></div><div class="say"></div></section>`
    + S.steps.map(s => `<section class="u p" data-u="${s.id}">
      <button class="hd" data-grow="${s.id}" aria-label="Open or close ${esc(s.title)}">${icon(s.id)}<b>${esc(s.title)}</b></button><div class="say"></div>
      <div class="inner"><div class="steps ${wide(s.parts.length)}">${parts(s)}</div><div class="limits"></div><div class="report" hidden></div></div>
      <div class="ft"><span class="dots">${s.parts.slice(0, 5).map(() => "<i></i>").join("")}</span>${key("play", "Run it now", `data-run="${s.id}" hidden`)}${key("grow", "Open", `data-grow="${s.id}" id="g-${s.id}"`)}
        <button class="sw" role="switch" data-sw="${s.id}" data-tip="Stop or resume" aria-label="${esc(s.title)} runs by itself"></button></div>
      <div class="bar"><i></i></div></section>`).join("")
    + Object.entries(BUCKET).map(([id, name]) => `<section class="u b ${id === "aside" || id === "you" ? "mid" : ""}" data-u="b-${id}">
      <div class="hd" data-grow="b-${id}">${ICON[id] ? icon(id) : ""}<b>${name}</b><span class="n"></span>${key("grow", "Open", `data-grow="b-${id}" id="g-b-${id}"`)}</div>
      <div class="body"><div class="asks" hidden></div><div class="list"></div><div class="rest"></div></div></section>`).join("")
    + `<section class="u b" data-u="log"><div class="hd" data-grow="log">${icon("clock")}<b>History</b><span class="n"></span>${key("grow", "Open", 'data-grow="log" id="g-log"')}</div><div class="log"></div></section>`;
  $$("[data-u]").forEach(el => {
    const id = el.dataset.u, [w, h] = closedSize(id);
    U[id] = {id, el, w, h, x: 0, y: 0, k: 0};
  });
  $("#dock").innerHTML = key("step", "Pause after every process", 'id="hold" role="switch"') + key("grow", "Open each process as it runs", 'id="auto" role="switch"')
    + key("play", "Start", 'id="go"', "big") + key("stop", "Stop what is running", 'id="halt"') + key("aim", "Follow what is running", 'id="follow" role="switch"')
    + key("fit", "See everything", 'id="fit"');
  $("#zoom").innerHTML = key("plus", "Zoom in", 'id="zin"', "tipr") + "<span></span>" + key("minus", "Zoom out", 'id="zout"', "tipr");
  $("#map").innerHTML = Object.keys(U).map(id => `<i class="${id[0] === "b" || id === "log" ? "b" : ""}" data-m="${id}"></i>`).join("") + "<u></u>";
  layout();
  overview();
  Object.assign(cam, {x: cam.tx, y: cam.ty, s: cam.ts});
}

// Units push their neighbours along when they grow. The canvas has room, so nothing is ever covered.
function layout() {
  const tall = (ids, least) => Math.max(least, ...ids.map(id => U[id].h / 2));
  const top = tall(TOP, 215), mid = tall(MID, 125), low = tall(LOW, 215);
  const midY = top + 100 + mid, lowY = midY + mid + 100 + low;
  const span = r => r.reduce((t, id, i) => t + U[id].w * (i && i < r.length - 1 ? 1 : .5), 0) + GAP * (r.length - 1);
  const reach = Math.max(span(TOP), span(LOW), U.watch.w / 2 + 60 + U["b-aside"].w + 60 + U.log.w + 60 + U["b-you"].w);
  for (const [row, y] of [[TOP, 0], [LOW, lowY]]) {
    const gap = GAP + (reach - span(row)) / (row.length - 1);
    let x = -U[row[0]].w / 2;
    for (const id of row) { U[id].x = x + U[id].w / 2; U[id].y = y; x += U[id].w + gap; }
  }
  // The side buckets stay under and over the process they branch from while there is room for History between them.
  const a = U["b-aside"], l = U.log, b = U["b-you"], left = U.watch.w / 2 + 60;
  Object.assign(U.watch, {x: 0, y: midY});
  a.x = Math.max(left + a.w / 2, U.sort.x);
  b.x = Math.max(U.write.x, a.x + a.w / 2 + 60 + l.w + 60 + b.w / 2);
  l.x = (a.x + a.w / 2 + b.x - b.w / 2) / 2;
  a.y = l.y = b.y = midY;
  U.size = {r: reach, h: lowY};
  for (const id of [...SEQ, "b-aside", "b-you", "log"]) {
    const u = U[id];
    Object.assign(u.el.style, {left: u.x - u.w / 2 + "px", top: u.y - u.h / 2 + "px", width: u.w + "px", height: u.h + "px"});
  }
  EDGES.forEach(([from, to], i) => {
    const p = U[from], q = U[to], edge = $(`[data-e="${i}"]`), head = $(`[data-h="${i}"]`), v = Math.abs(p.y - q.y) > 1;
    let box, tip, turn;
    if (v) {
      const d = Math.sign(q.y - p.y), y1 = p.y + d * p.h / 2, y2 = q.y - d * q.h / 2;
      box = [p.x - 9, Math.min(y1, y2), 18, Math.abs(y2 - y1)]; tip = [p.x, y2 - d * 24]; turn = d > 0 ? 135 : -45;
    } else {
      const d = Math.sign(q.x - p.x), x1 = p.x + d * p.w / 2, x2 = q.x - d * q.w / 2;
      box = [Math.min(x1, x2), p.y - 9, Math.abs(x2 - x1), 18]; tip = [x2 - d * 24, p.y]; turn = d > 0 ? 45 : -135;
    }
    edge.classList.toggle("v", v);
    edge.dataset.d = v ? Math.sign(q.y - p.y) : Math.sign(q.x - p.x);
    edge.style.cssText = `left:${box[0]}px;top:${box[1]}px;width:${box[2]}px;height:${box[3]}px`;
    head.style.cssText = `left:${tip[0]}px;top:${tip[1]}px;transform:rotate(${turn}deg)`;
    const gate = i < SEQ.length && $(`[data-g="${to}"]`);
    if (gate) {
      gate.classList.toggle("flat", v);
      gate.style.left = box[0] + box[2] / 2 + "px";
      gate.style.top = box[1] + box[3] / 2 + "px";
    }
  });
}

function grow(dt) {
  let changed = false;
  for (const id of [...SEQ, "b-aside", "b-you", "log"]) {
    const u = U[id], open = opened.has(id), k = calm ? +open : open ? Math.min(1, u.k + dt / 450) : Math.max(0, u.k - dt / 450), e = ease(k);
    if (k !== u.k) {
      u.k = k;
      u.el.classList.toggle("wide", k > .5);
      const inner = u.el.querySelector(".inner");
      if (inner) { inner.style.visibility = k > .3 ? "visible" : "hidden"; inner.style.opacity = Math.max(0, (k - .4) / .6); }
    }
    const small = closedSize(id), big = k ? openSize(id) : small, w = mix(small[0], big[0], e);
    let h = mix(small[1], big[1], e);
    const body = u.el.querySelector(".body");
    if (body) h = Math.max(h, body.offsetHeight + 88);
    if (Math.abs(w - u.w) > .1 || Math.abs(h - u.h) > .1) { u.w = w; u.h = h; changed = true; }
  }
  if (changed) { layout(); rest(); }
}

function toggle(id, on = !opened.has(id)) {
  if (!U[id] || id === "watch") return;
  on ? opened.add(id) : opened.delete(id);
  const g = $("#g-" + id), label = on ? "Close" : "Open";
  g.innerHTML = icon(on ? "shrink" : "grow");
  g.dataset.tip = label;
  g.setAttribute("aria-label", label);
  g.setAttribute("aria-expanded", on);
  const run = U[id].el.querySelector("[data-run]");
  if (run) run.hidden = !on;
  if (id === "b-you" && on) loadQuestions();
}

// --- the camera: follows the work until the person takes it ------------------------------------------

function frame(ids, most = 1.15) {
  const us = ids.map(id => U[id]), a = Math.min(...us.map(u => u.x - u.w / 2)), b = Math.min(...us.map(u => u.y - u.h / 2));
  const c = Math.max(...us.map(u => u.x + u.w / 2)), d = Math.max(...us.map(u => u.y + u.h / 2));
  const top = phone() ? 92 : 122, low = innerWidth > 900 ? 146 : phone() ? 96 : 118, side = innerWidth > 900 ? 46 : 18;
  const H = Math.max(120, innerHeight - top - low), s = Math.max(.08, Math.min(most, (innerWidth - 2 * side) / (c - a), H / (d - b)));
  cam.ts = s; cam.tx = innerWidth / 2 - (a + c) / 2 * s; cam.ty = top + H / 2 - (b + d) / 2 * s;
}
const overview = () => frame([...SEQ, "b-aside", "b-you", "log"]);
function aim() {
  const id = moving || cur, i = SEQ.indexOf(id);
  if (id === "watch") return phone() ? frame(["b-done", "watch", "find"], .8) : overview();     // everything is too small to read there
  const around = phone() ? [id, SEQ[(i + 1) % SEQ.length]] : [SEQ[i - 1], id, SEQ[(i + 1) % SEQ.length]];
  frame(around.filter(k => U[k].y === U[id].y));
}
function camera(dt) {
  if (follow) aim(); else if (mine) frame([mine], 1.1);
  // Glide in log-zoom about the middle of the screen, so a long move feels like one motion.
  const k = calm ? 1 : 1 - Math.exp(-dt / 260), cx = innerWidth / 2, cy = innerHeight / 2;
  const x = mix((cx - cam.x) / cam.s, (cx - cam.tx) / cam.ts, k), y = mix((cy - cam.y) / cam.s, (cy - cam.ty) / cam.ts, k);
  cam.s = Math.exp(mix(Math.log(cam.s), Math.log(cam.ts), k));
  cam.x = cx - x * cam.s; cam.y = cy - y * cam.s;
  world.style.transform = `translate(${cam.x}px,${cam.y}px) scale(${cam.s})`;
  let grid = 36 * cam.s;
  while (grid < 20) grid *= 2;
  view.style.backgroundSize = `${grid}px ${grid}px`;
  view.style.backgroundPosition = `${cam.x}px ${cam.y}px`;
  const far = world.classList.contains("far");
  if (far ? cam.s > .56 : cam.s < .5) world.classList.toggle("far");
  $("#zoom span").textContent = Math.round(cam.s * 100) + "%";
  drawMap();
}
function mapScale() {
  const f = Math.min(212 / (U.size.r + 300), 92 / (U.size.h + 440));
  return [f, 118 - U.size.r / 2 * f, 56 - U.size.h / 2 * f];
}
function drawMap() {
  const m = $("#map");
  if (!m.offsetWidth) return;
  const [f, ox, oy] = mapScale();
  for (const e of m.children) {
    const u = U[e.dataset.m];
    const [x, y, w, h] = u ? [u.x - u.w / 2, u.y - u.h / 2, u.w, u.h] : [-cam.x / cam.s, -cam.y / cam.s, innerWidth / cam.s, innerHeight / cam.s];
    e.style.cssText = `left:${ox + x * f}px;top:${oy + y * f}px;width:${w * f}px;height:${h * f}px`;
  }
}
function take() {
  if (!follow && !mine) return;
  follow = false; mine = null;
  Object.assign(cam, {tx: cam.x, ty: cam.y, ts: cam.s});
  $("#follow").setAttribute("aria-checked", false);
}
function zoomAt(x, y, factor, now) {
  take();
  const s = Math.max(.1, Math.min(2.4, cam.ts * factor)), r = s / cam.ts;
  cam.tx = x - (x - cam.tx) * r; cam.ty = y - (y - cam.ty) * r; cam.ts = s;
  if (now) Object.assign(cam, {x: cam.tx, y: cam.ty, s});
}
function pan(dx, dy) { take(); cam.tx += dx; cam.ty += dy; cam.x += dx; cam.y += dy; }

// --- motion ---------------------------------------------------------------------------------------

// The units something passes on its way. Work goes forward round the loop; anything put back goes straight there.
function route(a, b) {
  const side = {"b-aside": "sort", "b-you": "write"}, last = side[b], i = SEQ.indexOf(a), j = SEQ.indexOf(last || b);
  if (a === "b-you" && (b === "b-send" || b === "b-mail")) return [a, ...SEQ.slice(SEQ.indexOf("write"), j + 1)];
  if (i < 0 || j < 0 || j < i || a === b) return [a, b];
  return [...SEQ.slice(i, j + 1), ...(last ? [b] : [])];
}
function around(a, b) {            // the marker always goes forward, through Watching when it starts a new round
  const out = [a];
  for (let i = SEQ.indexOf(a); SEQ[i] !== b;) { i = (i + 1) % SEQ.length; out.push(SEQ[i]); }
  return out;
}
const leg = (p, q) => Math.hypot(U[q].x - U[p].x, U[q].y - U[p].y);
const distance = ids => ids.slice(1).reduce((t, id, i) => t + leg(ids[i], id), 0);
function along(ids, t) {
  let d = t * distance(ids);
  for (let i = 0; i < ids.length - 1; i++) {
    const n = leg(ids[i], ids[i + 1]), p = U[ids[i]], q = U[ids[i + 1]];
    if (d <= n || i === ids.length - 2) { const k = n ? Math.min(1, d / n) : 1; return {x: mix(p.x, q.x, k), y: mix(p.y, q.y, k)}; }
    d -= n;
  }
  return {x: U[ids[0]].x, y: U[ids[0]].y};
}
const mark = q => { $("#token").style.transform = `translate(${q.x}px,${q.y}px)`; };
function rest() { if (!moving) mark(U[cur]); }
function spot(el, bucket) {        // where a card is on the canvas; one that isn't shown counts as its bucket's middle
  const r = el.getBoundingClientRect();
  return r.width ? {x: (r.left + r.width / 2 - cam.x) / cam.s, y: (r.top + r.height / 2 - cam.y) / cam.s} : {x: U[bucket].x, y: U[bucket].y};
}

function goTo(to) {
  if (to === (moving || cur)) return;
  if (moving) { flights.forEach(f => f.token && end(f)); }
  const from = cur, ids = around(from, to);
  if (autoOpen) { toggle(from, false); toggle(to, true); }
  if (calm) { cur = to; return rest(); }
  moving = to;
  const lit = ids.slice(1).map((b, i) => $(`[data-e="${EDGES.findIndex(e => e[0] === ids[i] && e[1] === b)}"]`));
  lit.forEach(e => e.classList.add("on"));
  flights.add({token: true, ids, t0: performance.now(), ms: Math.min(1700, 700 + distance(ids) * .5), done() {
    lit.forEach(e => e.classList.remove("on"));
    cur = to; moving = null; rest(); draw();
  }});
}
function end(f) { flights.delete(f); f.done(); }

function fly(el, from, fromSpot, to, delay) {
  const ghost = el.cloneNode(true), ids = route(from, to);
  ghost.querySelectorAll("[id]").forEach(x => x.removeAttribute("id"));
  ghost.removeAttribute("id");
  delete ghost.dataset.card;
  ghost.className = "card fly";
  ghost.hidden = true;
  world.append(ghost);
  el.ghost?.done();
  el.style.visibility = "hidden";
  const f = {el, ghost, ids, to, from: fromSpot, t0: performance.now() + delay, ms: Math.min(2400, 850 + distance(ids) * .7), done() {
    ghost.remove(); flights.delete(f);
    if (el.ghost === f) { el.ghost = null; el.style.visibility = ""; }
  }};
  el.ghost = f;
  flights.add(f);
}
function travel(f, now) {
  const t = Math.min(1, (now - f.t0) / f.ms);
  if (t < 0) return;
  const e = t < .5 ? 2 * t * t : 1 - 2 * (1 - t) * (1 - t);
  if (f.token) mark(along(f.ids, e));
  else {
    const q = along(f.ids, Math.max(0, Math.min(1, (e - .12) / .76))), z = spot(f.el, f.to);
    let p = q;
    if (e < .12) p = {x: mix(f.from.x, q.x, e / .12), y: mix(f.from.y, q.y, e / .12)};
    if (e > .88) p = {x: mix(q.x, z.x, (e - .88) / .12), y: mix(q.y, z.y, (e - .88) / .12)};
    f.ghost.hidden = false;
    f.at = p;
    f.ghost.style.transform = `translate(${p.x}px,${p.y}px) translate(-50%,-50%) scale(${1 + .07 * Math.sin(Math.PI * t)})`;
  }
  if (t >= 1) end(f);
}

let last = performance.now();
function tick(now) {
  requestAnimationFrame(tick);         // first, so one bad frame can't stop the page from moving for good
  const dt = Math.max(0, Math.min(60, now - last));       // the first frame can be stamped before this script ran
  last = now;
  grow(dt);
  camera(dt);
  flights.forEach(f => travel(f, now));
  $$(".edge.on").forEach(e => {
    const o = now / 14 * e.dataset.d;
    e.firstChild.style.backgroundPosition = e.classList.contains("v") ? `0 ${o}px` : `${o}px 0`;
  });
  if (S?.pilot.job) $$(".sec").forEach(e => { e.textContent = span((Date.now() - startedAt) / 1000); });
}
function span(s) {
  s = Math.max(0, Math.round(s));
  if (s < 60) return s + " s";
  if (s < 3600) return Math.floor(s / 60) + " min " + (s % 60) + " s";
  return Math.floor(s / 3600) + " h " + Math.floor(s % 3600 / 60) + " min";
}

// --- the cards --------------------------------------------------------------------------------------

const TILES = ["#0a66c2", "#8f5849", "#5f4b8b", "#057642", "#915907", "#44546a", "#b24020", "#0b7285"];
const tile = name => TILES[[...name].reduce((n, c) => (n * 31 + c.codePointAt(0)) >>> 0, 7) % TILES.length];

function cardHtml(c) {
  const a = c.app, busy = S.pilot.job ? "disabled" : "", keys = [];
  const act = (k, label, what) => keys.push(key(k, label, `data-do="${what}" data-app="${a.id}"`));
  if (web(c.url)) keys.push(`<a class="key" href="${web(c.url)}" target="_blank" rel="noreferrer noopener" data-tip="Open the posting" aria-label="Open the posting">${icon("link")}</a>`);
  if (!a && ["choose", "score"].includes(c.bucket)) keys.push(key("plus", "Apply to this", `data-queue="${esc(c.id)}"`));
  if (a?.resume) keys.push(`<a class="key" href="/resume?app=${a.id}&t=${TOKEN}" target="_blank" rel="noreferrer" data-tip="Open the resume" aria-label="Open the resume">${icon("page")}</a>`);
  let field = "";
  if (a && ["queued", "ready", "parked"].includes(a.state)) {
    if (!a.resume) keys.push(key("write", "Write the resume", `data-write="${a.id}" ${busy}`));
    if (a.asks) keys.push(key("you", "Answer its questions", "data-answer"));
    if (a.state === "parked") act("again", "Try again", "retry");
    act("tick", "I sent it myself", "submitted");
    act("cross", "Remove", "withdraw");
  } else if (a?.state === "unconfirmed") {
    act("tick", "Yes, it was sent", "submitted");
    act("again", "No, send it again", "not_sent");
  } else if (a && ["submitted", "interviewing", "ghosted"].includes(a.state)) {
    field = `<div class="ans"><select data-outcome="${a.id}" aria-label="Record a reply"><option value="">Record a reply</option><option value="callback">Callback</option>
      <option value="interview">Interview</option><option value="offer">Offer</option><option value="rejected">Rejection</option></select></div>`;
  }
  if (a?.code) field += `<div class="ans"><input id="code-${a.id}" aria-label="Security code" placeholder="Security code" autocomplete="off">${key("tick", "Send the code", `data-code="${a.id}"`)}</div>`;
  const own = a && ["queued", "parked"].includes(a.state) && !S.valves.channels.includes(a.channel) ? "You submit this one yourself." : "";
  const facts = [[c.place, c.pay].filter(Boolean).join(". "), c.fit, c.missing.length ? "Missing: " + c.missing.join(", ") : "", own].filter(Boolean);
  return `<div class="t"><i style="background:${tile(c.company)}">${esc([...c.company][0].toUpperCase())}</i><b>${esc(c.title)}</b><em>${c.score ?? ""}</em><small>${esc(c.note || c.company)}</small></div>
    <div class="more"><div>${c.note ? `<p><b>${esc(c.note)}.</b> ${esc(c.company)}</p>` : ""}${facts.map(f => `<p>${esc(f)}</p>`).join("")}${field}<div class="do">${keys.join("")}</div></div></div>`;
}

function drawCards(first) {
  const now = new Set(S.flow.cards.map(c => c.id));
  for (const id in cards) if (!now.has(id)) { cards[id].ghost?.done(); cards[id].remove(); delete cards[id]; delete at[id]; delete seen["c" + id]; }
  const moved = [];
  for (const c of S.flow.cards) {
    let el = cards[c.id];
    const to = "b-" + c.bucket, from = at[c.id], before = el && from !== to ? el.ghost?.at || spot(el, from) : null;
    if (!el) {
      el = cards[c.id] = document.createElement("div");
      el.className = "card"; el.dataset.card = c.id; el.tabIndex = 0; el.setAttribute("role", "button");
    }
    put("c" + c.id, el, cardHtml(c));
    if (from !== to) {
      at[c.id] = to;
      if (!first && from) moved.push([el, from, before, to]);
      else if (!first && finding) moved.push([el, "find", {x: U.find.x, y: U.find.y}, to]);
    }
    const open = cardOpen === c.id;
    el.classList.toggle("open", open);
    el.setAttribute("aria-expanded", open);
    el.querySelector(".more").inert = !open && !opened.has(to);
    el.classList.toggle("busy", c.app?.state === "submitting");
  }
  for (const b in BUCKET) {
    const list = U["b-" + b].el.querySelector(".list"), here = inBucket(b), total = S.flow.counts[b] || 0;
    here.forEach((c, i) => { if (list.children[i] !== cards[c.id]) list.insertBefore(cards[c.id], list.children[i] || null); });
    put("n" + b, U["b-" + b].el.querySelector(".n"), total ? String(total) : "");
    const hidden = total - Math.min(here.length, opened.has("b-" + b) ? here.length : 4);
    put("r" + b, U["b-" + b].el.querySelector(".rest"), hidden > 0 ? `and ${hidden} more` : "");
  }
  if (!calm) moved.slice(0, FLIGHTS).forEach(([el, from, before, to], i) => fly(el, from, before, to, i * 260));
}

// --- the rest of the page -----------------------------------------------------------------------------

const plural = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;
let finding = false;

function draw() {
  if (!S) return;
  const p = S.pilot, job = p.job;
  for (const s of S.steps) {
    const el = U[s.id].el, run = job?.step === s.id && cur === s.id && !moving, told = run && job.part !== null && s.parts.length > 1;
    for (const c of ["run", "go"]) el.classList.toggle(c, run);
    el.classList.toggle("off", !s.open && !run);
    el.classList.toggle("held", p.held === s.id && !moving);
    el.classList.toggle("unknown", run && !job.total);
    el.querySelector(".say").textContent = run ? progress(job) : p.held === s.id ? "Done. Check it, then continue" : !s.open ? "Stopped" + (s.pending && s.id !== "find" ? `, ${s.pending} waiting` : "") : s.help;
    el.querySelector("[data-sw]").setAttribute("aria-checked", s.open);
    el.querySelector("[data-run]").disabled = !!job || !s.pending;
    $(`[data-g="${s.id}"]`).classList.toggle("shut", !s.open);
    if (el.querySelectorAll(".step").length !== s.parts.length) {
      el.querySelector(".steps").innerHTML = s.parts.map(([n, h]) => `<div class="step"><b>${esc(n)}</b><span>${esc(h)}</span></div>`).join("");
      el.querySelector(".dots").innerHTML = s.parts.slice(0, 5).map(() => "<i></i>").join("");
    }
    el.querySelectorAll(".step").forEach((x, i) => x.classList.toggle("now", told && i === job.part));
    const dots = el.querySelectorAll(".dots i"), on = told ? Math.floor(job.part * dots.length / s.parts.length) : -1;
    dots.forEach((d, i) => { d.className = !told ? "" : i < on ? "did" : i === on ? "now" : ""; });
    el.querySelector(".bar i").style.width = run && job.total ? 100 * job.done / job.total + "%" : "0";
    put("lim" + s.id, el.querySelector(".limits"), limits(s.id));
    const r = p.report?.step === s.id ? p.report : null, box = el.querySelector(".report");
    box.hidden = !r;
    if (r) put("rep" + s.id, box, `<small>What it said at ${esc(new Date(r.at).toLocaleTimeString())}</small>${markdown(r.text)}`);
  }
  const w = U.watch.el, idle = p.on && !job && !p.next && !p.held && cur === "watch" && !moving;
  for (const c of ["run", "go"]) w.classList.toggle(c, idle);
  w.querySelector(".say").textContent = idle ? "for new work" : "when all is done";
  U["b-you"].el.classList.toggle("call", (S.flow.counts.you || 0) > 0);
  put("log", U.log.el.querySelector(".log"), p.feed.slice(0, opened.has("log") ? 14 : 5).map(f =>
    `<div class="${esc(f.kind)}"><span>${esc(f.text)}</span><small>${esc(new Date(f.at).toLocaleTimeString())}</small></div>`).join("") || "Nothing yet.");
  $$("#map i").forEach(i => {
    i.classList.toggle("run", i.dataset.m === (moving || cur) && (p.on || !!job));
    i.classList.toggle("call", i.dataset.m === "b-you" && (S.flow.counts.you || 0) > 0);
  });
  banner(idle);
  const big = p.held ? ["next", "Continue"] : p.on ? ["pause", "Pause after this process"] : ["play", "Start"], go = $("#go");
  put("go", go, icon(big[0]));
  go.dataset.tip = big[1];
  go.setAttribute("aria-label", big[1]);
  $("#halt").hidden = !job;
  for (const [id, v] of [["hold", S.valves.hold], ["auto", autoOpen], ["follow", follow]]) $("#" + id).setAttribute("aria-checked", !!v);
  $("#hint span").textContent = `${plural(Object.values(S.flow.counts).reduce((a, b) => a + b, 0), "job")}, ${S.totals.submitted} sent, ${plural(S.totals.callbacks, "callback")}`;
}

const progress = job => job.doing + (job.total > 1 && job.part === null ? `, ${job.done} of ${job.total}` : "");
function banner(idle) {
  const p = S.pilot, job = p.job, you = p.feed.find(f => f.kind === "you");
  let title, line = "", why = "";
  if (moving && !job) { title = "Moving on"; line = "Next: " + esc(moving === "watch" ? "Watching" : step(moving).title); }
  else if (job) {
    title = DOING[job.step];
    line = `${esc(progress(job))}, <span class="sec">${span(job.seconds)}</span>`;
    why = job.step === "send" ? (you ? "Your turn: " + you.text : "Watch the browser window that opened") : job.by === "you" ? "You started it"
      : job.step === "find" ? "Reason: time to look for new jobs" : job.waiting ? `Reason: ${job.waiting} waiting` : "";
    if (!p.on && job.by !== "you") why = "It pauses after this";
  } else if (p.held) { title = step(p.held).title + ": done"; line = "Check it, then continue."; why = p.feed[0]?.text || ""; }
  else if (idle) {
    title = "Watching";
    line = p.again === null ? "Nothing to do right now" : `Nothing to do right now. Next search in ${span(p.again)}`;
    const held = S.steps.filter(s => !s.open && s.pending && s.id !== "find").map(s => s.title);
    why = S.flow.counts.you ? `${plural(S.flow.counts.you, "application")} waiting for you` : held.length ? "Work is held at " + held.join(", ") : "";
  } else if (p.on) { title = "Moving on"; line = p.next ? "Next: " + esc(step(p.next).title) : "Looking for the next thing to do"; }
  else { title = p.note ? "Paused" : "Ready"; line = p.note && !/^Paused/.test(p.note) ? esc(p.note) : "Press play. It runs by itself from there."; }
  if (!job && p.feed[0]?.kind === "bad") why = p.feed[0].text;
  if (!S.brand && !job) why = "Your background isn't set up yet, so jobs can't be scored";
  $("#now h1").textContent = title;
  put("line", $("#now p"), line);
  $("#now small").textContent = why;
}

function limits(id) {
  const v = S.valves, n = (name, label, min, max) => `<div class="lim"><label for="l-${name}">${label}</label><input id="l-${name}" data-number="${name}" type="number" min="${min}" max="${max}" value="${v[name]}"></div>`;
  if (id === "find") return `<div class="lim"><span>Also search LinkedIn, Indeed and Glassdoor, in browser windows</span><button class="sw" role="switch" data-valve="browser" aria-checked="${!!v.browser}" aria-label="Also search LinkedIn, Indeed and Glassdoor"></button></div>`;
  if (id === "score") return n("score_limit", "Most jobs scored in one go", 1, 200);
  if (id === "choose") return n("min_score", "Lowest fit score to pick (0 to 100)", 0, 100);
  if (id === "send") return n("daily_limit", "Most applications in a day", 0, 100)
    + `<div class="lim"><span>Sites where applications may be submitted for you</span>${["greenhouse", "ashby"].map(c => `<label><input type="checkbox" data-channel="${c}" ${v.channels.includes(c) ? "checked" : ""}>${c[0].toUpperCase() + c.slice(1)}</label>`).join("")}</div>`;
  return "";
}

async function loadQuestions() {
  if (!inBucket("you").some(c => c.app?.asks) || asking) return;
  const r = await api("/api/questions", {}).catch(() => null);
  if (r?.status !== "ok" || !r.questions.length) return;
  asking = r.questions;
  const box = U["b-you"].el.querySelector(".asks");
  box.hidden = false;
  box.innerHTML = "<b>Your answers are saved and reused, so you're asked once</b>" + asking.map((q, i) => `<label for="q${i}"><span>${esc(q.question)} <small>${esc(q.help || "")}</small></span>
    ${q.options ? `<select id="q${i}"><option value="">Skip</option>${q.options.map(o => `<option>${esc(o)}</option>`).join("")}</select>` : `<input id="q${i}">`}</label>`).join("")
    + key("tick", "Save answers", "data-save", "tipr");
}
async function saveAnswers() {
  const r = await send("/api/answers", {answers: Object.fromEntries(asking.map((q, i) => [q.key, $("#q" + i).value]))});
  if (!r) return;
  if (r.problems) toast(r.problems.join(". "));
  asking = null;
  U["b-you"].el.querySelector(".asks").hidden = true;
  draw();
}

// The Markdown a terminal reply uses: headings, lists, tables, bold and code. Escaped before anything else.
function markdown(text) {
  const inline = s => s.replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  const cells = l => l.replace(/^\||\|$/g, "").split("|").map(c => inline(c.trim()));
  const out = [], lines = esc(text).split("\n").map(l => l.trim());
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i];
    if (l.startsWith("|") && /^\|[\s:|-]+$/.test(lines[i + 1] || "")) {
      let t = "<table><tr>" + cells(l).map(c => `<th>${c}</th>`).join("") + "</tr>";
      for (i += 2; (lines[i] || "").startsWith("|"); i++) t += "<tr>" + cells(lines[i]).map(c => `<td>${c}</td>`).join("") + "</tr>";
      out.push(t + "</table>"); i--;
    } else if (/^[-*] /.test(l)) {
      let t = "";
      for (; /^[-*] /.test(lines[i] || ""); i++) t += `<li>${inline(lines[i].slice(2))}</li>`;
      out.push(`<ul>${t}</ul>`); i--;
    } else if (/^#+ /.test(l)) out.push(`<h3>${inline(l.replace(/^#+ /, ""))}</h3>`);
    else if (l) out.push(`<p>${inline(l)}</p>`);
  }
  return out.join("");
}

// Where the marker belongs. Between two steps the program says nothing for a moment: stay put then.
function heading() {
  const p = S.pilot, to = p.job?.step || p.next || p.held;
  if (to) { quiet = 0; return to; }
  if (!p.on || p.note) return ++quiet > 1 ? "watch" : null;
  return null;
}

async function refresh() {
  let next;
  try {
    next = await api("/api/state");
    if (!next.steps) throw new Error();
  } catch {
    document.body.classList.add("lost");
    $("#now h1").textContent = "Elastic Match isn't running";
    $("#now p").textContent = "Start it again and reload this page.";
    $("#now small").textContent = "";
    delete seen.line;
    return;
  }
  document.body.classList.remove("lost");
  const first = !S, job = next.pilot.job;
  finding = job?.step === "find" || S?.pilot.job?.step === "find";
  S = next;
  if (job) startedAt = Date.now() - job.seconds * 1000;
  if (first) { build(); requestAnimationFrame(tick); }
  drawCards(first);
  const to = heading();
  if (to) goTo(to);
  draw();
}

// --- hands on the canvas ---------------------------------------------------------------------------------

const touch = new Map();
let dragged = false, start = null;
view.addEventListener("pointerdown", e => {
  if (e.target.closest("input, select") || e.button > 1) return;
  touch.set(e.pointerId, [e.clientX, e.clientY]);
  if (touch.size === 1) { start = [e.clientX, e.clientY]; dragged = false; }
});
addEventListener("pointermove", e => {
  const p = touch.get(e.pointerId), n = [e.clientX, e.clientY];
  if (!p) return;
  if (touch.size === 2) {
    const o = [...touch].find(([id]) => id !== e.pointerId)[1], d = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
    dragged = true;
    pan((n[0] - p[0]) / 2, (n[1] - p[1]) / 2);
    zoomAt((n[0] + o[0]) / 2, (n[1] + o[1]) / 2, d(n, o) / Math.max(1, d(p, o)), true);
  } else if (dragged || Math.hypot(n[0] - start[0], n[1] - start[1]) > 5) {
    dragged = true;
    view.classList.add("drag");
    pan(n[0] - p[0], n[1] - p[1]);
  }
  touch.set(e.pointerId, n);
});
for (const t of ["pointerup", "pointercancel"]) addEventListener(t, e => { touch.delete(e.pointerId); if (!touch.size) view.classList.remove("drag"); });
view.addEventListener("wheel", e => {
  const box = e.target.closest(".wide .list, .report");
  if (box && !e.ctrlKey && box.scrollHeight > box.clientHeight + 1) return;     // an opened unit scrolls itself
  e.preventDefault();
  const y = e.deltaY * (e.deltaMode ? 33 : 1);
  if (e.ctrlKey || (!e.deltaX && Math.abs(y) >= 40)) zoomAt(e.clientX, e.clientY, Math.exp(-Math.max(-160, Math.min(160, y)) * (e.ctrlKey ? .01 : .0022)));
  else pan(-e.deltaX, -y);                                                          // two fingers on a trackpad
}, {passive: false});
// An app that shows this page inside itself takes over a drag unless the page claims it.
view.addEventListener("touchmove", e => { if (e.cancelable && !(e.touches.length === 1 && e.target.closest(".wide .list, .report, .rows"))) e.preventDefault(); }, {passive: false});
view.addEventListener("scroll", () => { view.scrollLeft = view.scrollTop = 0; });    // the browser scrolling to a focused control
$("#map").addEventListener("pointerdown", e => {
  const r = $("#map").getBoundingClientRect(), [f, ox, oy] = mapScale();
  take();
  cam.tx = innerWidth / 2 - (e.clientX - r.left - ox) / f * cam.ts;
  cam.ty = innerHeight / 2 - (e.clientY - r.top - oy) / f * cam.ts;
});

document.addEventListener("click", async e => {
  if (dragged && e.detail && e.target.closest("#view")) { dragged = false; e.preventDefault(); return e.stopPropagation(); }
  const b = e.target.closest("button"), d = b?.dataset || {}, tip = e.target.closest("[data-tip]");
  if (tip) { tip.classList.add("hush"); tip.addEventListener("pointerleave", () => tip.classList.remove("hush"), {once: true}); }
  if (!S || e.target.closest("a, dialog")) return;
  if (d.sw) {
    const s = step(d.sw);
    if (d.sw === "send" && !s.open && !await allowSubmitting()) return;
    return send("/api/valve", {name: s.valve, value: !s.open});
  }
  if (d.valve) return send("/api/valve", {name: d.valve, value: !S.valves[d.valve]});
  if (d.run) return send("/api/run", {step: d.run});
  if (d.write) return send("/api/run", {step: "write", apps: [Number(d.write)]});
  if (d.queue) return send("/api/item", {do: "queue", post: d.queue});
  if (d.code) return send("/api/item", {do: "code", app: Number(d.code), code: $("#code-" + d.code).value});
  if ("save" in d) return saveAnswers();
  if ("answer" in d) { take(); mine = "b-you"; toggle("b-you", true); return; }
  if (d.do) {
    if (d.do === "not_sent" && !await sure("Only do this if the page said it was NOT sent. Otherwise you may apply twice.", "Send it again")) return;
    return send("/api/item", {do: d.do, app: Number(d.app)});
  }
  if (b?.id === "go") return S.pilot.held ? send("/api/continue", {}) : send("/api/autopilot", {on: !S.pilot.on});
  if (b?.id === "halt") return send("/api/stop", {});
  if (b?.id === "hold") return send("/api/valve", {name: "hold", value: !S.valves.hold});
  if (b?.id === "auto") { autoOpen = !autoOpen; toggle(moving || cur, autoOpen); return draw(); }
  if (b?.id === "follow") { if (follow) take(); else { follow = true; mine = null; draw(); } return; }
  if (b?.id === "fit") { take(); return overview(); }
  if (b?.id === "zin" || b?.id === "zout") return zoomAt(innerWidth / 2, innerHeight / 2, b.id === "zin" ? 1.35 : 1 / 1.35);
  if (e.target.closest("input, select, label, .ans, .do, .limits, .asks")) return;
  const card = e.target.closest("[data-card]");
  if (card) { cardOpen = cardOpen === card.dataset.card ? null : card.dataset.card; return drawCards(false); }
  const g = e.target.closest("[data-grow]");
  if (g) {
    const id = g.dataset.grow, on = !opened.has(id);
    if (on && id !== cur) { take(); mine = id; } else if (mine === id) take();
    toggle(id, on);
    drawCards(false);
    draw();
  }
}, true);

document.addEventListener("keydown", e => {
  if (!S || $("#ask").open) return;
  if (e.target.matches("input, select")) { if (e.key === "Enter") e.target.closest(".ans")?.querySelector("button")?.click(); return; }
  const move = {ArrowLeft: [90, 0], ArrowRight: [-90, 0], ArrowUp: [0, 90], ArrowDown: [0, -90]}[e.key];
  if (move) { pan(...move); e.preventDefault(); }
  if (e.ctrlKey || e.metaKey) return;
  if (e.key === "+" || e.key === "=") $("#zin").click();
  if (e.key === "-") $("#zout").click();
  if (e.key === "0") $("#fit").click();
  if (e.key === "Escape") { [...opened].forEach(id => toggle(id, false)); cardOpen = null; drawCards(false); draw(); }
  if ((e.key === "Enter" || e.key === " ") && e.target.matches(".card")) { e.preventDefault(); e.target.click(); }
});
document.addEventListener("focusin", e => {
  const u = e.target.closest("[data-u]");
  if (u && e.target.matches(":focus-visible") && !e.target.matches("input, select")) { take(); mine = u.dataset.u; }
});
document.addEventListener("change", async e => {
  const el = e.target, d = el.dataset;
  if (d.outcome && el.value) { el.blur(); return send("/api/item", {do: "outcome", app: Number(d.outcome), stage: el.value}); }
  if (d.number) { el.blur(); return send("/api/valve", {name: d.number, value: Number(el.value)}); }
  if (d.channel) {
    if (el.checked && step("send").open && !await allowSubmitting()) { el.checked = false; return; }
    el.blur();
    send("/api/valve", {name: "channels", value: $$("[data-channel]:checked").map(x => x.dataset.channel)});
  }
});

(async function loop() {
  await refresh();
  setTimeout(loop, S && (S.pilot.job || S.pilot.next || moving) ? 400 : 900);
})();
