"use strict";
{
const $ = id => document.getElementById(id);
const BASE = "recordings/";
const ALERTS = ["started", "noise-up", "shared-id"], FACTORY = 25;
const PROTOCOLS = { SiK: "SiK telemetry", mLRS: "mLRS telemetry and control", ELRS: "ExpressLRS", LoRa: "LoRa radios", XBee: "XBee and similar", UNK: "Unknown" };
const TOAST_SECONDS = 12, TOASTS = 3;
// every band has a place on the page; `centre` and `span` are what it shows when nothing is receiving it
const BANDS = [
  { key: "433", name: "433 MHz", holds: hz => hz < 800e6, centre: 433.92e6, span: 2.4e6 },
  { key: "868", name: "868–915 MHz", holds: hz => hz >= 800e6 && hz < 1.2e9, centre: 866.5e6, span: 2.4e6 },
  { key: "24", name: "2.4 GHz", holds: hz => hz >= 1.2e9, centre: 2448.9e6, span: 20e6 },
];
// why a link may be an earlier one, when no registered ID proves it
const REASONS = {
  unregistered: "Same network ID, but no team has registered it",
  factory: "Same network ID, but it is the factory setting, which many radios share",
  shared: "Same ID, but two links have used it at once, or two teams registered it",
  order: "Similar hop order, but too little was heard to work out its ID",
  pattern: "Same hop order, but no team has registered it",
  frequency: "Same frequency, which is all there is to go on",
  shape: "Same width and packet length, which is all there is to go on",
};
let bands = [], sessions = [], session = null, accuracy = [], marks = [];
// one clock for the session; each band keeps its own view of it
let now = 0, length = 0, begins = 0, playing = true, speed = 1, colour = true, focus = null;
// `from` is the earliest moment there is anything to show for: a running monitor forgets what is old
let from = 0;
// what is known of a running monitor, or null if this plays recorded sessions
let feed = null;
// the logs that are being looked back over, joined into one, or null
let review = null;
const DETAIL = 600;     // seconds in view up to which single packets are shown when looking back
const DELAY = 0.8;      // seconds the picture runs behind, so that it can move evenly
let most = 500;         // events in the timeline, which can be thousands in a day
let listed = -1, loading = 0, sound = null, notify = true, theme = {}, last = 0;

const make = (tag, props = {}, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...kids);
  return e;
};
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const two = x => String(x).padStart(2, "0");
const stamp = (t, digits = 0) => {
  const d = new Date(begins + Math.floor(t * 1000 + 1e-6));
  let s = two(d.getUTCHours()) + ":" + two(d.getUTCMinutes()) + ":" + two(d.getUTCSeconds());
  if (digits) s += "." + String(d.getUTCMilliseconds()).padStart(3, "0").slice(0, digits);
  return s;
};
const mhz = (hz, n = 3) => (hz / 1e6).toFixed(n);
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
// there are eight colours, which come round again: in a day there can be more links than that
const hue = n => n >= 1 ? (n - 1) % 8 + 1 : 9;
const colourOf = n => theme.links[hue(n) - 1];
const spanText = s => s < 1 ? Math.round(s * 1000) + " ms" : s < 10 ? s.toFixed(1) + " s" : s < 120 ? Math.round(s) + " s" : lasting(s);
const lasting = s => s < 60 ? Math.round(s) + " s" : s < 3570 ? Math.round(s / 60) + " min" : `${Math.floor(s / 3600 + 1 / 120)} h` + (Math.round(s / 60) % 60 ? ` ${Math.round(s / 60) % 60} min` : "");
const firstPacket = (list, t) => { let a = 0, b = list.length; while (a < b) { const m = (a + b) >> 1; list[m].t < t ? a = m + 1 : b = m; } return a; };
// a remembered choice is a convenience: the page works the same without it
const recall = (key, other) => { try { return localStorage.getItem("rf-monitor:" + key) ?? other; } catch (e) { return other; } };
const remember = (key, value) => { try { localStorage.setItem("rf-monitor:" + key, value); } catch (e) { /* not kept */ } };
const over = () => !feed && now >= length;
const redraw = () => { for (const b of bands) b.dirty = true; };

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
  for (const band of bands) band.buildOverview();
  redraw();
}

function fit(canvas) {
  const r = canvas.getBoundingClientRect(), d = Math.min(2, devicePixelRatio || 1);
  const w = Math.max(1, Math.round(r.width * d)), h = Math.max(1, Math.round(r.height * d));
  if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
  const c = canvas.getContext("2d");
  c.setTransform(d, 0, 0, d, 0, 0);
  return [c, r.width, r.height];
}

const buffer = make("canvas"), column = new Uint8Array(256);
const TIME_STEPS = [0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400];
const HZ_STEPS = [1e5, 2e5, 5e5, 1e6, 2e6, 5e6, 1e7, 2e7, 5e7];

/** One band: its waterfall, spectrum and overview, with a view that moves on its own. */
class Band {
  constructor(def) {
    const name = def.name;
    this.def = def; this.name = name;
    // active: the band is listened to. folded: it is, but shown as a small row
    this.active = recall("active:" + def.key, "on") !== "off";
    this.folded = recall("folded:" + def.key, "off") === "on";
    this.root = $("bandPlot").content.firstElementChild.cloneNode(true);
    this.$ = cls => this.root.querySelector("." + cls);
    this.fall = this.$("fall");
    this.tiles = new Map();
    this.mini = make("canvas");
    this.$("name").textContent = name;
    this.root.setAttribute("aria-label", name);
    this.fall.setAttribute("aria-label", `${name} waterfall: time runs left to right, frequency bottom to top`);
    this.$("spectrum").setAttribute("aria-label", `${name} signal strength by frequency`);
    this.$("overview").setAttribute("aria-label", `${name}, whole session. Drag to move the view`);
    this.$("in").setAttribute("aria-label", `Zoom in on ${name}`);
    this.$("out").setAttribute("aria-label", `Zoom out of ${name}`);
    this.clear();
    this.listen();
  }

  clear() {
    this.rec = null; this.packets = []; this.byLink = {};
    this.t0 = 0; this.t1 = 20; this.live = true;
    this.dirty = true; this.drawn = this.slow = 0;
    this.tiles.clear(); this.mini.width = 1; this.numbers = new Map(); this.status = {}; this.built = 0;
    this.minutes = new Map(); this.stale = false; this.lanes = null; this.$("lanes").hidden = true;
    this.$("tip").hidden = true;
  }

  /** Nothing receives this band: an empty waterfall, so that its place is kept. */
  blank() {
    this.load({ blank: true, centre: this.def.centre, span: this.def.span, seconds: length, levels: [], names: {}, states: [[0.25, 0, []]], events: [], links: [] }, []);
  }

  /** Show the band as it is: a waterfall, a small row, or not listened to. */
  arrange() {
    const { active, folded } = this, fold = this.$("fold");
    this.root.classList.toggle("idle", !active);
    this.root.classList.toggle("folded", active && folded);
    this.$("use").checked = active;
    fold.setAttribute("aria-expanded", String(!folded));
    fold.setAttribute("aria-label", `${folded ? "Expand" : "Collapse"} ${this.name}`);
    fold.title = folded ? "Expand" : "Collapse";
    this.vacancy();
    if (this.rec) this.$("range").textContent = active ? `${mhz(this.low, 2)} to ${mhz(this.low + this.rec.span, 2)} MHz` : "Not active";
    if (!active) this.$("onair").textContent = this.$("noise").textContent = "";
    this.dirty = true;
  }
  /** Why there is nothing to see here, and what can be done about it. */
  vacancy() {
    const box = this.$("empty"), why = this.rec?.blank ? review ? "Not in these logs" : "No receiver on this band" : this.status.problem;
    box.hidden = !why;
    box.firstChild.textContent = why || "";
    this.$("move").hidden = !this.active || !this.canMove();
  }
  /** True if a receiver can be put on this band, and this page may ask for it. */
  canMove() { return !!feed && feed.here && feed.choices.includes(this.def.key) && !feed.receivers.includes(this.def.key); }
  use(on) {
    this.active = on; remember("active:" + this.def.key, on ? "on" : "off");
    if (review) this.whole(); else this.follow();
    this.arrange();
    clearLinks(); listed = -1; size(); redraw(); readout(); timeline();
    if (!on) for (const t of [...$("toasts").children]) if (t.band === this) t.remove();
  }
  fold(on) {
    this.folded = on; remember("folded:" + this.def.key, on ? "on" : "off");
    this.arrange(); size(); redraw();
  }

  load(rec, packets) {
    this.rec = rec;
    this.packets = packets.map(p => this.packet(p));
    for (const p of this.packets) if (p.link > 0) (this.byLink[p.link] ??= []).push(p);
    this.arrange();
    this.buildOverview();
  }

  // ---- a running monitor ----
  begin(about) {
    this.rec = { ...about, running: true, names: {}, states: [], events: [], links: [] };
    this.arrange();
  }
  /** Take in what a running monitor has found since the last time. */
  apply(c) {
    const { rec, packets, numbers } = this, byStart = (list, p) => {
      let i = list.length;
      while (i && list[i - 1].t > p.t) i--;
      list.splice(i, 0, p);
    };
    for (const [id, ...row] of c.packets || []) {
      const p = this.packet(row);
      p.id = id; numbers.set(id, p); byStart(packets, p);
      if (p.link > 0) byStart(this.byLink[p.link] ??= [], p);
    }
    // a packet's link may only become clear later
    for (const [id, link] of c.moved || []) {
      const p = numbers.get(id);
      if (!p) continue;
      if (p.link > 0) { const list = this.byLink[p.link], i = list.indexOf(p); if (i >= 0) list.splice(i, 1); }
      p.link = link;
      if (link > 0) byStart(this.byLink[link] ??= [], p);
    }
    for (const x of c.states || []) {
      let i = rec.states.length;
      while (i && rec.states[i - 1][0] > x[0]) i--;
      if (i && rec.states[i - 1][0] === x[0]) rec.states[i - 1] = x; else rec.states.splice(i, 0, x);
    }
    rec.events.push(...c.events || []);
    Object.assign(rec.names, c.names);
    for (const n of c.gone || []) {
      rec.links = rec.links.filter(l => l.number !== n);
      boxes.get(this)?.querySelector(`[data-link="${n}"]`)?.remove();
      if (focus?.band === this && focus.number === n) focus = null;
    }
    for (const l of c.links || []) {
      const i = rec.links.findIndex(x => x.number === l.number);
      if (i < 0) rec.links.push(l); else rec.links[i] = l;
    }
    if (c.status) { this.status = c.status; this.vacancy(); }
    if (packets.length && packets[0].t < from - 20) this.forget();
  }
  /** Drop what the monitor itself no longer keeps. */
  forget() {
    const drop = list => { const n = firstPacket(list, from - 1); return n ? list.splice(0, n) : []; };
    for (const p of drop(this.packets)) this.numbers.delete(p.id);
    for (const list of Object.values(this.byLink)) drop(list);
    this.rec.states = this.rec.states.filter(x => x[0] >= from - 1);
    for (const l of this.rec.levels) for (const k of this.tiles.keys()) if (k.startsWith(l.name) && (+k.slice(l.name.length) + 1) * l.tile * l.step < from) this.tiles.delete(k);
  }
  /** Rows of a running monitor's waterfall. The newest tile is topped up as it grows. */
  growing(level, i) {
    const key = level.name + i, at = performance.now(), newest = Math.floor(feed.clock / level.step / level.tile);
    if (i < 0 || i > newest) return null;
    let t = this.tiles.get(key);
    if (!t) { this.tiles.set(key, t = { data: null, rows: 0, asked: -1e9, busy: false }); this.spare(); }
    t.used = at;
    if (!t.busy && t.rows < level.tile && at - t.asked > 250) {
      t.busy = true; t.asked = at;
      fetch(`live/${this.def.key}/${level.name}/${i}?from=${t.rows}`).then(r => r.ok ? r.arrayBuffer() : Promise.reject()).then(got => {
        const rows = new Uint8Array(got);
        t.data ??= new Uint8Array(level.tile * 256);
        t.data.set(rows, t.rows * 256);
        // nothing more can come in an earlier tile
        t.rows = i < newest && !rows.length ? level.tile : t.rows + rows.length / 256;
        if (rows.length && !this.live) this.dirty = true;
      }).catch(() => {}).finally(() => { t.busy = false; });
    }
    return t.data;
  }

  // ---- looking back over logs ----
  /** Show joined logs. The waterfall and the packets are fetched when they come into view. */
  lookBackOn({ about, ...found }) {
    this.rec = { ...about, ...found, back: true, seconds: review.seconds, states: [] };
    // every link keeps to one lane, and shares it with links that were on the air at other times
    const lanes = [], apart = length / 400;
    for (const l of this.rec.links) {
      let n = lanes.findIndex(lane => l.spells.every(([a, b]) => lane.every(x => a > x.b + apart || b < x.a - apart)));
      if (n < 0) n = lanes.push([]) - 1;
      lanes[n].push(...l.spells.map(([a, b]) => ({ a, b, l })));
    }
    this.lanes = lanes.map(lane => lane.sort((x, y) => x.a - y.a));
    this.$("lanes").hidden = !lanes.length;
    this.root.style.setProperty("--lanes", Math.min(144, lanes.length * 18) + "px");
    this.arrange(); this.whole();
  }
  drawLanes() {
    if (!this.lanes?.length) return;
    const [c, w, h] = fit(this.$("lanes")), tall = h / this.lanes.length, scale = w / (this.t1 - this.t0), only = focus?.band === this ? focus.number : null;
    c.clearRect(0, 0, w, h); c.font = "12px system-ui"; c.textBaseline = "middle";
    this.lanes.forEach((lane, n) => {
      const y = n * tall;
      for (const { a, b, l } of lane) {
        if (b < this.t0 || a > this.t1) continue;
        const x = Math.max(0, (a - this.t0) * scale), wide = Math.max(2, Math.min(w, (b - this.t0) * scale) - x), dim = only !== null && only !== l.number ? 0.25 : 1;
        c.fillStyle = colourOf(l.number);
        c.globalAlpha = 0.3 * dim; c.fillRect(x, y, wide, tall - 2);
        c.globalAlpha = dim; c.fillRect(x, y + tall - 4, wide, 2);
        const text = [l.name + (l.team ? " · " + l.team : ""), l.name].find(s => c.measureText(s).width + 10 < wide);
        if (text && tall >= 14) { c.fillStyle = theme.ink; c.fillText(text, x + 5, y + (tall - 3) / 2); }
      }
    });
    c.globalAlpha = 1;
  }
  /** The bar under the pointer. */
  barAt(e) {
    const r = this.$("lanes").getBoundingClientRect(), t = this.t0 + (e.clientX - r.left) / r.width * (this.t1 - this.t0), slack = (this.t1 - this.t0) / r.width * 3;
    return this.lanes?.[Math.floor((e.clientY - r.top) / r.height * this.lanes.length)]?.find(x => t > x.a - slack && t < x.b + slack);
  }
  stored(level, i) {
    const key = level.name + i;
    let t = this.tiles.get(key);
    if (i < 0) return null;
    if (t) { t.used = performance.now(); return t.data; }
    this.tiles.set(key, t = { data: null, used: performance.now() });
    fetchBack(`${this.def.key}/${level.name}/${i}`).then(r => r.arrayBuffer()).then(got => {
      t.data = new Uint8Array(got); this.dirty = true;
      if (level.name === this.scale) this.stale = true;
    }).catch(() => setTimeout(() => { this.tiles.delete(key); this.dirty = true; }, 2000));
    this.spare();
    return null;
  }
  /** Fetch the packets in view, and forget those far from it. */
  recall() {
    if (this.t1 - this.t0 > DETAIL) return;
    const a = Math.max(0, Math.floor(this.t0 / 60)), b = Math.floor(Math.min(this.t1, length) / 60);
    for (let m = a; m <= b; m++) if (!this.minutes.has(m)) {
      this.minutes.set(m, []);
      fetchBack(`${this.def.key}/minute/${m}`).then(r => r.json()).then(got => {
        this.minutes.set(m, got.packets.map(p => this.packet(p)));
        this.gather();
      }).catch(() => setTimeout(() => { this.minutes.delete(m); this.dirty = true; }, 2000));
    }
    if (this.minutes.size > 45) for (const m of this.minutes.keys()) if (m < a - 12 || m > b + 12) this.minutes.delete(m);
  }
  gather() {
    this.packets = [...this.minutes.keys()].sort((a, b) => a - b).flatMap(m => this.minutes.get(m));
    this.byLink = {};
    for (const p of this.packets) if (p.link > 0) (this.byLink[p.link] ??= []).push(p);
    this.dirty = true;
  }
  /** Seconds that a link was on the air within what is in view. */
  airtime(l) { return l.spells.reduce((s, [a, b]) => s + Math.max(0, Math.min(b, this.t1) - Math.max(a, this.t0)), 0); }

  packet([t, len, khz, width, db, link]) { return { t: t / 1e4, len: len / 1e4, hz: this.rec.centre + khz * 1e3, width: width * 1e3, db, link }; }

  /** Links that one may be, in words. In a day, a radio that nobody registered can come back dozens of times. */
  oneOf(list) {
    const names = list.map(n => this.nameOf(n));
    return names.length < 4 ? names.join(" or ") : `${this.nameOf(Math.max(...list))} or ${list.length - 1} earlier ones`;
  }
  nameOf(number) { return this.rec.names?.[number] || "Link " + number; }
  get low() { return this.rec.centre - this.rec.span / 2; }
  get shown() { return this.live ? now : Math.min(now, this.t1); }

  // ---- history tiles ----
  tile(level, i) {
    if (this.rec.running) return this.growing(level, i);
    if (this.rec.back) return this.stored(level, i);
    const name = level.files[i];
    if (!name) return null;
    let t = this.tiles.get(name);
    if (t) { t.used = performance.now(); return t.data; }
    t = { data: null, used: performance.now() };
    this.tiles.set(name, t);
    const img = new Image();
    img.onload = () => {
      const c = make("canvas", { width: img.width, height: img.height }).getContext("2d", { willReadFrequently: true });
      c.drawImage(img, 0, 0);
      const d = c.getImageData(0, 0, img.width, img.height).data, out = new Uint8Array(d.length / 4);
      for (let j = 0; j < out.length; j++) out[j] = d[j * 4];
      t.data = out; this.dirty = true;
      if (level.name === "coarse" && this.tiles.get(name) === t) this.buildOverview();
    };
    img.onerror = () => this.tiles.delete(name);
    img.src = BASE + this.rec.id + "/" + name;
    this.spare();
    return null;
  }
  spare() {
    if (this.tiles.size <= (this.rec.back ? 120 : 30)) return;
    const old = [...this.tiles].filter(([k]) => !k.includes(this.rec.back ? "long" : "coarse")).sort((a, b) => a[1].used - b[1].used)[0];
    if (old) this.tiles.delete(old[0]);
  }
  level(name) { return this.rec.levels.find(l => l.name === name); }
  /** Strongest reading per bin over rows [a, b), into `out`. False if not loaded yet. */
  strongest(level, a, b, out) {
    out.fill(0);
    for (let r = a; r < b; r++) {
      const data = this.tile(level, Math.floor(r / level.tile));
      if (!data?.length) return false;
      const at = (r % level.tile) * 256;
      if (at + 256 > data.length) continue;
      for (let i = 0; i < 256; i++) if (data[at + i] > out[i]) out[i] = data[at + i];
    }
    return true;
  }

  // ---- drawing ----
  yOf(hz, h) { return h - (hz - this.low) / this.rec.span * h; }

  drawFall() {
    if (review) this.recall();
    const { t0, t1, rec, packets } = this;
    const [c, w, h] = fit(this.fall), cols = Math.min(1400, Math.round(w)), dt = (t1 - t0) / cols;
    buffer.width = cols; buffer.height = 256;
    const b = buffer.getContext("2d"), image = b.createImageData(cols, 256), px = new Uint32Array(image.data.buffer);
    const wanted = dt < 0.004 ? 0 : dt < 0.04 ? 1 : dt < 4 || !rec.back ? 2 : 3;
    // while the right one is on its way, or if it was not saved, a coarser one does
    const order = rec.blank ? [] : ["fine", "middle", "coarse", "long"].slice(wanted, rec.back ? 4 : 3).map(n => this.level(n));
    for (let x = 0; x < cols; x++) {
      const a = t0 + x * dt, z = a + dt;
      if (a < from || a > now || (review && !review.logs.some(l => a < l.to && z > l.from))) continue;
      for (const level of order) {
        const r = Math.floor(a / level.step);
        if (this.strongest(level, r, Math.max(r + 1, Math.floor(Math.min(z, now) / level.step)), column)) {
          for (let i = 0; i < 256; i++) px[(255 - i) * cols + x] = theme.table[column[i]];
          break;
        }
      }
    }
    b.putImageData(image, 0, 0);
    c.fillStyle = rec.blank ? theme.panel : theme.bg; c.fillRect(0, 0, w, h);
    c.imageSmoothingEnabled = false;
    if (!rec.blank) c.drawImage(buffer, 0, 0, w, h);
    // picking a link singles it out in its own band only
    const only = focus?.band === this ? focus.number : null;
    if ((colour || only !== null) && !(rec.back && t1 - t0 > DETAIL)) {
      const scale = w / (t1 - t0);
      for (let i = firstPacket(packets, t0 - 1); i < packets.length; i++) {
        const p = packets[i];
        if (p.t > t1 || p.t > now) break;
        if (p.link < 1 || p.t + p.len < t0 || (only !== null && p.link !== only)) continue;
        const x = (p.t - t0) * scale, wide = Math.max(1.2, Math.min(p.len, now - p.t) * scale);
        const y = this.yOf(p.hz + p.width / 2, h), tall = Math.max(3, p.width / rec.span * h);
        c.fillStyle = c.strokeStyle = colourOf(p.link);
        if (wide > 26) {
          c.globalAlpha = 0.28; c.fillRect(x, y, wide, tall); c.globalAlpha = 1;
          c.lineWidth = 2; c.strokeRect(x, y, wide, tall);
          if (wide > 60) { c.fillStyle = theme.ink; c.font = "600 13px system-ui"; c.fillText(this.nameOf(p.link), x + 6, y - 5 > 12 ? y - 5 : y + tall + 14); }
        } else { c.globalAlpha = 0.9; c.fillRect(x, y, wide, tall); c.globalAlpha = 1; }
      }
    }
    if (now < t1) { c.fillStyle = theme.ink; c.fillRect((now - t0) / (t1 - t0) * w - 1, 0, 2, h); }
    c.font = "13px system-ui"; c.textBaseline = "middle";
    const step = HZ_STEPS.find(s => s / rec.span * h > 28) || HZ_STEPS[HZ_STEPS.length - 1];
    for (let f = Math.ceil(this.low / step) * step; f < this.low + rec.span; f += step) {
      const y = this.yOf(f, h), s = mhz(f, 1) + " MHz";
      if (y < 11 || y > h - 11) continue;
      c.fillStyle = theme.panel; c.globalAlpha = 0.85; c.fillRect(0, y - 9, c.measureText(s).width + 12, 18); c.globalAlpha = 1;
      c.fillStyle = theme.ink; c.fillRect(0, y, 4, 1); c.fillText(s, 7, y + 0.5);
    }
  }

  drawSpectrum() {
    const [c, w, h] = fit(this.$("spectrum")), { t0, t1 } = this;
    c.clearRect(0, 0, w, h);
    if (this.rec.blank) return;
    const end = Math.min(t1, now);
    let level = this.level(t1 - t0 > 5600 && this.rec.back ? "long" : t1 - t0 > 30 ? "coarse" : "middle");
    // the finer ones may not have been saved
    if (this.rec.back && this.tile(level, Math.floor(Math.max(0, t0) / level.step / level.tile))?.length === 0) level = this.level("coarse");
    const peak = new Uint8Array(256), sum = new Float64Array(256), latest = new Uint8Array(256), row = new Uint8Array(256);
    let n = 0;
    const a = Math.max(0, Math.floor(Math.max(from, t0) / level.step)), b = Math.floor(end / level.step), skip = Math.max(1, Math.floor((b - a) / 900));
    for (let r = a; r < b; r += skip) {
      if (!this.strongest(level, r, r + 1, row)) { if (this.rec.back) continue; return; }
      n++;
      for (let i = 0; i < 256; i++) { if (row[i] > peak[i]) peak[i] = row[i]; sum[i] += Math.pow(10, row[i] / 20); }
    }
    this.strongest(level, Math.max(a, b - Math.ceil(0.25 / level.step)), b, latest);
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
      if (!review) line(i => latest[i] / 2, theme.ink, 1.5, []);
    }
    c.fillStyle = theme.panel; c.fillRect(0, h - 18, w, 18);
    c.fillStyle = theme.soft; c.textAlign = "center"; c.textBaseline = "middle";
    for (const db of [20, 40]) c.fillText(w > 90 ? db + " dB" : db, xOf(db), h - 8);
  }

  drawAxis() {
    const [c, w, h] = fit(this.$("times")), { t0, t1 } = this, span = t1 - t0;
    c.clearRect(0, 0, w, h);
    const digits = span < 0.6 ? 3 : span < 6 ? 1 : 0, room = digits === 3 ? 104 : digits ? 82 : 72;
    const step = TIME_STEPS.find(s => s / span * w > room) || 86400;
    const past = begins / 1000 % step;          // so that the marks fall on round times of day
    c.fillStyle = theme.ink; c.font = "13px system-ui"; c.textBaseline = "middle";
    for (let t = Math.ceil((Math.max(from, t0) + past) / step - 1e-6) * step - past; t <= t1 + 1e-9; t += step) {
      const x = (t - t0) / span * w, s = step < 60 ? stamp(t + 5e-4, digits) : stamp(t + 5e-4).slice(0, 5), half = c.measureText(s).width / 2;
      c.fillRect(x, 0, 1, 5);
      if (x - half > 0 && x + half < w) c.fillText(s, x - half, 14);
    }
  }

  /** The zoom level that suits all there is. */
  get scale() { return this.rec.back && length > 5600 ? "long" : "coarse"; }
  buildOverview() {
    if (!this.rec || this.rec.blank || !theme.table) return;
    const level = this.level(this.scale);
    let data;
    if (this.rec.running || this.rec.back) {
      // what is kept lies in several tiles, and one of them is still growing
      const a = Math.floor(from / level.step), b = Math.max(a + 1, Math.floor(now / level.step));
      data = new Uint8Array((b - a) * 256);
      for (let i = Math.floor(a / level.tile); i * level.tile < b; i++) {
        const part = this.tile(level, i), first = i * level.tile;
        if (part) data.set(part.subarray(Math.max(0, a - first) * 256, Math.min(level.tile, b - first) * 256), Math.max(0, first - a) * 256);
      }
      this.miniSpan = [a * level.step, b * level.step];
    } else {
      data = this.tile(level, 0);
      this.miniSpan = [0, this.rec.seconds];
    }
    if (!data) return;
    let n = data.length / 256;
    if (n > 4000) {             // several days: a picture has its limits
      const by = Math.ceil(n / 4000), few = new Uint8Array(Math.ceil(n / by) * 256);
      for (let i = 0; i < data.length; i++) { const at = Math.floor(i / 256 / by) * 256 + i % 256; if (data[i] > few[at]) few[at] = data[i]; }
      data = few; n = few.length / 256;
    }
    this.mini.width = n; this.mini.height = 64;
    const c = this.mini.getContext("2d"), image = c.createImageData(n, 64), px = new Uint32Array(image.data.buffer);
    for (let r = 0; r < n; r++) for (let y = 0; y < 64; y++) {
      let v = 0;
      for (let k = 0; k < 4; k++) v = Math.max(v, data[r * 256 + y * 4 + k]);
      px[(63 - y) * n + r] = theme.table[v];
    }
    c.putImageData(image, 0, 0);
    if (!this.rec.running) this.dirty = true;
  }
  drawOverview() {
    if (this.rec.running && performance.now() - this.built > 1000) { this.built = performance.now(); this.buildOverview(); }
    if (this.stale) { this.stale = false; this.buildOverview(); }
    const [c, w, h] = fit(this.$("overview")), x = t => (t - from) / (length - from) * w;
    c.fillStyle = theme.panel; c.fillRect(0, 0, w, h);
    if (this.mini.width > 1) {
      const [a, b] = this.miniSpan, end = clamp(now, a, b);
      c.drawImage(this.mini, 0, 0, Math.max(1, this.mini.width * (end - a) / (b - a)), 64, x(a), 0, x(end) - x(a), h);
    }
    for (const e of [...this.rec.events, ...marks]) if (e.raised <= now && e.t >= from && ["started", "stopped", "resumed", "noise-up", "shared-id", "mark", "break"].includes(e.kind)) {
      c.fillStyle = theme.ink; c.beginPath();
      c.moveTo(x(e.t) - 5, 0); c.lineTo(x(e.t) + 5, 0); c.lineTo(x(e.t), 8); c.fill();
    }
    c.fillStyle = theme.soft;
    for (const l of review?.logs || []) if (l.from > 0) c.fillRect(x(l.from), h - 6, 2, 6);     // where one log ends and the next begins
    const a = clamp(x(this.t0), 0, w), b = clamp(x(this.t1), 0, w);
    c.fillStyle = theme.bg; c.globalAlpha = 0.6; c.fillRect(0, 0, a, h); c.fillRect(b, 0, w - b, h); c.globalAlpha = 1;
    c.strokeStyle = theme.ink; c.lineWidth = 2; c.strokeRect(a + 1, 1, Math.max(4, b - a - 2), h - 2);
  }

  facts() {
    if (review) {
      const n = this.rec.links.filter(l => this.airtime(l) > 0).length;
      this.$("onair").textContent = this.rec.blank ? this.folded ? "Not in these logs" : "" : plural(n, "link") + " in view";
      this.$("noise").textContent = ""; this.$("span").textContent = spanText(this.t1 - this.t0);
      return;
    }
    const n = this.onAir(this.shown).length, rise = this.stateAt(this.shown)[1], noise = this.$("noise");
    // nothing can be said about a band that nothing receives
    this.$("onair").textContent = this.rec.blank || this.status.problem ? this.folded ? this.status.problem || "No receiver on this band" : "" : plural(n, "link") + (this.live || this.folded ? " on the air" : " on the air then");
    noise.textContent = this.rec.blank || this.status.problem ? "" : this.status.overloaded ? "Overloaded: lower the gain" : `noise ${rise >= 1 ? "+" : ""}${Math.round(rise)} dB`;
    noise.classList.toggle("loud", rise >= 4 || !!this.status.overloaded);
    this.$("live").disabled = this.live;
    this.$("span").textContent = spanText(this.t1 - this.t0);
  }

  // ---- links ----
  stateAt(t) {
    const s = this.rec.states;
    let a = 0, b = s.length;
    while (a < b) { const m = (a + b) >> 1; s[m][0] <= t + 1e-6 ? a = m + 1 : b = m; }
    const last = s[Math.max(0, a - 1)];
    // a running monitor says how things are four times a second. If not, it hears nothing
    return this.rec.running && (!last || t - last[0] > 1.5) ? [t, 0, []] : last;
  }
  /** [link, strength, packets a second] for each link on the air. Looking back, a link counts from its first packet. */
  onAir(t) {
    const heard = this.stateAt(t)[2];
    if (this.live) return heard;
    return this.rec.links.filter(l => l.found <= now && l.first <= t).map(l => {
      const mine = this.byLink[l.number] || [], i = firstPacket(mine, t) - 1, p = mine[Math.max(0, i)];
      return p && p.t <= t && t - p.t < 3 ? heard.find(s => s[0] === l.number) || [l.number, p.db, 0] : null;
    }).filter(Boolean);
  }

  // ---- moving about ----
  follow() { this.live = true; const s = this.t1 - this.t0; this.t1 = now; this.t0 = now - s; this.dirty = true; }
  look(t, span) { this.live = false; this.t0 = t - span / 2; this.t1 = t + span / 2; this.keep(); }
  whole() { this.live = false; this.t0 = from; this.t1 = length; this.keep(); }
  keep() {
    const s = clamp(this.t1 - this.t0, 0.02, length - from);
    let a = clamp(this.t0, Math.min(from, now - s), Math.max(now - s * 0.4, from));
    if (a + s < from) a = from;
    this.t0 = a; this.t1 = a + s; this.dirty = true;
  }
  zoom(k, at) {
    const s = clamp((this.t1 - this.t0) * k, 0.02, length - from), anchor = at ?? (this.live ? now : (this.t0 + this.t1) / 2);
    const f = (anchor - this.t0) / (this.t1 - this.t0);
    this.t0 = anchor - f * s; this.t1 = this.t0 + s;
    if (this.live) { this.t1 = now; this.t0 = now - s; }
    this.keep();
  }

  listen() {
    const fall = this.fall, tip = this.$("tip"), over = this.$("overview"), fingers = new Map();
    let drag = null;
    const timeAt = x => { const r = fall.getBoundingClientRect(); return this.t0 + (x - r.left) / r.width * (this.t1 - this.t0); };
    fall.addEventListener("pointerdown", e => {
      fingers.set(e.pointerId, e.clientX);
      fall.setPointerCapture?.(e.pointerId);
      drag = { x: e.clientX, t0: this.t0, t1: this.t1, moved: false, gap: null };
      if (fingers.size === 2) { const [a, b] = fingers.values(); drag.gap = Math.abs(a - b) || 1; drag.mid = timeAt((a + b) / 2); drag.moved = true; }
    });
    fall.addEventListener("pointermove", e => {
      if (fingers.has(e.pointerId)) fingers.set(e.pointerId, e.clientX);
      if (!drag || !fingers.size) return this.hint(e);
      if (drag.gap) {
        if (fingers.size < 2) return;
        const [a, b] = fingers.values(), s = clamp((drag.t1 - drag.t0) * drag.gap / (Math.abs(a - b) || 1), 0.02, length - from), f = (drag.mid - drag.t0) / (drag.t1 - drag.t0);
        this.live = false; this.t0 = drag.mid - f * s; this.t1 = this.t0 + s; this.keep();
      } else if (drag.moved || Math.abs(e.clientX - drag.x) > 5) {
        drag.moved = true; this.live = false; tip.hidden = true;
        const by = (e.clientX - drag.x) / fall.getBoundingClientRect().width * (drag.t1 - drag.t0);
        this.t0 = drag.t0 - by; this.t1 = drag.t1 - by; this.keep();
      }
    });
    const lift = e => { fingers.delete(e.pointerId); if (drag && !drag.moved && e.type === "pointerup") this.hint(e); if (!fingers.size) drag = null; };
    fall.addEventListener("pointerup", lift);
    fall.addEventListener("pointercancel", lift);
    fall.addEventListener("pointerleave", e => { if (e.pointerType === "mouse") tip.hidden = true; });
    fall.addEventListener("wheel", e => {
      if (!e.ctrlKey && document.activeElement !== fall) return;
      e.preventDefault();
      this.zoom(Math.exp(clamp(e.deltaY, -80, 80) * (e.ctrlKey ? 0.012 : 0.004)), this.live ? undefined : timeAt(e.clientX));
    }, { passive: false });
    fall.addEventListener("keydown", e => {
      const s = (this.t1 - this.t0) * 0.2, move = by => { this.live = false; this.t0 += by; this.t1 += by; this.keep(); };
      const act = {
        ArrowLeft: () => move(-s), ArrowRight: () => move(s), "+": () => this.zoom(0.5), "=": () => this.zoom(0.5),
        "-": () => this.zoom(2), Home: () => review ? this.whole() : this.follow(), " ": () => $("play").click(),
      }[e.key];
      if (act) { e.preventDefault(); act(); }
    });
    const lanes = this.$("lanes");
    lanes.addEventListener("pointermove", e => {
      const x = this.barAt(e);
      lanes.title = x ? `${x.l.name}${x.l.team ? ", " + x.l.team : ""}\n${stamp(x.a)} to ${stamp(x.b)}` : "";
    });
    lanes.addEventListener("click", e => pick(this, this.barAt(e)?.l.number));
    const jump = e => { const r = over.getBoundingClientRect(); this.look(from + (e.clientX - r.left) / r.width * (length - from), this.t1 - this.t0); };
    over.addEventListener("pointerdown", e => { over.setPointerCapture?.(e.pointerId); jump(e); });
    over.addEventListener("pointermove", e => { if (e.buttons) jump(e); });
    this.$("in").onclick = () => this.zoom(0.5);
    this.$("out").onclick = () => this.zoom(2);
    this.$("live").onclick = () => this.follow();
    this.$("whole").onclick = () => this.whole();
    this.$("use").onchange = e => this.use(e.target.checked);
    this.$("fold").onclick = () => this.fold(!this.folded);
    this.$("move").onclick = () => { move(this); if (this.folded) this.fold(false); };
  }

  /** What is under the pointer: time, frequency, strength and packet. */
  hint(e) {
    if (!this.rec) return;
    const { t0, t1, rec, packets } = this, r = this.fall.getBoundingClientRect(), tip = this.$("tip");
    const t = t0 + (e.clientX - r.left) / r.width * (t1 - t0), hz = this.low + (1 - (e.clientY - r.top) / r.height) * rec.span;
    if (t < from || t > now) { tip.hidden = true; return; }
    const slack = (t1 - t0) / r.width * 3;
    let hit = null;
    for (let i = firstPacket(packets, t - 1); i < packets.length && packets[i].t < t + slack; i++) {
      const p = packets[i];
      if (p.t + p.len > t - slack && Math.abs(p.hz - hz) < p.width / 2 + rec.span / r.height * 3 && (!hit || p.link > 0)) hit = p;
    }
    const l = hit && rec.links.find(x => x.number === hit.link && x.found <= now);
    tip.textContent = hit
      ? `${l ? `${l.name}, ${l.kind}` : hit.link === 0 ? "Partly outside the view" : "Not part of a link"}\n${stamp(hit.t, 3)}, ${(hit.len * 1000).toFixed(1)} ms long\n${mhz(hit.hz)} MHz, ${Math.round(hit.width / 1000)} kHz wide, ${hit.db} dB`
      : `${stamp(t, t1 - t0 < 6 ? 3 : 1)}\n${mhz(hz)} MHz`;
    tip.hidden = false;
    const x = e.clientX - r.left, y = e.clientY - r.top;
    tip.style.left = clamp(x + 14, 0, Math.max(0, r.width - tip.offsetWidth)) + "px";
    tip.style.top = (y > r.height / 2 ? y - tip.offsetHeight - 14 : y + 18) + "px";
  }

  frame(at) {
    if (!this.dirty) return false;
    this.dirty = false;
    this.drawn = at;
    if (!this.folded) { this.drawLanes(); this.drawFall(); this.drawAxis(); this.drawOverview(); }
    if (at - this.slow > 90 || !playing || over()) {
      this.slow = at;
      if (!this.folded) this.drawSpectrum();
      this.facts();
      return true;
    }
    if (!this.live) this.dirty = true;
    return false;
  }
}
const watched = () => bands.filter(b => b.rec && b.active);

// ---- the Link List ----
const boxes = new Map();
function clearLinks() {
  boxes.clear();
  $("links").replaceChildren(...watched().map(b => {
    const box = make("section", {}, make("h3", { textContent: b.name }), make("p", { className: "none", textContent: b.rec.blank && review ? "Not in these logs." : review ? "No links were heard." : b.rec.blank && feed ? "No receiver on this band." : "No links heard yet." }));
    boxes.set(b, box);
    return box;
  }));
  if (!watched().length) $("links").append(make("p", { className: "none", textContent: "No band is active. Tick one to listen to it." }));
}
/** The part of a band's list that holds one protocol, made when its first link appears. */
function groupFor(box, code) {
  let group = box.querySelector(`[data-code="${code}"]`);
  if (!group) {
    const order = Object.keys(PROTOCOLS), later = [...box.querySelectorAll("[data-code]")].find(g => order.indexOf(g.dataset.code) > order.indexOf(code));
    group = make("div", {}, make("h4", { textContent: PROTOCOLS[code] || code }));
    group.dataset.code = code;
    box.insertBefore(group, later || null);
  }
  return group;
}
function rowFor(l, band) {
  // the heading above it gives the protocol, so the row adds only what differs
  const detail = l.detail ? l.detail[0].toUpperCase() + l.detail.slice(1) : "";
  const row = make("button", { className: "link", type: "button" },
    make("div", {}, make("div", { className: "who" }, make("i"), make("b", { textContent: l.name }), make("span", { className: "state" })),
      make("span", { className: "kind", textContent: detail, hidden: !detail }), make("span", { className: "id" })),
    make("div", { className: "db" }), make("span", { className: "where" }), make("canvas"));
  row.dataset.link = l.number;
  row.style.setProperty("--c", `var(--l${hue(l.number)})`);
  row.setAttribute("aria-pressed", String(focus?.band === band && focus.number === l.number));
  row.onclick = () => pick(band, l.number);
  return row;
}
/** Single out a link, or none if it was already or there is no such number. */
function pick(band, number) {
  focus = !number || (focus?.band === band && focus.number === number) ? null : { band, number };
  for (const [b, box] of boxes) for (const r of box.querySelectorAll(".link")) r.setAttribute("aria-pressed", String(focus?.band === b && focus.number === +r.dataset.link));
  redraw();
}
function rows(band) {
  const box = boxes.get(band), t = band.shown, air = review ? [] : band.onAir(t), { rec, t0, t1 } = band;
  if (!box) return;
  for (const l of rec.links) {
    if (l.found > now) continue;
    let row = box.querySelector(`[data-link="${l.number}"]`);
    if (!row) {
      row = rowFor(l, band);
      const group = groupFor(box, l.code);
      // in order of number, whichever was found first
      group.insertBefore(row, [...group.querySelectorAll(".link")].find(r => +r.dataset.link > l.number) || null);
      box.querySelector(".none").hidden = true;
    }
    if (rec.running) {
      const name = row.querySelector("b"), kind = row.querySelector(".kind"), detail = l.detail ? l.detail[0].toUpperCase() + l.detail.slice(1) : "";
      if (name.textContent !== l.name) name.textContent = l.name;
      if (kind.textContent !== detail) { kind.textContent = detail; kind.hidden = !detail; }
    }
    const seconds = review ? band.airtime(l) : 0, here = review ? seconds > 0 : air.find(s => s[0] === l.number), mine = band.byLink[l.number] || [];
    const at = firstPacket(mine, t) - 1, lastHeard = at >= 0 ? mine[at].t + mine[at].len : rec.running ? l.last : l.first;
    const id = row.querySelector(".id"), state = row.querySelector(".state");
    const maybe = l.like && l.suspected <= now, back = rec.events.some(e => e.kind === "resumed" && e.link === l.number && e.raised <= now && e.t <= t);
    state.textContent = (review ? here ? `On the air for ${lasting(Math.max(1, seconds))}` : "" : here ? "On the air" : "Off the air") + (maybe ? `, ${l.sure} ${band.oneOf(l.like)}` : here && back && !review ? " again, ID matched" : "");
    if (review) { row.hidden = !here; if (!here) continue; }
    state.classList.toggle("maybe", !!(here && maybe));
    state.classList.toggle("off", !here);
    const shared = rec.events.filter(e => e.kind === "shared-id" && e.raised <= now && e.links.includes(l.number)).flatMap(e => e.links).filter(n => n !== l.number);
    const clash = shared.length ? `, shared with ${shared.map(n => band.nameOf(n)).join(" and ")}` : "";
    if (l.idLabel !== undefined && l.idLabel !== null) {
      id.hidden = false;
      id.textContent = l.identified !== null && l.identified <= now ? (l.code === "mLRS" ? "" : "ID ") + l.idLabel + clash : "identifying the ID…";
    } else {
      id.hidden = l.network === null || l.network === undefined || l.identified > now;
      id.textContent = id.hidden ? "" : `network ID ${l.network}` + (l.team ? " · " + l.team : "") + (clash || (l.network === FACTORY ? " (factory setting)" : ""));
    }
    id.classList.toggle("warn", shared.length > 0);
    row.classList.toggle("off", !here);
    row.querySelector(".where").textContent = (l.high - l.low > 20000 ? `${mhz(l.low, 2)} to ${mhz(l.high, 2)} MHz` : mhz(l.low) + " MHz") + " · " +
      (review ? `${stamp(l.first)} to ${stamp(l.last)}` : here ? `since ${stamp(l.first)}` : t < l.first ? "not yet on the air" : `${stamp(l.first)} to ${stamp(lastHeard)}`).replace(/ /g, "\u00a0");
    if (!review) row.querySelector(".db").replaceChildren(here ? (here[1] === null ? "weak" : Math.round(here[1]) + " dB") : "", make("small", { textContent: here ? "above noise" : "" }));
    if ($("side").hidden || $("paneLinks").hidden) continue;
    const [c, w, h] = fit(row.querySelector("canvas")), scale = w / (t1 - t0);
    c.clearRect(0, 0, w, h);
    c.fillStyle = theme.line; c.fillRect(0, h - 1, w, 1);
    c.fillStyle = colourOf(l.number);
    if (review && t1 - t0 > 60) {
      for (const [a, b] of l.spells) if (a < t1 && b > t0) c.fillRect((a - t0) * scale, 0, Math.max(2, (b - a) * scale), h - 1);
      continue;
    }
    for (let i = firstPacket(mine, t0 - 1); i < mine.length && mine[i].t < Math.min(t1, now); i++) {
      const p = mine[i];
      c.fillRect((p.t - t0) * scale, 0, Math.max(1, p.len * scale), h - 1);
    }
  }
  if (review) for (const group of box.querySelectorAll("[data-code]")) group.hidden = !group.querySelector(".link:not([hidden])");
}
function readout() {
  if (review) return;           // it says what it is of, once
  const on = watched().reduce((n, b) => n + b.stateAt(now)[2].length, 0);
  $("count").textContent = on;
  $("countText").textContent = (on === 1 ? "link" : "links") + " on the air";
  $("clock").textContent = stamp(now, 1);
}

// ---- timeline ----
/** What happened, in words: [title, more]. `band` is null for the operator's own marks. */
function words(e, band) {
  if (!band) return e.kind === "break" ? [`Nothing recorded for ${lasting(e.seconds)}`, "The monitor was not running"]
    : e.kind === "log" ? ["New log started", "Everything before this is saved. See Logs"] : [e.text, "Added by you"];
  // a link that turned out to be an earlier one has no row of its own any more
  const l = band.rec.links.find(x => x.number === e.link) || { kind: "Later matched to an earlier link" };
  const name = band.nameOf(e.link), names = (list, word) => list.map(n => band.nameOf(n)).join(word);
  switch (e.kind) {
    case "present": return [`${name} already on the air`, l.kind];
    case "started": return [`New link ${name}`, `${l.kind}, reported ${(e.raised - e.t).toFixed(1)} s after its first packet`];
    case "suspected": return [`${name} is ${e.sure} ${band.oneOf(e.like)}`, REASONS[e.why] || ""];
    case "resumed": return [`${name} came back`, `${l.kind}, matched by its registered ID ${l.idLabel || `${l.network} · ${l.team}`}` +
      (band.rec.events.some(x => x.kind === "started" && x.link === e.was && Math.abs(x.t - e.t) < 0.5) ? `. First listed as ${band.nameOf(e.was)}` : "")];
    case "stopped": return [`${name} stopped`, "Last packet heard at this time"];
    case "shared-id": return [`${names(e.links, " and ")} share ${typeof e.network === "number" ? "network " : ""}ID ${e.network}`, "Their radios could pick each other up. Give one team a different ID"];
    case "identified": return [`${name} identified`, (l.network ? "Network ID " : l.code === "mLRS" ? "Matched by its " : "ExpressLRS ID ") + e.label];
    case "merged": return e.why === "type" ? [`${name} is ${band.nameOf(e.into)}`, "Enough was heard to tell its type"] : [`${name} was ${band.nameOf(e.into)}`, "The same radio had been counted twice"];
    case "gap": return [`Nothing received for ${e.seconds < 10 ? e.seconds.toFixed(1) : Math.round(e.seconds)} s`, "Links are listed again as they are heard"];
    case "noise-up": return [`Noise rose by ${e.db} dB`, "Across the whole band"];
    case "noise-down": return ["Noise back to normal", ""];
    case "brief": return [`Short signal at ${mhz(e.frequency)} MHz`, `${e.seconds.toFixed(2)} s, too brief to be a link`];
    default: return [e.kind, ""];
  }
}
const happened = () => [...watched().flatMap(band => band.rec.events.map(e => ({ e, band }))), ...marks.map(e => ({ e, band: null }))].filter(x => x.e.raised <= now);
function show({ e, band }) {
  if (band?.folded) band.fold(false);
  for (const b of band ? [band] : watched()) b.look(e.t, e.kind === "noise-up" ? 12 : 4);
  (band || watched()[0])?.root.scrollIntoView({ block: "nearest" });
}
function timeline() {
  const seen = happened().sort((a, b) => b.e.t - a.e.t || b.e.raised - a.e.raised);
  if (seen.length === listed) return;
  listed = seen.length;
  $("events").replaceChildren(...seen.slice(0, most).map(x => {
    const [title, more] = words(x.e, x.band);
    const b = make("button", { type: "button" }, make("time", { textContent: stamp(x.e.t, 3) + (x.band ? " · " + x.band.name : "") }), make("b", { textContent: title }), make("span", { textContent: more }));
    b.onclick = () => show(x);
    return make("li", { className: ALERTS.includes(x.e.kind) ? "loud" : "" }, b);
  }));
  if (!seen.length) $("events").append(make("li", { textContent: review ? "Nothing happened." : "Nothing yet." }));
  if (seen.length > most) {
    const more = make("button", { type: "button" }, make("b", { textContent: `Show ${Math.min(500, seen.length - most)} earlier ones` }), make("span", { textContent: `${seen.length} in all` }));
    more.onclick = () => { most += 500; listed = -1; timeline(); };
    $("events").append(make("li", {}, more));
  }
}

// ---- notifications: they float over the page, so nothing moves ----
function raise(x) {
  if (!notify) return;
  const [title, more] = words(x.e, x.band), { e } = x;
  const at = e.kind === "shared-id" ? "" : " at " + stamp(e.t, 1);
  const go = make("button", { type: "button", className: "show", textContent: "Show me" });
  const close = make("button", { type: "button", textContent: "Dismiss" });
  const toast = make("div", { className: "toast" }, make("b", { textContent: title + at }), make("span", { textContent: `${x.band.name}. ${more}.` }), make("div", {}, go, close));
  toast.band = x.band;
  let timer = 0;
  const leave = () => { clearTimeout(timer); toast.remove(); };
  const wait = () => { clearTimeout(timer); timer = setTimeout(leave, TOAST_SECONDS * 1000); };
  go.onclick = () => { show(x); leave(); };
  close.onclick = leave;
  // reading it or reaching for a button keeps it there
  for (const k of ["pointerenter", "focusin"]) toast.addEventListener(k, () => clearTimeout(timer));
  for (const k of ["pointerleave", "focusout"]) toast.addEventListener(k, wait);
  $("toasts").append(toast);
  while ($("toasts").children.length > TOASTS) $("toasts").firstElementChild.remove();
  wait();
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
function setNotify(on) {
  notify = on;
  $("notify").setAttribute("aria-checked", String(on));
  $("sound").disabled = !on;      // the sound belongs to the notifications
  if (!on) $("toasts").replaceChildren();
}
$("notify").onclick = () => { setNotify(!notify); remember("notify", notify ? "on" : "off"); };
$("sound").onclick = e => {
  if (sound) { sound.close(); sound = null; } else { sound = new (window.AudioContext || window.webkitAudioContext)(); chime(); }
  e.currentTarget.setAttribute("aria-checked", String(!!sound));
};

// ---- the sidebar ----
const TABS = { links: ["tabLinks", "paneLinks"], events: ["tabEvents", "paneEvents"] };
function setTab(name) {
  for (const [key, [tab, pane]] of Object.entries(TABS)) {
    $(tab).setAttribute("aria-selected", String(key === name));
    $(tab).tabIndex = key === name ? 0 : -1;
    $(pane).hidden = key !== name;
  }
  $("saved").textContent = "";
  redraw();
}
for (const [key, [tab]] of Object.entries(TABS)) {
  $(tab).onclick = () => { setTab(key); remember("tab", key); };
  $(tab).addEventListener("keydown", e => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const other = key === "links" ? "events" : "links";
    e.preventDefault(); setTab(other); remember("tab", other); $(TABS[other][0]).focus();
  });
}
function setSidebar(on) {
  $("side").hidden = !on;
  document.querySelector("main").classList.toggle("wide", !on);
  $("sidebar").setAttribute("aria-expanded", String(on));
  $("sidebar").querySelector("span").textContent = on ? "Hide sidebar" : "Show sidebar";
  redraw();
}
$("sidebar").onclick = () => {
  const on = $("side").hidden;
  setSidebar(on); remember("sidebar", on ? "on" : "off");
  // on a phone it sits below the waterfalls
  if (on && $("side").getBoundingClientRect().top > innerHeight - 80) $("side").scrollIntoView({ block: "start" });
};

/** Share the height of the window between the open waterfalls, so that all of them can be seen. */
function size() {
  const on = watched().filter(b => !b.folded), top = $("bands").getBoundingClientRect().top + scrollY, page = $("screen").getBoundingClientRect().top + scrollY;
  $("side").style.setProperty("--side", Math.round(innerHeight - page - 8) + "px");
  if (!on.length) return;
  // on a phone, where the page scrolls anyway, keep them a readable height
  if (matchMedia("(max-width: 720px)").matches) return $("bands").style.setProperty("--fall", ([0, 320, 220][on.length] || 150) + "px");
  const extra = $("bands").getBoundingClientRect().height - on.reduce((h, b) => h + b.$("plot").getBoundingClientRect().height, 0);
  $("bands").style.setProperty("--fall", Math.max(84, Math.floor((innerHeight - top - extra - 6) / on.length)) + "px");
}

// ---- the menus: recorded simulations, or logs ----
function setMenu(name) {
  for (const x of ["simulation", "logs"]) {
    $(x + "Box").hidden = x !== name;
    $(x).setAttribute("aria-expanded", String(x === name));
  }
}
const menuOpen = () => ["simulation", "logs"].find(x => !$(x + "Box").hidden);
$("simulation").onclick = () => { setMenu(menuOpen() ? null : "simulation"); if (menuOpen()) $("session").focus(); };
$("logs").onclick = () => { setMenu(menuOpen() ? null : "logs"); if (menuOpen()) listLogs(); };
addEventListener("pointerdown", e => { if (!e.target.closest?.(".menu")) setMenu(null); });
addEventListener("keydown", e => { const x = menuOpen(); if (e.key === "Escape" && x) { setMenu(null); $(x).focus(); } });

// ---- logs ----
const send = (path, x) => fetch(path, { method: "POST", body: JSON.stringify(x) }).then(r => { if (!r.ok) throw new Error(r.status); });
const dayOf = (date, long) => new Date(date).toLocaleDateString("en-GB", { timeZone: "UTC", weekday: long ? "long" : undefined, day: "numeric", month: "long", year: long ? undefined : "numeric" });
const bytes = n => n < 995e6 ? Math.max(1, Math.round(n / 1e6)) + " MB" : (n / 1e9).toFixed(1) + " GB";
const picked = () => [...$("days").querySelectorAll("input:checked")].map(x => x.value);
/** A link that looks back in a tab of its own, so that the live page keeps watch. */
const lookBack = (text, ask) => make("a", { className: "button", textContent: text, href: "?" + new URLSearchParams(ask), target: review ? "" : "_blank" });
async function listLogs() {
  let found;
  try { found = await (await fetch("logs.json")).json(); } catch (e) { return $("days").replaceChildren(make("p", { textContent: "The logs could not be read." })); }
  const chosen = new Set(picked()), days = new Map();
  for (const l of found.logs) days.set(l.day, [...days.get(l.day) || [], l]);
  const hm = t => new Date(t * 1000).toISOString().slice(11, 16);
  $("days").replaceChildren(...[...days].reverse().map(([day, logs]) => make("section", {},
    make("h3", {}, dayOf(day, true), lookBack("Open whole day", { day })),
    ...logs.reverse().map(l => {
      const label = make("label", {}, make("input", { type: "checkbox", value: l.id, checked: chosen.has(l.id) }),
        make("span", { textContent: `${hm(l.from)} to ${hm(l.to)}` + (l.id === found.current ? ", still going" : "") }),
        make("span", { textContent: `${plural(l.links, "link")}, ${bytes(l.size)}` }));
      return label;
    }))));
  if (!found.logs.length) $("days").replaceChildren(make("p", { textContent: "No logs yet." }));
  $("folder").textContent = found.folder ? "Kept in " + found.folder : "";
  $("folder").hidden = !found.folder;
  choose();
}
function choose() {
  const n = picked().length;
  $("openLogs").disabled = !n;
  $("openLogs").textContent = n > 1 ? `Open ${n} logs as one` : n ? "Open this log" : "Open selected logs";
}
$("days").onchange = choose;
$("openLogs").onclick = () => lookBack("", { logs: picked().join() }).click();
$("newLog").onclick = async () => {
  const b = $("newLog");
  b.disabled = true;
  try { await send("log", { now: true }); b.textContent = "Log saved"; } catch (e) { b.textContent = "Not saved"; }
  // twice by mistake would make a log of nothing
  setTimeout(() => { b.disabled = false; b.textContent = "New log"; }, 2500);
};
function setEvery() {
  const minutes = clamp(Math.round(+$("every").value) || 60, 1, 1440);
  $("every").value = minutes;
  send("log", { every: $("autoLog").checked ? minutes : 0 }).catch(() => {});
}
$("autoLog").onchange = $("every").onchange = setEvery;
/** Say how the present log stands. */
function logState() {
  const log = feed.log, mine = !!log && feed.here;
  $("logsMenu").hidden = !log;
  $("newLog").hidden = $("auto").hidden = !mine;
  if (!log || $("logsBox").hidden) return;
  $("thisLog").textContent = `This log began at ${stamp(log.start).slice(0, 5)} UTC` + (log.next ? `. The next one begins at ${stamp(log.next).slice(0, 5)}.` : ".");
  if ($("auto").contains(document.activeElement)) return;
  $("autoLog").checked = log.every > 0;
  if (log.every > 0 || !$("every").value) $("every").value = log.every || 60;
}
/** A new log has begun: the list and the timeline start afresh, with the links that are on the air. */
function turnOver(since) {
  marks = [...marks.filter(x => x.t >= since), { kind: "log", t: since, raised: since }];
  for (const b of bands) if (b.rec?.running) {
    b.rec.events = b.rec.events.filter(e => e.raised >= since);
    b.rec.links = b.rec.links.filter(l => l.active || l.last >= since);
    if (focus?.band === b && !b.rec.links.some(l => l.number === focus.number)) focus = null;
  }
  listed = -1; clearLinks(); redraw();
  if (menuOpen() === "logs") listLogs();
}

// ---- looking back over logs ----
let again = null;
async function openReview() {
  const r = await fetch("review.json" + location.search);
  if (!r.ok) throw new Error(r.status);
  return r.json();
}
/** Something of these logs. The monitor closes logs that nobody has looked at for a while, and then opens them again. */
async function fetchBack(what) {
  let r = await fetch(`review/${review.key}/${what}`);
  if (r.status === 404) {
    again ??= openReview().then(x => { review.key = x.key; }).finally(() => { again = null; });
    await again;
    r = await fetch(`review/${review.key}/${what}`);
  }
  if (!r.ok) throw new Error(r.status);
  return r;
}
async function lookOver() {
  document.body.classList.add("review");
  review = await openReview();
  begins = Math.round(review.start * 1000); now = length = review.seconds; from = 0; playing = false; marks = review.marks;
  const day = dayOf(begins), end = dayOf(begins + length * 1000);
  session = { id: new Date(begins).toISOString().slice(0, 10), simulated: false, about: "" };
  document.title = `${day}, RF link monitor`;
  for (const b of bands) {
    b.clear(); b.$("whole").textContent = "All";
    const found = review.bands[b.def.key];
    if (found) b.lookBackOn(found); else { b.blank(); b.whole(); }
    b.folded = recall("folded:" + b.def.key, found ? "off" : "on") === "on";
    b.arrange();
  }
  const links = Object.values(review.bands).reduce((n, b) => n + b.links.length, 0);
  $("count").textContent = links; $("countText").textContent = (links === 1 ? "link" : "links") + " heard";
  $("clock").textContent = `${stamp(0).slice(0, 5)} to ${stamp(length).slice(0, 5)}`;
  $("source").textContent = `${review.simulated ? "Simulated signals, " : ""}${day}${end === day ? "" : " to " + end}, ${review.logs.length === 1 ? "1 log" : review.logs.length + " logs as one"}`;
  $("source").hidden = $("toLive").hidden = $("logsMenu").hidden = false;
  clearLinks(); check(); size(); redraw();
}

// ---- the whole session ----
$("play").onclick = () => {
  if (feed) {
    // a running monitor cannot be stopped from here: this only holds the picture still
    const hold = watched().some(b => b.live);
    for (const b of watched()) if (hold) b.live = false; else b.follow();
    return redraw();
  }
  if (now >= length) {
    now = 0; listed = -1; marks = []; playing = true;
    for (const b of bands) { b.t1 = 0; b.t0 = -20; b.follow(); }
    clearLinks(); $("toasts").replaceChildren();
  } else playing = !playing;
  redraw();
};
$("speed").onchange = e => { speed = +e.target.value; };
$("colour").onclick = e => { colour = !colour; e.currentTarget.setAttribute("aria-pressed", String(colour)); redraw(); };
$("mark").onclick = () => {
  // the monitor keeps it, and tells every page
  if (feed?.here) return void send("mark", { t: now }).catch(() => {});
  marks.push({ kind: "mark", t: now, raised: now, text: "Mark " + (marks.filter(x => x.kind === "mark").length + 1) }); listed = -1; redraw();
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
// by protocol, then number, as in the Link List
const inOrder = (a, b) => Object.keys(PROTOCOLS).indexOf(a.code) - Object.keys(PROTOCOLS).indexOf(b.code) || a.number - b.number;
const dated = t => new Date(begins).toISOString().slice(0, 10) + " " + stamp(t, 3);
$("saveLinks").onclick = () => save(`links-${session.id}.csv`, [["link", "band", "type", "first heard (UTC)", "last heard (UTC)", "packets", "lowest channel (MHz)", "highest channel (MHz)", "ID", "may be earlier link"],
  ...watched().flatMap(b => b.rec.links.filter(l => l.found <= now).sort(inOrder).map(l => {
    const m = (b.byLink[l.number] || []).filter(p => p.t <= now), z = b.rec.running || review ? null : m[m.length - 1], known = l.identified !== null && l.identified <= now;
    return [l.name, b.name, l.kind, dated(l.first), dated(z ? z.t + z.len : l.last), b.rec.running || review ? l.packets : m.length, mhz(l.low), mhz(l.high), known ? l.idLabel ?? l.network + (l.team ? " · " + l.team : "") : "",
      l.like && l.suspected <= now ? `${l.sure} ${l.like.map(n => b.nameOf(n)).join(" or ")}` : ""];
  }))]);
$("saveEvents").onclick = () => save(`timeline-${session.id}.csv`, [["time (UTC)", "band", "event", "detail", "reported (UTC)"],
  ...happened().sort((a, b) => a.e.t - b.e.t).map(({ e, band }) => [dated(e.t), band ? band.name : "", ...words(e, band), dated(e.raised)])]);

// ---- how well it did, for simulated sessions only ----
const line = (a, ...b) => make("tr", {}, make("th", { scope: "row", textContent: a }), ...b.map(x => make("td", { textContent: x })));
function check() {
  const s = session;
  $("check").hidden = !s.simulated;
  $("simulated").hidden = !s.simulated;
  $("about").textContent = s.about;
  if (!s.simulated) return;
  const all = s.found === s.real, n = s.real, name = n === 1 ? "link" : "links";
  $("checkTitle").textContent = !n ? (s.extra ? `No links were on the air, but it reported ${s.extra}` : "No links were on the air, and it reported none")
    : `It found ${all ? (n === 1 ? "the only link" : n === 2 ? "both links" : `all ${n} ${name}`) : `${s.found} of ${n} ${name}`}${s.extra ? `, plus ${s.extra} that ${s.extra === 1 ? "was" : "were"} not real` : ", with no false ones"}`;
  $("checkText").textContent = s.about;
  $("truth").replaceChildren(make("tbody", {}, line("Links really on the air", n), line("Links found", s.found), line("False links", s.extra),
    ...(s.ids ? [line("Network IDs worked out", s.idsWrong ? `${s.idsRight} right, ${s.idsWrong} wrong` : `${s.idsRight} of ${s.ids}, all right`)] : []), line("Time from switch-on to alert", s.delays.length ? s.delays.map(d => d.toFixed(1) + " s").join(", ") : "no switch-ons"),
    line("Returns proved by a registered ID", s.returned), line("Returns marked likely or possible", s.suspected)));
  $("teams").replaceChildren(make("thead", {}, make("tr", {}, ...["Team", "SiK Net ID", "ExpressLRS", "mLRS"].map(x => make("th", { textContent: x })))),
    make("tbody", {}, ...(s.teams || []).map(x => line(x.name, x.network ?? "", x.elrs ?? "", x.mlrs ? "bind phrase" : ""))));
  $("limits").textContent = "At 2.4 GHz the receiver hears 20 of the band's 80 MHz. Links hop over all of it, so each keeps passing through, but its count is a minimum. " +
    "Radio timings and hop orders follow the published SiK, ExpressLRS and mLRS firmware. Any other signal is listed as unknown once it has kept coming back for about 3 seconds, unless it is wider than 5 MHz, as Wi-Fi and digital video are. Signal strengths, fading and message sizes are assumptions. A network ID is worked out from the hop order, not read from the packets, and needs the usual 10 channels, or the radio's own settings in the team list. Two pairs on one ID that happen to run in step show as a single link, with no warning. This has not been tried with a real radio or on a Raspberry Pi.";
  $("accuracy").parentElement.hidden = !accuracy.length;
  if (!accuracy.length) return;
  const names = [...new Set(accuracy.map(a => a.band))], counts = [...new Set(accuracy.map(a => a.links))].sort((a, b) => a - b);
  $("accuracy").replaceChildren(make("thead", {}, make("tr", {}, ...["Radios on", ...names].map(x => make("th", { textContent: x })))),
    make("tbody", {}, ...counts.map(c => line(c, ...names.map(b => { const a = accuracy.find(x => x.band === b && x.links === c); return a ? Math.round(a.exact * 100) + "%" : ""; })))));
  const worst = accuracy.filter(a => a.links <= 4), quick = worst.reduce((x, a) => x + a.within2s * a.trials, 0) / worst.reduce((x, a) => x + a.trials, 0);
  $("accuracyNote").textContent = `Share of ${accuracy[0].trials} random tries, per box, where the count was exactly right. With up to 4 radios, the alert came within 2 seconds of switch-on ${Math.round(quick * 100)}% of the time.` + (() => {
    const sum = k => accuracy.reduce((x, a) => x + (a[k] || 0), 0), right = sum("idsRight"), wrong = sum("idsWrong"), all = sum("links_");
    return all ? ` Of ${all} telemetry links found, the network ID was right for ${right}, wrong for ${wrong} and not worked out for ${all - right - wrong}.` : "";
  })();
}

// ---- running ----
async function open(id) {
  const turn = ++loading, entry = sessions.find(s => s.id === id);
  const get = async f => { const r = await fetch(BASE + f); if (!r.ok) throw new Error(f); return r.json(); };
  const parts = await Promise.all((entry.parts || [id]).map(p => Promise.all([get(p + "/recording.json"), get(p + "/packets.json")])));
  if (turn !== loading) return;
  session = entry;
  for (const b of bands) b.clear();
  now = entry.open; from = 0; focus = null; marks = []; listed = -1;
  length = Math.max(...parts.map(([rec]) => rec.seconds));
  begins = Date.parse(parts[0][0].start);
  for (const [rec, packets] of parts) bands.find(b => b.def.holds(rec.centre)).load(rec, packets);
  for (const b of bands) {
    if (!b.rec) b.blank();
    b.t1 = now; b.t0 = now - 20;
  }
  playing = !matchMedia("(prefers-reduced-motion: reduce)").matches;
  $("toasts").replaceChildren(); $("saved").textContent = ""; $("failed").hidden = true;
  clearLinks(); check(); size(); redraw();
}

// ---- a running monitor ----
/** Ask a monitor what is new since the last answer. It waits a while if nothing is. */
async function ask() {
  const r = await fetch(feed ? `live.json?run=${feed.run}&since=${feed.sequence}` : "live.json");
  if (!r.ok) throw new Error(r.status);
  const a = await r.json();
  if (!a.run) throw new Error("not a monitor");
  return a;
}
function take(a) {
  const before = feed?.receivers.join(), fresh = !!a.all;
  feed = { ...(fresh ? { here: ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname) } : feed), ...a, at: performance.now() };
  if (fresh) {
    begins = Math.round(feed.start * 1000);
    session = { id: "live-" + new Date(begins).toISOString().slice(0, 10), simulated: false, about: "" };
    now = Math.max(0, feed.clock - DELAY); from = Math.max(0, now - feed.keep); length = Math.max(now, from + 60);
    focus = null; marks = [...feed.marks]; listed = -1; playing = true;
    if (feed.log?.start) marks.push({ kind: "log", t: feed.log.start, raised: feed.log.start });
    for (const b of bands) b.clear();
  }
  for (const c of a.changes) {
    if (c.mark) { marks.push(c.mark); listed = -1; redraw(); }
    if (c.log !== undefined) turnOver(c.log);
    const b = bands.find(x => x.def.key === c.band);
    if (!b) continue;
    if (c.about && !b.rec?.running) b.begin(c.about);
    b.apply(c);
    // an alert does not wait for the picture
    if (!fresh && b.active) for (const e of c.events || []) if (ALERTS.includes(e.kind)) raise({ e, band: b });
  }
  if (fresh) {
    for (const b of bands) {
      if (!b.rec) b.blank();
      // a band that nothing receives needs no space, unless someone has opened it
      b.folded = recall("folded:" + b.def.key, b.rec.blank ? "on" : "off") === "on";
      b.t1 = now; b.t0 = now - 20;
    }
    clearLinks(); check(); size(); redraw();
  }
  if (fresh || before !== feed.receivers.join()) for (const b of bands) b.arrange();
  logState();
}
async function follow() {
  document.body.classList.add("running");
  for (const b of bands) b.$("whole").textContent = `Last ${Math.round(feed.keep / 60)} min`;
  for (;;) {
    try {
      take(await ask());
      const trouble = feed.log?.problem;
      $("source").textContent = trouble || (feed.simulated ? "Simulated signals" : "");
      $("source").classList.toggle("lost", !!trouble);
    } catch (e) {
      $("source").textContent = "The monitor is not running";
      $("source").classList.add("lost");
      await new Promise(r => setTimeout(r, 1000));
    }
    $("source").hidden = !$("source").textContent;
  }
}
/** Put a receiver on another band. With several, the one that hears the fewest links goes. */
function move(band) {
  const busy = feed.receivers.map(key => bands.find(b => b.def.key === key)?.stateAt(now)[2].length ?? 0);
  fetch("receiver", { method: "POST", body: JSON.stringify({ receiver: busy.indexOf(Math.min(...busy)), band: band.def.key }) }).catch(() => {});
}
/** Keep time with the monitor, without jumps. */
function advance(dt, at) {
  const goal = feed.clock + (at - feed.at) / 1000 - DELAY;
  now = Math.abs(goal - now) > 2 ? Math.max(0, goal) : Math.max(now, now + dt + (goal - now - dt) * 0.05);
  from = Math.max(0, now - feed.keep); length = Math.max(now, from + 60);
}
function frame(at) {
  const dt = Math.min(0.25, (at - last) / 1000), on = watched();
  last = at;
  if (session) {
    if (feed) {
      advance(dt, at);
      for (const b of on) {
        if (b.live) { const s = b.t1 - b.t0; b.t1 = now; b.t0 = now - s; }
        else if (b.t0 < from) b.keep();
        if (at - b.drawn > Math.min(120, (b.t1 - b.t0) * 1000 / b.fall.clientWidth)) b.dirty = true;
      }
    } else if (playing && now < length) {
      const before = now;
      now = Math.min(length, now + dt * speed);
      for (const b of on) {
        if (b.live) { const s = b.t1 - b.t0; b.t1 = now; b.t0 = now - s; }
        for (const e of b.rec.events) if (e.raised > before && e.raised <= now && ALERTS.includes(e.kind)) raise({ e, band: b });
        // nothing visible changes until time has moved on by about a pixel
        if (at - b.drawn > Math.min(120, (b.t1 - b.t0) * 1000 / b.fall.clientWidth / speed) || now >= length) b.dirty = true;
      }
    }
    let changed = !on.length;
    for (const b of on) if (b.frame(at)) { rows(b); changed = true; }
    if (changed) {
      readout(); timeline();
      $("play").textContent = feed ? on.some(b => b.live) ? "Pause" : "Back to live" : now >= length ? "Play again" : playing ? "Pause" : "Play";
    }
  }
  requestAnimationFrame(frame);
}
const fail = () => { $("failed").hidden = false; };
$("session").onchange = e => { open(e.target.value).catch(fail); };

bands = BANDS.map(b => new Band(b));
$("bands").append(...bands.map(b => b.root));
setNotify(recall("notify", "on") !== "off");
setTab(recall("tab", "links") === "events" ? "events" : "links");
setSidebar(recall("sidebar", "on") !== "off");
new ResizeObserver(() => { size(); redraw(); }).observe($("screen"));
addEventListener("resize", size);
new MutationObserver(readTheme).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", readTheme);
readTheme();
(async () => {
  if (/[?&](day|logs)=/.test(location.search)) return lookOver();
  try { take(await ask()); return void follow(); } catch (e) { feed = null; }       // no monitor is running: play the recorded sessions
  sessions = await (await fetch(BASE + "index.json")).json();
  try { accuracy = await (await fetch(BASE + "accuracy.json")).json(); } catch (e) { accuracy = []; }
  $("session").replaceChildren(...sessions.map(s => make("option", { value: s.id, textContent: s.title })));
  await open(sessions[0].id);
})().catch(e => { if (document.body.classList.contains("review")) $("failed").textContent = "These logs could not be opened. They may have been moved or deleted."; $("toLive").hidden = !document.body.classList.contains("review"); fail(); });
requestAnimationFrame(frame);
}
