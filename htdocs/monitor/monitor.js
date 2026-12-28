"use strict";
{
const $ = id => document.getElementById(id);
const BASE = "recordings/";
const ALERTS = ["started", "noise-up", "shared-id"], FACTORY = 25;
let rec, packets = [], byLink = {}, sessions = [], accuracy = [];
let now = 0, t0 = 0, t1 = 20, live = true, playing = true, speed = 1, focus = null, colour = true;
let marks = [], listed = -1, loading = 0, sound = null, theme = {}, dirty = true, alertTime = null, last = 0, slow = 0, drawn = 0;

const make = (tag, props = {}, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...kids);
  return e;
};
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const two = x => String(x).padStart(2, "0");
const stamp = (t, digits = 0) => {
  const d = new Date(Date.parse(rec.start) + Math.floor(t * 1000 + 1e-6));
  let s = two(d.getUTCHours()) + ":" + two(d.getUTCMinutes()) + ":" + two(d.getUTCSeconds());
  if (digits) s += "." + String(d.getUTCMilliseconds()).padStart(3, "0").slice(0, digits);
  return s;
};
const mhz = (hz, n = 3) => (hz / 1e6).toFixed(n);
const colourOf = n => theme.links[n >= 1 && n <= 8 ? n - 1 : 8];

// ---- colours: every waterfall value has a ready-made pixel ----
function readTheme() {
  const probe = make("i"), get = v => { probe.style.color = `var(${v})`; return getComputedStyle(probe).color; };
  document.body.append(probe);
  const rgb = s => {
    const c = make("canvas", { width: 1, height: 1 }).getContext("2d");
    c.fillStyle = s; c.fillRect(0, 0, 1, 1);
    return c.getImageData(0, 0, 1, 1).data;
  };
  theme = { ink: get("--ink"), soft: get("--soft"), line: get("--line"), panel: get("--panel"), bg: get("--bg"),
    links: [1, 2, 3, 4, 5, 6, 7, 8, 9].map(i => get("--l" + i)) };
  const a = rgb(theme.panel), b = rgb(theme.ink);
  theme.table = new Uint32Array(256);
  for (let v = 0; v < 256; v++) {
    const k = Math.pow(clamp((v / 2 - 3) / 34, 0, 1), 0.75) * 0.92;
    const [r, g, u] = [0, 1, 2].map(i => Math.round(a[i] + (b[i] - a[i]) * k));
    theme.table[v] = (255 << 24) | (u << 16) | (g << 8) | r;
  }
  probe.remove();
  if (rec) buildOverview();
  dirty = true;
}

// ---- history tiles ----
const tiles = new Map();
function tile(level, i) {
  const name = level.files[i];
  if (!name) return null;
  const key = rec.id + "/" + name;
  let t = tiles.get(key);
  if (t) { t.used = performance.now(); return t.data; }
  t = { data: null, used: performance.now() };
  tiles.set(key, t);
  const img = new Image();
  img.onload = () => {
    const c = make("canvas", { width: img.width, height: img.height }).getContext("2d", { willReadFrequently: true });
    c.drawImage(img, 0, 0);
    const d = c.getImageData(0, 0, img.width, img.height).data, out = new Uint8Array(d.length / 4);
    for (let j = 0; j < out.length; j++) out[j] = d[j * 4];
    t.data = out; dirty = true;
    if (level.name === "coarse") buildOverview();
  };
  img.onerror = () => tiles.delete(key);
  img.src = BASE + key;
  if (tiles.size > 40) {
    const old = [...tiles].filter(([k]) => !k.includes("coarse")).sort((a, b) => a[1].used - b[1].used)[0];
    if (old) tiles.delete(old[0]);
  }
  return null;
}
const levelNamed = n => rec.levels.find(l => l.name === n);
/** Strongest reading per bin over rows [a, b), into `out`. False if not loaded yet. */
function strongest(level, a, b, out) {
  out.fill(0);
  for (let r = a; r < b; r++) {
    const data = tile(level, Math.floor(r / level.tile));
    if (!data) return false;
    const at = (r % level.tile) * 256;
    if (at + 256 > data.length) continue;
    for (let i = 0; i < 256; i++) if (data[at + i] > out[i]) out[i] = data[at + i];
  }
  return true;
}

// ---- drawing ----
function fit(canvas) {
  const r = canvas.getBoundingClientRect(), d = Math.min(2, devicePixelRatio || 1);
  const w = Math.max(1, Math.round(r.width * d)), h = Math.max(1, Math.round(r.height * d));
  if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
  const c = canvas.getContext("2d");
  c.setTransform(d, 0, 0, d, 0, 0);
  return [c, r.width, r.height];
}
const low = () => rec.centre - rec.span / 2;
const yOf = (hz, h) => h - (hz - low()) / rec.span * h;
const buffer = make("canvas"), column = new Uint8Array(256);

function drawFall() {
  const [c, w, h] = fit($("fall")), cols = Math.min(1400, Math.round(w)), dt = (t1 - t0) / cols;
  buffer.width = cols; buffer.height = 256;
  const b = buffer.getContext("2d"), image = b.createImageData(cols, 256), px = new Uint32Array(image.data.buffer);
  const wanted = dt < 0.004 ? "fine" : dt < 0.04 ? "middle" : "coarse";
  const order = { fine: ["fine", "middle", "coarse"], middle: ["middle", "coarse"], coarse: ["coarse"] }[wanted].map(levelNamed);
  for (let x = 0; x < cols; x++) {
    const a = t0 + x * dt, z = a + dt;
    if (a < 0 || a > now) continue;
    for (const level of order) {
      const r = Math.floor(a / level.step);
      if (strongest(level, r, Math.max(r + 1, Math.floor(Math.min(z, now) / level.step)), column)) {
        for (let i = 0; i < 256; i++) px[(255 - i) * cols + x] = theme.table[column[i]];
        break;
      }
    }
  }
  b.putImageData(image, 0, 0);
  c.fillStyle = theme.bg; c.fillRect(0, 0, w, h);
  c.imageSmoothingEnabled = false;
  c.drawImage(buffer, 0, 0, w, h);
  if (colour || focus !== null) {
    const scale = w / (t1 - t0);
    for (let i = firstPacket(packets, t0 - 1); i < packets.length; i++) {
      const p = packets[i];
      if (p.t > t1 || p.t > now) break;
      if (p.link < 1 || p.t + p.len < t0 || (focus !== null && p.link !== focus)) continue;
      const x = (p.t - t0) * scale, wide = Math.max(1.2, Math.min(p.len, now - p.t) * scale);
      const y = yOf(p.hz + p.width / 2, h), tall = Math.max(3, p.width / rec.span * h);
      c.fillStyle = c.strokeStyle = colourOf(p.link);
      if (wide > 26) {
        c.globalAlpha = 0.28; c.fillRect(x, y, wide, tall); c.globalAlpha = 1;
        c.lineWidth = 2; c.strokeRect(x, y, wide, tall);
        if (wide > 60) { c.fillStyle = theme.ink; c.font = "600 13px system-ui"; c.fillText("Link " + p.link, x + 6, y - 5 > 12 ? y - 5 : y + tall + 14); }
      } else { c.globalAlpha = 0.9; c.fillRect(x, y, wide, tall); c.globalAlpha = 1; }
    }
  }
  if (now < t1) { c.fillStyle = theme.ink; c.fillRect((now - t0) / (t1 - t0) * w - 1, 0, 2, h); }
  c.font = "13px system-ui"; c.textBaseline = "middle";
  const step = rec.span > 3e6 ? 5e6 : 5e5;
  for (let f = Math.ceil(low() / step) * step; f < low() + rec.span; f += step) {
    const y = yOf(f, h), s = mhz(f, 1) + " MHz";
    if (y < 12 || y > h - 12) continue;
    c.fillStyle = theme.panel; c.globalAlpha = 0.85; c.fillRect(0, y - 10, c.measureText(s).width + 12, 20); c.globalAlpha = 1;
    c.fillStyle = theme.ink; c.fillRect(0, y, 4, 1); c.fillText(s, 7, y + 0.5);
  }
}

function drawSpectrum() {
  const [c, w, h] = fit($("spectrum"));
  c.clearRect(0, 0, w, h);
  const end = Math.min(t1, now), level = levelNamed(t1 - t0 > 30 ? "coarse" : "middle");
  const peak = new Uint8Array(256), sum = new Float64Array(256), latest = new Uint8Array(256), row = new Uint8Array(256);
  let n = 0;
  const a = Math.max(0, Math.floor(t0 / level.step)), b = Math.floor(end / level.step), skip = Math.max(1, Math.floor((b - a) / 900));
  for (let r = a; r < b; r += skip) {
    if (!strongest(level, r, r + 1, row)) return;
    n++;
    for (let i = 0; i < 256; i++) { if (row[i] > peak[i]) peak[i] = row[i]; sum[i] += Math.pow(10, row[i] / 20); }
  }
  strongest(level, Math.max(a, b - Math.ceil(0.25 / level.step)), b, latest);
  c.strokeStyle = theme.line; c.fillStyle = theme.soft; c.font = "13px system-ui"; c.lineWidth = 1;
  const xOf = db => 4 + clamp(db, 0, 48) / 48 * (w - 8);
  for (const db of [20, 40]) { c.beginPath(); c.moveTo(xOf(db), 0); c.lineTo(xOf(db), h - 16); c.stroke(); }
  const line = (f, style, width, dash) => {
    c.beginPath(); c.setLineDash(dash); c.strokeStyle = style; c.lineWidth = width;
    for (let i = 4; i < 252; i++) c.lineTo(xOf(f(i)), h - (i + 0.5) / 256 * h);
    c.stroke(); c.setLineDash([]);
  };
  if (n) {
    line(i => peak[i] / 2, theme.soft, 1.5, [2, 3]);
    line(i => 10 * Math.log10(sum[i] / n), theme.soft, 2, []);
    line(i => latest[i] / 2, theme.ink, 1.5, []);
  }
  c.fillStyle = theme.panel; c.fillRect(0, h - 18, w, 18);
  c.fillStyle = theme.soft; c.textAlign = "center"; c.textBaseline = "middle";
  for (const db of [20, 40]) c.fillText(w > 90 ? db + " dB" : db, xOf(db), h - 8);
}

const STEPS = [0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60];
function drawAxis() {
  const [c, w, h] = fit($("axis")), span = t1 - t0;
  c.clearRect(0, 0, w, h);
  const digits = span < 0.6 ? 3 : span < 6 ? 1 : 0, room = digits === 3 ? 104 : digits ? 82 : 72;
  const step = STEPS.find(s => s / span * w > room) || 60;
  c.fillStyle = theme.ink; c.font = "13px system-ui"; c.textBaseline = "middle";
  for (let t = Math.ceil(Math.max(0, t0) / step) * step; t <= t1 + 1e-9; t += step) {
    const x = (t - t0) / span * w, s = stamp(t + 1e-7, digits), half = c.measureText(s).width / 2;
    c.fillRect(x, 0, 1, 6);
    if (x - half > 0 && x + half < w) c.fillText(s, x - half, 16);
  }
}

const mini = make("canvas");
function buildOverview() {
  const level = levelNamed("coarse"), data = tile(level, 0);
  if (!data) return;
  const n = data.length / 256;
  mini.width = n; mini.height = 64;
  const c = mini.getContext("2d"), image = c.createImageData(n, 64), px = new Uint32Array(image.data.buffer);
  for (let r = 0; r < n; r++) for (let y = 0; y < 64; y++) {
    let v = 0;
    for (let k = 0; k < 4; k++) v = Math.max(v, data[r * 256 + y * 4 + k]);
    px[(63 - y) * n + r] = theme.table[v];
  }
  c.putImageData(image, 0, 0);
  dirty = true;
}
function drawOverview() {
  const [c, w, h] = fit($("overview")), x = t => t / rec.seconds * w;
  c.fillStyle = theme.panel; c.fillRect(0, 0, w, h);
  if (mini.width > 1) {
    const done = clamp(now / rec.seconds, 0, 1);
    c.drawImage(mini, 0, 0, Math.max(1, mini.width * done), 64, 0, 0, w * done, h);
  }
  for (const e of [...rec.events, ...marks]) if (e.raised <= now && ["started", "stopped", "resumed", "noise-up", "shared-id", "mark"].includes(e.kind)) {
    c.fillStyle = theme.ink; c.beginPath();
    c.moveTo(x(e.t) - 6, 0); c.lineTo(x(e.t) + 6, 0); c.lineTo(x(e.t), 9); c.fill();
  }
  const a = clamp(x(t0), 0, w), b = clamp(x(t1), 0, w);
  c.fillStyle = theme.bg; c.globalAlpha = 0.6; c.fillRect(0, 0, a, h); c.fillRect(b, 0, w - b, h); c.globalAlpha = 1;
  c.strokeStyle = theme.ink; c.lineWidth = 2; c.strokeRect(a + 1, 1, Math.max(4, b - a - 2), h - 2);
}

// ---- links ----
const firstPacket = (list, t) => { let a = 0, b = list.length; while (a < b) { const m = (a + b) >> 1; list[m].t < t ? a = m + 1 : b = m; } return a; };
const shownTime = () => live ? now : Math.min(now, t1);
/** [link, strength, packets a second] for each link on the air. Looking back, a link counts from its first packet. */
function onAir(t) {
  const heard = stateAt(t)[2];
  if (live) return heard;
  return rec.links.filter(l => l.found <= now && l.first <= t).map(l => {
    const mine = byLink[l.number] || [], i = firstPacket(mine, t) - 1, p = mine[Math.max(0, i)];
    return p && p.t <= t && t - p.t < 3 ? heard.find(s => s[0] === l.number) || [l.number, p.db, 0] : null;
  }).filter(Boolean);
}
const stateAt = t => rec.states[clamp(Math.floor(t / rec.states[0][0]) - 1, 0, rec.states.length - 1)];

function rows() {
  const t = shownTime(), state = stateAt(t), air = onAir(t), known = rec.links.filter(l => l.found <= now);
  const box = $("links");
  $("none").hidden = known.length > 0;
  for (const l of known) {
    let row = box.querySelector(`[data-link="${l.number}"]`);
    if (!row) {
      row = make("button", { className: "link", type: "button" },
        make("div", { className: "who" }, make("i"), make("b", { textContent: `Link ${l.number}` }), make("span", { className: "kind" }), make("span", { className: "id" }), make("span", { className: "range" }), make("span", { className: "seen" })),
        make("canvas"), make("div", { className: "db" }));
      row.dataset.link = l.number;
      row.style.setProperty("--c", `var(--l${Math.min(9, l.number)})`);
      row.querySelector(".kind").textContent = l.kind + (l.detail ? ", " + l.detail : "");
      row.querySelector(".range").textContent = l.high - l.low > 20000 ? `${mhz(l.low, 2)} to ${mhz(l.high, 2)} MHz` : mhz(l.low) + " MHz";
      row.setAttribute("aria-pressed", "false");
      row.onclick = () => { focus = focus === l.number ? null : l.number; for (const r of box.children) r.setAttribute("aria-pressed", String(+r.dataset.link === focus)); dirty = true; };
      box.append(row);
    }
    const here = air.find(s => s[0] === l.number), mine = byLink[l.number] || [];
    const at = firstPacket(mine, t) - 1, lastHeard = at >= 0 ? mine[at].t + mine[at].len : l.first;
    const id = row.querySelector(".id");
    if (l.idLabel !== undefined && l.idLabel !== null) {
      id.hidden = false; id.classList.remove("warn");
      id.textContent = l.identified !== null && l.identified <= now ? "ID " + l.idLabel : "identifying the ID…";
    } else {
      const shared = [...rec.events].filter(e => e.kind === "shared-id" && e.raised <= now && e.links.includes(l.number));
      id.hidden = l.network === null || l.network === undefined || l.identified > now;
      id.textContent = `network ID ${l.network}` + (shared.length ? `, shared with link ${shared.flatMap(e => e.links).filter(n => n !== l.number).join(" and ")}` : l.network === FACTORY ? " (factory setting)" : "");
      id.classList.toggle("warn", shared.length > 0);
    }
    row.classList.toggle("off", !here);
    row.querySelector(".seen").textContent = here ? `since ${stamp(l.first)}` : t < l.first ? "not yet on the air" : `${stamp(l.first)} to ${stamp(lastHeard)}`;
    const db = row.querySelector(".db");
    db.replaceChildren(here ? (here[1] === null ? "weak" : Math.round(here[1]) + " dB") : "off", make("small", { textContent: here ? "above noise" : " " }));
    const [c, w, h] = fit(row.querySelector("canvas")), scale = w / (t1 - t0);
    c.clearRect(0, 0, w, h);
    c.fillStyle = theme.line; c.fillRect(0, h - 1, w, 1);
    c.fillStyle = colourOf(l.number);
    for (let i = firstPacket(mine, t0 - 1); i < mine.length && mine[i].t < Math.min(t1, now); i++) {
      const p = mine[i];
      c.fillRect((p.t - t0) * scale, 0, Math.max(1, p.len * scale), h - 1);
    }
  }
  const on = air.length;
  $("count").textContent = on;
  $("countText").textContent = (on === 1 ? "link" : "links") + " on the air" + (live ? "" : " then");
  $("clock").textContent = stamp(t, 1);
  $("noise").textContent = (state[1] >= 1 ? "+" : "") + Math.round(state[1]) + " dB";
}

// ---- timeline ----
const linkOf = e => rec.links.find(l => l.number === e.link);
function words(e) {
  // a link that turned out to be an earlier one has no row of its own any more
  const l = linkOf(e) || { kind: "Later matched to an earlier link" };
  switch (e.kind) {
    case "present": return [`Link ${e.link} already on the air`, l.kind];
    case "started": return [`New link ${e.link}`, `${l.kind}, reported ${(e.raised - e.t).toFixed(1)} s after its first packet`];
    case "resumed": return [`Link ${e.link} came back`, (l.idLabel ? `${l.kind}, matched by its ID ${l.idLabel}` : l.kind) +
      (rec.events.some(x => x.kind === "started" && x.link === e.was && x.t === e.t) ? `. First listed as link ${e.was}` : "")];
    case "stopped": return [`Link ${e.link} stopped`, "Last packet heard at this time"];
    case "shared-id": return [`Links ${e.links.join(" and ")} share network ID ${e.network}`, "Their radios could pick each other up. Give one team a different ID"];
    case "identified": return [`Link ${e.link} identified`, e.label ? "ExpressLRS ID " + e.label : ""];
    case "merged": return [`Link ${e.link} was link ${e.into}`, "The same radio had been counted twice"];
    case "noise-up": return [`Noise rose by ${e.db} dB`, "Across the whole band"];
    case "noise-down": return ["Noise back to normal", ""];
    case "brief": return [`Short signal at ${mhz(e.frequency)} MHz`, `${e.seconds.toFixed(2)} s, too brief to be a link`];
    default: return [e.text, "Added by you"];
  }
}
function timeline() {
  const seen = [...rec.events, ...marks].filter(e => e.raised <= now).sort((a, b) => b.t - a.t || b.raised - a.raised);
  if (seen.length === listed) return;
  listed = seen.length;
  $("events").replaceChildren(...seen.map(e => {
    const [title, more] = words(e);
    const b = make("button", { type: "button" }, make("time", { textContent: stamp(e.t, 3) }), make("b", { textContent: title }), make("span", { textContent: more }));
    b.onclick = () => look(e.t, e.kind === "noise-up" ? 12 : 4);
    return make("li", { className: ALERTS.includes(e.kind) ? "loud" : "" }, b);
  }));
  if (!seen.length) $("events").append(make("li", { textContent: "Nothing yet." }));
}
function raise(e) {
  const [title, more] = words(e);
  $("alertTitle").textContent = e.kind === "shared-id" ? title + "." : title + " at " + stamp(e.t, 1) + ".";
  $("alertText").textContent = more + ".";
  alertTime = e;
  $("alert").hidden = false;
  chime();
}
function chime() {
  if (!sound) return;
  [880, 1320, 880, 1320].forEach((f, i) => {
    const o = sound.createOscillator(), g = sound.createGain(), t = sound.currentTime + i * 0.16;
    o.frequency.value = f; g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.25, t + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.15);
    o.connect(g).connect(sound.destination); o.start(t); o.stop(t + 0.16);
  });
}

// ---- moving about ----
function follow() { live = true; const s = t1 - t0; t1 = now; t0 = now - s; dirty = true; }
function look(t, span) { live = false; t0 = t - span / 2; t1 = t + span / 2; keep(); $("fall").scrollIntoView({ block: "nearest" }); }
function keep() {
  const s = clamp(t1 - t0, 0.02, rec.seconds);
  let a = t0;
  a = clamp(a, Math.min(0, now - s), Math.max(now - s * 0.4, 0));
  if (a + s < 0) a = 0;
  t0 = a; t1 = a + s; dirty = true;
}
function zoom(k, at) {
  const s = clamp((t1 - t0) * k, 0.02, rec.seconds), anchor = at ?? (live ? now : (t0 + t1) / 2);
  const f = (anchor - t0) / (t1 - t0);
  t0 = anchor - f * s; t1 = t0 + s;
  if (live) { t1 = now; t0 = now - s; }
  keep();
}
const spanText = s => s >= 1 ? (s < 10 ? s.toFixed(1) : Math.round(s)) + " s" : Math.round(s * 1000) + " ms";

const fall = $("fall"), fingers = new Map();
let drag = null;
const timeAt = x => { const r = fall.getBoundingClientRect(); return t0 + (x - r.left) / r.width * (t1 - t0); };
fall.addEventListener("pointerdown", e => {
  fingers.set(e.pointerId, e.clientX);
  fall.setPointerCapture?.(e.pointerId);
  drag = { x: e.clientX, y: e.clientY, t0, t1, moved: false, gap: null };
  if (fingers.size === 2) { const [a, b] = fingers.values(); drag.gap = Math.abs(a - b) || 1; drag.mid = timeAt((a + b) / 2); drag.moved = true; }
});
fall.addEventListener("pointermove", e => {
  if (fingers.has(e.pointerId)) fingers.set(e.pointerId, e.clientX);
  if (!drag || !fingers.size) return hint(e);
  if (drag.gap) {
    if (fingers.size < 2) return;
    const [a, b] = fingers.values(), s = clamp((drag.t1 - drag.t0) * drag.gap / (Math.abs(a - b) || 1), 0.02, rec.seconds), f = (drag.mid - drag.t0) / (drag.t1 - drag.t0);
    live = false; t0 = drag.mid - f * s; t1 = t0 + s; keep();
  } else if (drag.moved || Math.abs(e.clientX - drag.x) > 5) {
    drag.moved = true; live = false; $("tip").hidden = true;
    const by = (e.clientX - drag.x) / fall.getBoundingClientRect().width * (drag.t1 - drag.t0);
    t0 = drag.t0 - by; t1 = drag.t1 - by; keep();
  }
});
const lift = e => { fingers.delete(e.pointerId); if (drag && !drag.moved && e.type === "pointerup") hint(e); if (!fingers.size) drag = null; };
fall.addEventListener("pointerup", lift);
fall.addEventListener("pointercancel", lift);
fall.addEventListener("pointerleave", e => { if (e.pointerType === "mouse") $("tip").hidden = true; });
fall.addEventListener("wheel", e => {
  if (!e.ctrlKey && document.activeElement !== fall) return;
  e.preventDefault();
  zoom(Math.exp(clamp(e.deltaY, -80, 80) * (e.ctrlKey ? 0.012 : 0.004)), live ? undefined : timeAt(e.clientX));
}, { passive: false });
fall.addEventListener("keydown", e => {
  const s = (t1 - t0) * 0.2, act = {
    ArrowLeft: () => { live = false; t0 -= s; t1 -= s; keep(); }, ArrowRight: () => { live = false; t0 += s; t1 += s; keep(); },
    "+": () => zoom(0.5), "=": () => zoom(0.5), "-": () => zoom(2), Home: follow, " ": () => $("play").click(),
  }[e.key];
  if (act) { e.preventDefault(); act(); }
});

/** What is under the pointer: time, frequency, strength and packet. */
function hint(e) {
  const r = fall.getBoundingClientRect(), t = timeAt(e.clientX), hz = low() + (1 - (e.clientY - r.top) / r.height) * rec.span, tip = $("tip");
  if (t < 0 || t > now) { tip.hidden = true; return; }
  const slack = (t1 - t0) / r.width * 3;
  let hit = null;
  for (let i = firstPacket(packets, t - 1); i < packets.length && packets[i].t < t + slack; i++) {
    const p = packets[i];
    if (p.t + p.len > t - slack && Math.abs(p.hz - hz) < p.width / 2 + rec.span / r.height * 3 && (!hit || p.link > 0)) hit = p;
  }
  const l = hit && rec.links.find(x => x.number === hit.link && x.found <= now);
  tip.textContent = hit
    ? `${l ? `Link ${l.number}, ${l.kind}` : hit.link === 0 ? "Partly outside the view" : "Not part of a link"}\n${stamp(hit.t, 3)}, ${(hit.len * 1000).toFixed(1)} ms long\n${mhz(hit.hz)} MHz, ${Math.round(hit.width / 1000)} kHz wide, ${hit.db} dB`
    : `${stamp(t, t1 - t0 < 6 ? 3 : 1)}\n${mhz(hz)} MHz`;
  tip.hidden = false;
  const x = e.clientX - r.left, y = e.clientY - r.top;
  tip.style.left = clamp(x + 14, 0, Math.max(0, r.width - tip.offsetWidth)) + "px";
  tip.style.top = (y > r.height / 2 ? y - tip.offsetHeight - 14 : y + 18) + "px";
}

const over = $("overview");
const jump = e => { const r = over.getBoundingClientRect(), t = (e.clientX - r.left) / r.width * rec.seconds, s = t1 - t0; live = false; t0 = t - s / 2; t1 = t + s / 2; keep(); };
over.addEventListener("pointerdown", e => { over.setPointerCapture?.(e.pointerId); jump(e); });
over.addEventListener("pointermove", e => { if (e.buttons) jump(e); });

$("in").onclick = () => zoom(0.5);
$("out").onclick = () => zoom(2);
$("live").onclick = follow;
$("whole").onclick = () => { live = false; t0 = 0; t1 = rec.seconds; keep(); };
$("play").onclick = () => {
  if (now >= rec.seconds) { now = 0; listed = -1; marks = []; $("links").replaceChildren(); playing = true; t1 = 0; t0 = -20; follow(); }
  else playing = !playing;
  dirty = true;
};
$("speed").onchange = e => { speed = +e.target.value; };
$("colour").onclick = e => { colour = !colour; e.currentTarget.setAttribute("aria-pressed", String(colour)); dirty = true; };
$("mark").onclick = () => { marks.push({ kind: "mark", t: now, raised: now, text: "Mark " + (marks.length + 1) }); listed = -1; dirty = true; };
$("alertShow").onclick = () => { look(alertTime.t, alertTime.kind === "noise-up" ? 12 : 4); $("alert").hidden = true; };
$("alertClose").onclick = () => { $("alert").hidden = true; };
$("sound").onclick = e => {
  if (sound) { sound.close(); sound = null; } else { sound = new (window.AudioContext || window.webkitAudioContext)(); chime(); }
  e.currentTarget.textContent = sound ? "Sound on" : "Sound off";
  e.currentTarget.setAttribute("aria-pressed", String(!!sound));
};

// ---- saving ----
const quote = v => { v = String(v ?? ""); return /[",\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v; };
async function save(name, table) {
  const text = table.map(r => r.map(quote).join(",")).join("\r\n") + "\r\n", say = s => { $("saved").textContent = s; };
  try {
    if (window.claude?.use) {
      const d = await Promise.race([window.claude.use("downloads"), new Promise(r => setTimeout(r, 4000, null))]);
      if (d) { await d.save({ filename: name, data: text }); return say("Saved " + name + "."); }
      await navigator.clipboard.writeText(text);
      return say("Copied to the clipboard instead.");
    }
    const a = make("a", { href: URL.createObjectURL(new Blob([text], { type: "text/csv" })), download: name });
    a.click(); URL.revokeObjectURL(a.href);
    say("Saved " + name + ".");
  } catch (e) { say("Not saved."); }
}
const day = () => rec.start.slice(0, 10);
$("saveLinks").onclick = () => save(`links-${rec.id}.csv`, [["link", "type", "first heard (UTC)", "last heard (UTC)", "packets", "lowest channel (MHz)", "highest channel (MHz)", "network ID"],
  ...rec.links.filter(l => l.found <= now).map(l => { const m = (byLink[l.number] || []).filter(p => p.t <= now), z = m[m.length - 1]; return [l.number, l.kind, day() + " " + stamp(l.first, 3), day() + " " + stamp(z ? z.t + z.len : l.last, 3), m.length, mhz(l.low), mhz(l.high), l.identified && l.identified <= now ? l.network : ""]; })]);
$("saveEvents").onclick = () => save(`timeline-${rec.id}.csv`, [["time (UTC)", "event", "detail", "reported (UTC)"],
  ...[...rec.events, ...marks].filter(e => e.raised <= now).sort((a, b) => a.t - b.t).map(e => [day() + " " + stamp(e.t, 3), ...words(e), day() + " " + stamp(e.raised, 3)])]);

// ---- how well it did, for simulated sessions only ----
function sweepCheck() {
  $("checkTitle").textContent = "Both links were identified by their four-byte ID";
  $("checkText").textContent = rec.about;
  const line = (a, ...b) => make("tr", {}, make("th", { scope: "row", textContent: a }), ...b.map(x => make("td", { textContent: x })));
  $("accuracyTitle").textContent = "Registered teams";
  $("truth").replaceChildren(make("thead", {}, make("tr", {}, make("th", { textContent: "Link" }), make("th", { textContent: "ExpressLRS ID" }), make("th", { textContent: "Identified after" }))),
    make("tbody", {}, ...rec.links.map(l => line("Link " + l.number, l.idLabel || "unknown", l.identified !== null ? (l.identified - l.first).toFixed(1) + " s" : "not identified"))));
  $("accuracy").replaceChildren(make("tbody", {}, ...(rec.teams || []).map(t => line(t.name, t.id))));
  $("accuracyNote").textContent = "The ID is the last four bytes of the bind phrase, worked out from the hop order. A registered team's ID is matched in a second or two; an unregistered link is never matched to a team.";
  $("limits").textContent = "Sweep timing and missed packets are assumptions. The hop order follows the ExpressLRS firmware. This has not been tried with a real radio.";
}
function check() {
  const s = sessions.find(x => x.id === rec.id);
  $("simulated").hidden = $("check").hidden = !rec.simulated;
  if (!rec.simulated || !s) return;
  if (rec.sweep) return sweepCheck();
  const all = s.found === s.real, n = s.real, name = n === 1 ? "link" : "links";
  $("checkTitle").textContent = !n ? (s.extra ? `No links were on the air, but it reported ${s.extra}` : "No links were on the air, and it reported none")
    : `It found ${all ? (n === 1 ? "the only link" : n === 2 ? "both links" : `all ${n} ${name}`) : `${s.found} of ${n} ${name}`}${s.extra ? `, plus ${s.extra} that ${s.extra === 1 ? "was" : "were"} not real` : ", with no false ones"}`;
  $("checkText").textContent = s.about;
  const line = (a, ...b) => make("tr", {}, make("th", { scope: "row", textContent: a }), ...b.map(x => make("td", { textContent: x })));
  $("truth").replaceChildren(make("tbody", {}, line("Links really on the air", n), line("Links found", s.found), line("False links", s.extra),
    ...(s.ids ? [line("Network IDs worked out", s.idsWrong ? `${s.idsRight} right, ${s.idsWrong} wrong` : `${s.idsRight} of ${s.ids}, all right`)] : []), line("Time from switch-on to alert", s.delays.length ? s.delays.map(d => d.toFixed(1) + " s").join(", ") : "no switch-ons")));
  const bands = [...new Set(accuracy.map(a => a.band))], counts = [...new Set(accuracy.map(a => a.links))].sort((a, b) => a - b);
  if (!accuracy.length) return;
  $("accuracy").replaceChildren(make("thead", {}, make("tr", {}, ...["Radios on", ...bands].map(x => make("th", { textContent: x })))),
    make("tbody", {}, ...counts.map(c => line(c, ...bands.map(b => { const a = accuracy.find(x => x.band === b && x.links === c); return a ? Math.round(a.exact * 100) + "%" : ""; })))));
  const worst = accuracy.filter(a => a.links <= 4), quick = worst.reduce((x, a) => x + a.within2s * a.trials, 0) / worst.reduce((x, a) => x + a.trials, 0);
  $("accuracyNote").textContent = `Share of ${accuracy[0].trials} random tries, per box, where the count was exactly right. With up to 4 radios, the alert came within 2 seconds of switch-on ${Math.round(quick * 100)}% of the time.` + (() => {
    const sum = k => accuracy.reduce((x, a) => x + (a[k] || 0), 0), right = sum("idsRight"), wrong = sum("idsWrong"), all = sum("links_");
    return all ? ` Of ${all} telemetry links found, the network ID was right for ${right}, wrong for ${wrong} and not worked out for ${all - right - wrong}.` : "";
  })();
  $("limits").textContent = "Radio timings and hop orders follow the published SiK and ExpressLRS firmware. Signal strengths, fading and message sizes are assumptions. A network ID is worked out from the hop order, not read from the packets, and needs the usual 10-channel settings. Two pairs on one ID that happen to run in step show as a single link, with no warning. This has not been tried with a real radio or on a Raspberry Pi.";
}

// ---- running ----
async function open(id) {
  const turn = ++loading;
  const get = async f => { const r = await fetch(BASE + id + "/" + f); if (!r.ok) throw new Error(f); return r.json(); };
  const [r, p] = await Promise.all([get("recording.json"), get("packets.json")]);
  if (turn !== loading) return;
  rec = r;
  packets = p.map(([t, len, khz, width, db, link]) => ({ t: t / 1e4, len: len / 1e4, hz: rec.centre + khz * 1e3, width: width * 1e3, db, link }));
  byLink = {};
  for (const x of packets) if (x.link > 0) (byLink[x.link] ??= []).push(x);
  now = rec.open; live = true; focus = null; marks = []; listed = -1;
  t1 = now; t0 = now - 20;
  playing = !matchMedia("(prefers-reduced-motion: reduce)").matches;
  mini.width = 1;
  $("links").replaceChildren(); $("alert").hidden = true; $("saved").textContent = "";
  $("band").textContent = `${mhz(low(), 2)} to ${mhz(low() + rec.span, 2)} MHz`;
  check(); buildOverview(); dirty = true;
}
function frame(at) {
  const dt = Math.min(0.25, (at - last) / 1000);
  last = at;
  if (rec) {
    if (playing && now < rec.seconds) {
      const before = now;
      now = Math.min(rec.seconds, now + dt * speed);
      if (live) { const s = t1 - t0; t1 = now; t0 = now - s; }
      for (const e of rec.events) if (e.raised > before && e.raised <= now && ALERTS.includes(e.kind)) raise(e);
      // nothing visible changes until time has moved on by about a pixel
      if (at - drawn > Math.min(120, (t1 - t0) * 1000 / fall.clientWidth / speed) || now >= rec.seconds) dirty = true;
    }
    if (dirty) {
      dirty = false;
      drawn = at;
      drawFall(); drawAxis(); drawOverview();
      if (at - slow > 90 || !playing) { slow = at; drawSpectrum(); rows(); timeline(); } else if (!live) dirty = true;
      $("play").textContent = now >= rec.seconds ? "Play again" : playing ? "Pause" : "Play";
      $("live").disabled = live;
      $("span").textContent = spanText(t1 - t0);
    }
  }
  requestAnimationFrame(frame);
}
$("session").onchange = e => { open(e.target.value).catch(fail); };
const fail = () => { $("none").hidden = false; $("none").textContent = "This session could not be loaded. Reload the page to try again."; };
new ResizeObserver(() => { dirty = true; }).observe($("screen"));
new MutationObserver(readTheme).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", readTheme);
readTheme();
(async () => {
  sessions = await (await fetch(BASE + "index.json")).json();
  try { accuracy = await (await fetch(BASE + "accuracy.json")).json(); } catch (e) { accuracy = []; }
  $("session").replaceChildren(...sessions.map(s => make("option", { value: s.id, textContent: s.title })));
  await open(sessions[0].id);
})().catch(fail);
requestAnimationFrame(frame);
}
